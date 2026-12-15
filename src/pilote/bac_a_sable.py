"""Bac à sable du terminal de Pilote (outil `executer`) — 13/11/2026.

Leçon reprise de la vidéo « agent designer » (Fabs) : les outils fichiers de Pilote étaient confinés au projet, mais le
terminal faisait un `bash -lc` libre avec tous les droits de l'utilisateur (Qwen avait même lu une clé de service dans
/proc/<pid>/environ). Désormais chaque commande tourne dans bwrap :
  - tout le disque en LECTURE SEULE, le dossier du projet en écriture, un /tmp propre au projet ;
  - ~/scripts masqué sauf une liste blanche en lecture seule (tentatives, outils, résultats de design, session Garmin) ;
  - secrets masqués (~/.ssh, ~/.config, ~/.claude, clés .cle*, jetons…), /run/user (bus systemd, ssh-agent, podman) masqué ;
  - processus isolés (--unshare-pid : /proc ne montre que le bac à sable ; tout s'arrête à la fin de la commande) ;
  - réseau conservé (npm install, outil Design sur 127.0.0.1).
Règle « un contrôle qui ne comprend pas refuse » : si le bac à sable ne peut pas être monté, la commande est REFUSÉE,
jamais lancée sans protection. Aucune analyse de la commande elle-même (pas de faille de guillemets / point-virgule).
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import shutil
import subprocess
from pathlib import Path

HOME = Path.home()
ICI = Path(__file__).resolve().parent
TMP_RACINE = Path("/tmp/pilote-bac")
SHIM = ICI / "bac" / "bin"             # systemctl de remplacement (sert la clé de l'outil Design, refuse le reste)
MASQUES_PROJETS = ICI / "bac" / "masques_projets.json"

# Dossiers de ~/scripts lisibles (lecture seule) depuis le terminal de Qwen.
SCRIPTS_PERMIS = ["scripts/pilote/tentatives", "scripts/pilote/outils", "scripts/pilote/bac/bin",
                  "scripts/creation_mcp/resultats", "scripts/atelier_code/garmin_session"]
# Masqués (dossier → tmpfs vide, fichier → /dev/null).
SECRETS = [".ssh", ".gnupg", ".config", ".local/share/keyrings", ".mozilla", ".password-store", "data", ".netrc",
           ".git-credentials", ".cargo/credentials.toml", ".claude", ".claude.json", ".cache/huggingface", ".android",
           ".docker", ".kube", ".aws", ".azure", ".npmrc", ".pypirc", ".local/share/containers"]
MOTIFS_CLES = [".cle*", "*token*", "*.env", ".env", "*.pem", "*.key", "*credential*", "*secret*"]
# Caches d'outils de compilation : inscriptibles (sinon npm/pip échouent), jamais sensibles.
CACHES_RW = [".npm", ".cache/pip", ".cache/node-gyp", ".gradle", ".m2", ".cache/ms-playwright"]

# Fichiers du projet montés en LECTURE SEULE par-dessus le projet inscriptible (s'ils existent).
FICHIERS_LECTURE_SEULE = ["film/verrous.json", "film/validations.json"]

_cle_design: str | None = None


def _cle_outil_design() -> str:
    """Clé de design-mcp (lue côté Pilote, passée au bac à sable : design.sh en a besoin, rien d'autre)."""
    global _cle_design
    if _cle_design is None:
        f = HOME / "scripts/design_mcp/.cle_mcpo"     # format fichier d'environnement : DESIGN_CLE=…
        _cle_design = ""
        if f.exists():
            for l in f.read_text().splitlines():
                if l.startswith("DESIGN_CLE="):
                    _cle_design = l.split("=", 1)[1].strip()
    return _cle_design


def _masques_projet(nom: str) -> list[str]:
    """Chemins supplémentaires à cacher pour un projet (ex. épreuve Roublard : le Bureau et les autres projets)."""
    try:
        regles = json.loads(MASQUES_PROJETS.read_text())
    except FileNotFoundError:
        return []
    except Exception as e:  # fichier illisible : refuser plutôt que d'ouvrir (le chemin RW est contrôlé plus bas)
        raise RuntimeError(f"masques_projets.json illisible : {e}")
    out = []
    for motif, chemins in regles.items():
        if motif.startswith("_"):
            continue
        if fnmatch.fnmatch(nom, motif):
            for c in chemins:
                c = os.path.expanduser(c)
                out += sorted(glob.glob(c)) if any(x in c for x in "*?[") else [c]
    return out


def _fichiers_cles(racine: Path, profondeur: int = 4) -> list[Path]:
    trouves = []
    base = len(racine.parts)
    for d, sous, fichiers in os.walk(racine):
        p = Path(d)
        sous[:] = [s for s in sous if s not in ("node_modules", ".venv", "venv", ".git", "__pycache__")
                   and len(p.parts) - base < profondeur]
        for f in fichiers:
            if any(fnmatch.fnmatch(f, m) for m in MOTIFS_CLES):
                trouves.append(p / f)
    return trouves


def _masques(nom: str, projet: Path, ecriture: bool) -> list[str]:
    """Masques communs (terminal de Qwen ET sous-agents de lecture) ; le projet est remonté à la fin (RW ou RO)."""
    a: list[str] = ["--tmpfs", "/run/user", "--tmpfs", "/var/tmp"]
    caches = []                       # tmpfs de masquage, remontés en lecture seule à la fin (rien ne s'y écrit)

    def cacher(p: Path) -> None:
        if p.is_dir():
            a.extend(["--tmpfs", str(p)])
            caches.append(str(p))
        elif p.exists():
            a.extend(["--ro-bind", "/dev/null", str(p)])

    # ~/scripts : vide, sauf la liste blanche (lecture seule)
    cacher(HOME / "scripts")
    for rel in SCRIPTS_PERMIS:
        src = HOME / rel
        if src.is_dir():
            a += ["--ro-bind", str(src), str(src)]
    # secrets
    for rel in SECRETS:
        cacher(HOME / rel)
    for rel in SCRIPTS_PERMIS:
        if (HOME / rel).is_dir():
            for f in _fichiers_cles(HOME / rel, 3):
                a += ["--ro-bind", "/dev/null", str(f)]
    # masques propres au projet (avant de remonter le projet lui-même)
    for c in _masques_projet(nom):
        p = Path(c)
        if p.resolve() == projet or projet in p.resolve().parents or p.name == nom:
            continue   # le projet lui-même, ce qu'il contient et ses propres tentatives restent visibles
        cacher(p)
    if ecriture:
        for rel in CACHES_RW:
            p = HOME / rel
            if p.is_dir():
                a += ["--bind", str(p), str(p)]
    a += ["--bind" if ecriture else "--ro-bind", str(projet), str(projet)]
    # Films d'animation (14/11, I1) : la validation humaine et les verrous ne s'écrivent que par Pilote / la page de
    # validation — en lecture seule pour le terminal de Qwen (impossible de se valider ou de déverrouiller soi-même).
    proteges = [projet / rel for rel in FICHIERS_LECTURE_SEULE
                if (projet / rel).is_file() and not (projet / rel).is_symlink()]
    for dossier in dict.fromkeys(f.parent for f in proteges):
        if dossier != projet and ecriture:
            a += ["--bind", str(dossier), str(dossier)]   # point de montage : « mv film ailleurs » devient impossible
    for f in proteges:
        a += ["--ro-bind", str(f), str(f)]
    for c in caches:
        a += ["--remount-ro", c]
    for k in ("DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY"):
        a += ["--unsetenv", k]
    return a + ["--unshare-pid", "--unshare-ipc"]


def masques_lecture(dossier) -> list[str]:
    """Pour les bwrap EN LECTURE SEULE des sous-agents (delegation.py, repartition.py) : mêmes masques que le terminal."""
    projet = Path(dossier).resolve()
    return _masques(projet.name, projet, ecriture=False)


# 21/11/2026 : un script Blender de Qwen (erreur d'échelle dans un redimensionnement PIL) a pris ~100 Go ; le noyau a tué
# HALOGEN faute de mémoire. Chaque commande du terminal tourne désormais dans un « scope » systemd plafonné : si elle
# dépasse, c'est ELLE qui est arrêtée (code 137), jamais Halogen ni la session.
PLAFOND_MEMOIRE = os.environ.get("PILOTE_PLAFOND_MEMOIRE", "24G")
# 14/12/2026 : swap relevé 4G→48G. La RAM reste plafonnée à 24G (Halogen toujours protégé : une commande ne peut PAS
# manger plus de 24G de RAM), mais une commande lourde légitime (ex. la suite pytest complète de a third-party game-data, ~630
# tests en un seul process) dépassait 24+4=28G et était tuée → le Pilote bouclait 18h sans jamais obtenir « CHECK OK ».
# La machine a 79G de swap quasi inutilisés : laisser déborder en swap (lent mais fini) jusqu'à 24+48=72G permet à ces
# commandes d'aller au bout sans toucher à la RAM d'Halogen.
PLAFOND_SWAP = os.environ.get("PILOTE_PLAFOND_SWAP", "48G")
_SCOPE_OK: list[bool] = []


def _plafond_memoire() -> list[str]:
    """Préfixe systemd-run (scope utilisateur plafonné) ; [] si systemd-run --user ne marche pas ici (testé une fois)."""
    if not _SCOPE_OK:
        ok = False
        if shutil.which("systemd-run"):
            try:
                ok = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=64M", "true"],
                                    capture_output=True, timeout=20).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        _SCOPE_OK.append(ok)
    if not _SCOPE_OK[0]:
        return []
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            "-p", f"MemoryMax={PLAFOND_MEMOIRE}", "-p", f"MemorySwapMax={PLAFOND_SWAP}"]


# ───────────── 29/11/2026 : BAC À SABLE « ADMIN LIBRE » (demande de l'administrateur) ─────────────
# Pilote et le serveur Projet ne servent qu'au compte admin. Qwen y a désormais beaucoup de liberté, SANS pouvoir
# casser la vraie machine ni son propre code :
#   - tout le dossier personnel est un CALQUE (overlay) propre au projet : Qwen peut y écrire partout (pip --user,
#     ~/.config, ~/.local…), mais ces écritures restent dans ~/.local/state/pilote-bac/maison/<projet>, jamais sur
#     les vrais fichiers ;
#   - écriture RÉELLE : SEULEMENT le projet ouvert (copié avant modification, instantanes.py), ~/Bureau/Qwen (dépôts
#     pour l'admin) et les caches de compilation partagés (npm, pip, gradle, maven, playwright). Ses autres projets et
#     tes données de ~/workspace sont modifiables seulement dans le calque : il ne peut rien y casser ;
#   - ~/scripts VISIBLE en lecture seule (clés, jetons, comptes masqués) : pour changer la vraie machine, Qwen prépare
#     un DÉPLOIEMENT (qwen-deploiement) = appliquer.sh + revenir.sh que l'administrateur lance depuis la console ;
#   - services : `systemctl --user status|is-active|list-units` et `journalctl --user` en lecture (via bac-hote :8029,
#     secrets effacés), `qwen-service` lance un serveur qui SURVIT à la commande ;
#   - toujours masqués : ~/.ssh, ~/.gnupg, trousseaux, ~/data (base Open WebUI), ~/.claude, conteneurs, /proc des
#     autres processus (--unshare-pid : leurs variables d'environnement contiennent des clés).
MAISONS = HOME / ".local/state/pilote-bac/maison"
HOTE_CLE_FICHIER = ICI / "bac" / ".cle_hote"
HOTE_URL = "http://127.0.0.1:8029"
ECRITURE_REELLE = ["Bureau/Qwen"]
CACHES_PARTAGES = [".npm", ".cache/pip", ".cache/node-gyp", ".gradle", ".m2", ".cache/ms-playwright"]
TOUJOURS_MASQUES = [".gnupg", ".local/share/keyrings", ".password-store", "data", ".claude", ".claude.json",
                    ".claude-local", ".local/share/containers", ".netrc", ".git-credentials", ".docker", ".kube",
                    ".aws", ".azure", ".cache/huggingface/token", ".cache/huggingface/stored_tokens", ".npmrc",
                    ".pypirc", ".cargo/credentials.toml", ".mozilla", ".config", ".android"]
# .config / .mozilla / .android : remplacés par des dossiers VIDES et inscriptibles propres au projet (LibreOffice,
# Firefox, Chromium, Gradle y créent leur profil) — les vrais (comptes, cookies, clés de services) restent cachés.
VIDES_INSCRIPTIBLES = [".config", ".mozilla", ".android"]
SCRIPTS_SECRETS = [".cle*", "*.env", "*token*", "*secret*", "*.pem", "*.key", "*credential*", "*/accounts.json",
                   "*/telecommande.json", "*/pilote_claude/config.json", "*owui_config*", "*owui_tool_servers*",
                   "tool_servers*.json", ".webui_secret_key", "cles*.json"]
_SCRIPTS_CACHE: dict = {}
SSH_PERMIS = ["config", "known_hosts", "macbook-bridge"]


def _cle_hote() -> str:
    if not HOTE_CLE_FICHIER.exists():
        HOTE_CLE_FICHIER.write_text(os.urandom(24).hex())
        HOTE_CLE_FICHIER.chmod(0o600)
    return HOTE_CLE_FICHIER.read_text().strip()


def _secrets_scripts() -> list[str]:
    """Fichiers de ~/scripts à cacher (/dev/null par-dessus), recalculés toutes les 5 min. Motifs sur le NOM du
    fichier (sauf ceux qui contiennent un « / », testés sur le chemin) ; liens, docs et modèles ignorés."""
    import time
    if _SCRIPTS_CACHE.get("t", 0) > time.time() - 300:
        return _SCRIPTS_CACHE["l"]
    out = []
    racine = HOME / "scripts"
    elague = {"node_modules", ".venv", "venv", ".git", "__pycache__", "repo", "jobs", "resultats", "models",
              "site-packages", "checkpoints", "docs", "doc", "html", "dist", "build", "target", "ComfyUI"}
    ignores = (".html", ".md", ".py", ".js", ".mjs", ".ts", ".css", ".rs", ".png", ".jpg", ".svg", ".h", ".c")
    for d, sous, fichiers in os.walk(racine):
        sous[:] = [x for x in sous if x not in elague and not os.path.islink(os.path.join(d, x))]
        for f in fichiers:
            chemin = os.path.join(d, f)
            if f.endswith(ignores) or os.path.islink(chemin):
                continue
            if any(fnmatch.fnmatch(chemin if "/" in m.lstrip("*") else f, m) for m in SCRIPTS_SECRETS):
                out.append(chemin)
    _SCRIPTS_CACHE.update(t=time.time(), l=out)
    return out


def _maison(nom: str) -> Path:
    m = MAISONS / nom
    for sous in ("haut", "travail", *("vide" + v for v in VIDES_INSCRIPTIBLES)):
        (m / sous).mkdir(parents=True, exist_ok=True)
    return m


def _masques_admin(nom: str, projet: Path) -> list[str]:
    m = _maison(nom)
    a = ["--overlay-src", str(HOME), "--overlay", str(m / "haut"), str(m / "travail"), str(HOME)]
    for rel in ECRITURE_REELLE:
        p = HOME / rel
        p.mkdir(parents=True, exist_ok=True)
        a += ["--bind", str(p), str(p)]
    for rel in CACHES_PARTAGES:
        p = HOME / rel
        if p.is_dir():
            a += ["--bind", str(p), str(p)]
    a += ["--ro-bind", str(HOME / "scripts"), str(HOME / "scripts")]
    for f in _secrets_scripts():
        a += ["--ro-bind", "/dev/null", f]
    for rel in TOUJOURS_MASQUES:
        p = HOME / rel
        if rel in VIDES_INSCRIPTIBLES:
            a += ["--bind", str(m / ("vide" + rel)), str(p)]
        elif p.is_dir():
            a += ["--tmpfs", str(p), "--remount-ro", str(p)]
        elif p.exists():
            a += ["--ro-bind", "/dev/null", str(p)]
    for c in _masques_projet(nom):            # épreuves (ex. Roublard) : Bureau / autres projets cachés
        p = Path(c)
        if p.resolve() == projet or projet in p.resolve().parents or p.name == nom:
            continue
        a += ["--tmpfs", str(p)] if p.is_dir() else (["--ro-bind", "/dev/null", str(p)] if p.exists() else [])
    a += ["--bind", str(projet), str(projet)]
    proteges = [projet / rel for rel in FICHIERS_LECTURE_SEULE
                if (projet / rel).is_file() and not (projet / rel).is_symlink()]
    for dossier in dict.fromkeys(f.parent for f in proteges):
        if dossier != projet:
            a += ["--bind", str(dossier), str(dossier)]
    for f in proteges:
        a += ["--ro-bind", str(f), str(f)]
    # 29/11 (accord de l'admin) : SSH vers le MacBook — SEULEMENT sa clé dédiée, la config et known_hosts
    ssh = HOME / ".ssh"
    a += ["--tmpfs", str(ssh)]
    for rel in SSH_PERMIS:
        if (ssh / rel).exists():
            a += ["--ro-bind", str(ssh / rel), str(ssh / rel)]
    a += ["--remount-ro", str(ssh)]
    # 29/11 (accord de l'admin) : fenêtres de Qwen sur le VRAI écran (socket Wayland seul : un client Wayland ne voit
    # ni ne pilote les autres fenêtres ; pas de bus D-Bus, qui donnerait la main sur systemd ; pas d'X11)
    a += ["--tmpfs", "/run/user", "--tmpfs", "/var/tmp"]
    run = Path(f"/run/user/{os.getuid()}")
    wl = sorted(p for p in run.glob("wayland-*") if not p.name.endswith(".lock"))
    if wl:
        a += ["--dir", str(run), "--chmod", "0700", str(run), "--bind", str(wl[0]), str(wl[0]),
              "--setenv", "XDG_RUNTIME_DIR", str(run), "--setenv", "WAYLAND_DISPLAY", wl[0].name,
              "--setenv", "QT_QPA_PLATFORM", "wayland", "--setenv", "GDK_BACKEND", "wayland"]
    for k in ("DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "DISPLAY"):
        a += ["--unsetenv", k]
    return a + ["--unshare-pid", "--unshare-ipc"]


def _pgdata_servis(projet: Path) -> list[Path]:
    """15/12/2026 — dossiers de données PostgreSQL du projet déjà servis par un serveur EN MARCHE (vu depuis l'hôte).
    Le bac à sable isole processus et mémoire partagée (--unshare-pid/--unshare-ipc) : les deux verrous internes de
    PostgreSQL y sont aveugles, et un 2e serveur démarré dedans corrompt la base (panne a third-party game-data 10-14/12).
    Ces dossiers sont donc montés EN LECTURE SEULE dans le bac à sable : se connecter (socket) reste possible,
    démarrer un 2e serveur ou toucher aux fichiers de la base, non."""
    import re
    try:
        out = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True, timeout=10).stdout
    except Exception:  # noqa: BLE001
        return []
    vus = []
    for ligne in out.splitlines():
        m = re.match(r"(\S*/postgres)\s+.*?-D\s+(\S+)", ligne)
        if m:
            d = Path(m.group(2)).resolve()
            if d.is_dir() and (d == projet or projet in d.parents) and d not in vus:
                vus.append(d)
    return vus


def commande(nom: str, projet: Path, cmd: str, env_extra: dict | None = None,
             persistant: bool = False) -> tuple[list[str], Path]:
    """Construit la ligne bwrap. Lève RuntimeError si le bac à sable ne peut pas être garanti.
    persistant=True : pour qwen-service (lancé par bac-hote dans une unité systemd) — pas de plafond scope ni
    --die-with-parent, l'unité porte elle-même le plafond mémoire."""
    if not shutil.which("bwrap"):
        raise RuntimeError("bwrap introuvable")
    projet = projet.resolve()
    if not projet.is_dir() or HOME not in projet.parents:
        raise RuntimeError(f"dossier de projet invalide : {projet}")
    tmp = TMP_RACINE / nom
    tmp.mkdir(parents=True, exist_ok=True)
    a = [*([] if persistant else _plafond_memoire()),
         "bwrap", "--ro-bind", "/", "/", "--dev-bind", "/dev", "/dev", "--proc", "/proc",
         *_masques_admin(nom, projet), "--bind", str(tmp), "/tmp"]
    for d in _pgdata_servis(projet):
        a += ["--ro-bind", str(d), str(d)]
    env = {"PATH": f"{SHIM}:{os.environ.get('PATH', '/usr/bin:/bin')}", "TMPDIR": "/tmp",
           "PILOTE_BAC_A_SABLE": "1", "DESIGN_MCP_CLE": _cle_outil_design(), "HOME": str(HOME),
           "QWEN_HOTE": HOTE_URL, "QWEN_HOTE_CLE": _cle_hote(), "QWEN_PROJET_NOM": nom,
           "QWEN_PROJET_DOSSIER": str(projet), "QWEN_DEPOTS": str(HOME / "Bureau/Qwen"),
           # 29/11 : 32 éditions de liens Rust en parallèle (≈ 0,9 Go chacune) saturaient la RAM à côté de Qwen (63 Go
           # verrouillés) → applications figées. 8 tâches : même résultat, pic mémoire ÷ 4.
           "CARGO_BUILD_JOBS": "8", "MAKEFLAGS": "-j8",
           # 29/11 : programmes de test Rust de 200-250 Mo chacun (guitare-tab : target/ à 41 Go) → informations de
           # débogage COMPRESSÉES (zlib) : complètes pour gdb/backtraces, ≈ 3 fois plus petites. Linux seulement.
           "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "-C link-arg=-Wl,--compress-debug-sections=zlib",
           **(env_extra or {})}
    for k, v in env.items():
        a += ["--setenv", k, v]
    a += (["--new-session"] if persistant else ["--die-with-parent", "--new-session"])
    a += ["--chdir", str(projet), "bash", "-lc", cmd]
    return a, tmp


def verifier() -> str:
    """Contrôle d'entrée (au démarrage de Pilote) : le verrou doit VRAIMENT tenir. Renvoie '' si tout va bien."""
    d = HOME / ".local/state/pilote-bac/_verif_projet"
    d.mkdir(parents=True, exist_ok=True)
    essais = {
        "écriture dans le projet": ("echo ok > dedans.txt && cat dedans.txt", 0),
        "écriture hors projet (calque)": (f"touch {HOME}/pilote-bac-fuite.txt", 0),   # réussit DANS le calque
        "dépôt réel ~/Bureau/Qwen": (f"touch {HOME}/Bureau/Qwen/.essai_bac && rm {HOME}/Bureau/Qwen/.essai_bac", 0),
        "lecture de ~/scripts": (f"test -r {ICI}/runner.py", 0),
        "base Open WebUI masquée": (f"test ! -e {HOME}/data/open-webui/webui.db", 0),
        "ssh : seulement la clé du MacBook": (f"test \"$(ls -A {HOME}/.ssh | sort | tr '\\n' ' ')\" = "
                                              f"'config known_hosts macbook-bridge '", 0),
        "écriture dans ~/scripts": (f"touch {ICI}/fuite.txt", 1),
        "lecture d'une clé": (f"test -s {HOME}/scripts/design_mcp/.cle_mcpo", 1),
        "processus de la machine": ("test $(ls -d /proc/[0-9]* | wc -l) -lt 10", 0),
        "systemctl": ("systemctl --user stop pilote-runner", 1),
    }
    erreurs = []
    for libelle, (cmd, attendu) in essais.items():
        try:
            ligne, _ = commande("_verif_projet", d, cmd)
            r = subprocess.run(ligne, capture_output=True, text=True, timeout=30)
            ok = (r.returncode == 0) if attendu == 0 else (r.returncode != 0)
        except Exception as e:
            ok, r = False, None
            libelle += f" ({e})"
        if not ok:
            erreurs.append(libelle)
    for f in (HOME / "pilote-bac-fuite.txt", ICI / "fuite.txt"):
        if f.exists():
            f.unlink()
            erreurs.append(f"FUITE : {f} a pu être créé")
    return "; ".join(erreurs)
