"""Contrôle MESURÉ de la mise en page d'une appli Connect IQ (pas deviné par une vision).

Principe : pour la simulation, on compile une COPIE du projet où chaque `x.drawText(...)` passe par
`AuditDessin.texte(x, ...)`, qui mesure le texte (dc.getTextDimensions) et écrit sa boîte dans la console,
et chaque `onUpdate(dc)` annonce une nouvelle image. Après chaque capture, on lit les boîtes de la dernière image
et on cherche : textes qui se chevauchent, textes coupés par le bord (rond ou rectangulaire).
Le vrai projet n'est jamais modifié.

Second regard : `critiquer()` fait juger les captures par un AUTRE modèle de vision (Gemma 4, via Ollama),
avec la maquette de design si elle existe."""
import base64
import json
import math
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path

AUDIT_MC = '''import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;

// Ajouté automatiquement pour le contrôle de mise en page (copie de simulation seulement).
module AuditDessin {
  function image(dc) {
    System.println("AUDIT_IMAGE|" + dc.getWidth() + "|" + dc.getHeight());
  }
  function texte(dc, x, y, font, text, just) {
    if (text != null) {
      var s = text.toString();
      var d = dc.getTextDimensions(s, font);
      var w = d[0];
      var h = d[1];
      var x0 = x;
      var y0 = y;
      var j = just as Number;
      if ((j & Graphics.TEXT_JUSTIFY_CENTER) != 0) {
        x0 = x - w / 2;
      } else if ((j & Graphics.TEXT_JUSTIFY_LEFT) == 0) {
        x0 = x - w;
      }
      if ((j & Graphics.TEXT_JUSTIFY_VCENTER) != 0) {
        y0 = y - h / 2;
      }
      System.println("AUDIT_T|" + x0.toNumber() + "|" + y0.toNumber() + "|" + w + "|" + h + "|" + s);
    }
    dc.drawText(x, y, font, text, just);
  }
}
'''
_RECEVEUR = r"((?:[A-Za-z_]\w*(?:\(\))?\.)*[A-Za-z_]\w*(?:\(\))?)"
_DRAWTEXT = re.compile(_RECEVEUR + r"\.drawText\(")
_ONUPDATE = re.compile(r"(function\s+onUpdate\s*\(\s*(\w+)[^)]*\)[^{;]*\{)")
_ONTAP = re.compile(r"(function\s+onTap\s*\([^)]*\)[^{;]*\{)")   # repère : le toucher est bien arrivé dans onTap


def _sans_commentaires(ligne: str) -> tuple[str, str]:
    i = ligne.find("//")
    return (ligne, "") if i < 0 else (ligne[:i], ligne[i:])


def preparer(p: Path, dest: Path) -> tuple[Path, int, int]:
    """Copie instrumentée du projet → (dossier, nb drawText instrumentés, nb onUpdate)."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(p, dest, ignore=shutil.ignore_patterns("bin", "captures", ".git", ".pilote", "design", "__pycache__"))
    nt = nu = 0
    for f in dest.rglob("*.mc"):
        lignes = f.read_text(errors="replace").splitlines(keepends=True)
        sortie = []
        for l in lignes:
            code, com = _sans_commentaires(l)
            code, n1 = _DRAWTEXT.subn(lambda m: f"AuditDessin.texte({m[1]}, ", code)
            code, n2 = _ONUPDATE.subn(lambda m: f"{m[1]} AuditDessin.image({m[2]});", code)
            code = _ONTAP.sub(lambda m: m[1] + ' Toybox.System.println("AUDIT_TAP");', code)
            nt, nu = nt + n1, nu + n2
            sortie.append(code + com)
        f.write_text("".join(sortie))
    src = dest / "source"
    (src if src.is_dir() else dest).joinpath("ZAuditDessin.mc").write_text(AUDIT_MC)
    return dest, nt, nu


def boites(console: str) -> tuple[list[dict], tuple[int, int] | None]:
    """Boîtes de texte de la DERNIÈRE image dessinée."""
    lignes = console.splitlines()
    debut, taille = None, None
    for i in range(len(lignes) - 1, -1, -1):
        if lignes[i].startswith("AUDIT_IMAGE|"):
            debut = i
            w, h = lignes[i].split("|")[1:3]
            taille = (int(w), int(h))
            break
    if debut is None:
        return [], None
    out = []
    for l in lignes[debut + 1:]:
        if l.startswith("AUDIT_IMAGE|"):
            break
        if l.startswith("AUDIT_T|"):
            parts = l.split("|", 5)
            try:
                x, y, w, h = (int(float(v)) for v in parts[1:5])
            except ValueError:
                continue
            texte = parts[5] if len(parts) > 5 else ""
            if texte.strip() and w > 0 and h > 0:
                out.append({"x": x, "y": y, "w": w, "h": h, "texte": texte.strip()})
    return out, taille


def _encre(b: dict) -> tuple[float, float, float, float]:
    """Boîte « encre » : on retire l'interligne interne des polices (haut et bas) et 1 px de chaque côté."""
    m = b["h"] * 0.10
    return b["x"] + 1, b["y"] + m, b["x"] + b["w"] - 1, b["y"] + b["h"] - m


def controler(console: str, rond: bool) -> dict:
    bx, taille = boites(console)
    if taille is None:
        return {"mesure": False, "boites": [], "defauts": []}
    W, H = taille
    cx, cy, R = W / 2, H / 2, min(W, H) / 2
    defauts = []
    # 1. chevauchements
    for i in range(len(bx)):
        for j in range(i + 1, len(bx)):
            a, b = bx[i], bx[j]
            if (a["x"], a["y"], a["texte"]) == (b["x"], b["y"], b["texte"]):
                continue
            ax0, ay0, ax1, ay1 = _encre(a)
            bx0, by0, bx1, by1 = _encre(b)
            dx, dy = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
            if dx > 2 and dy > 2:
                defauts.append({"type": "chevauchement", "boites": [i, j],
                                "texte": f"« {a['texte'][:30]} » (y={a['y']}, h={a['h']}) et « {b['texte'][:30]} » "
                                         f"(y={b['y']}, h={b['h']}) se chevauchent de {int(dy)} px en hauteur"})
    # 2. coupé par le bord
    for i, b in enumerate(bx):
        x0, y0, x1, y1 = _encre(b)
        coins = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
        if rond:
            dist = [math.hypot(px - cx, py - cy) - R for px, py in coins]
            dehors = [d for d in dist if d > 3]
            if dehors and len(dehors) < 4 or (len(dehors) == 4 and min(abs(y0 - cy), abs(y1 - cy)) < R
                                              and abs((x0 + x1) / 2 - cx) < R):
                if len(dehors) == 4 and (y1 < 0 or y0 > H):
                    continue
                defauts.append({"type": "coupe", "boites": [i],
                                "texte": f"« {b['texte'][:30]} » (x={b['x']}..{b['x'] + b['w']}, y={b['y']}) dépasse "
                                         f"du cercle de l'écran de {int(max(dist))} px : il est coupé par le bord rond"})
        else:
            hors = x0 < -1 or y0 < -1 or x1 > W + 1 or y1 > H + 1
            visible = x1 > 0 and y1 > 0 and x0 < W and y0 < H
            if hors and visible:
                defauts.append({"type": "coupe", "boites": [i],
                                "texte": f"« {b['texte'][:30]} » (x={b['x']}..{b['x'] + b['w']}, y={b['y']}) sort de l'écran {W}x{H}"})
    return {"mesure": True, "boites": bx, "defauts": defauts, "taille": taille}


def annoter(ecran: Path, res: dict, sortie: Path) -> Path | None:
    """Capture avec les boîtes mesurées : vert = correct, rouge = défaut."""
    if not res.get("mesure") or not ecran or not Path(ecran).exists():
        return None
    mauvaises = {k for d in res["defauts"] for k in d["boites"]}
    cmd = ["magick", str(ecran), "-fill", "none", "-strokewidth", "2"]
    for i, b in enumerate(res["boites"]):
        cmd += ["-stroke", "#ff2020" if i in mauvaises else "#20c040",
                "-draw", f"rectangle {b['x']},{b['y']} {b['x'] + b['w'] - 1},{b['y'] + b['h'] - 1}"]
    W, H = res["taille"]
    cmd += ["-stroke", "#3080ff", "-strokewidth", "1", "-draw", f"circle {W // 2},{H // 2} {W // 2},0", str(sortie)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=30, check=True)
        return sortie
    except Exception:  # noqa: BLE001
        return None


def rapport(res: dict, image: Path | None) -> str:
    if not res.get("mesure"):
        return ("📐 CONTRÔLE DE MISE EN PAGE : non mesuré (aucun onUpdate(dc) dessiné par drawText dans cette image).")
    if not res["defauts"]:
        return f"📐 CONTRÔLE DE MISE EN PAGE (mesuré, {len(res['boites'])} textes) : ✅ aucun chevauchement, rien de coupé."
    lignes = [f"📐 CONTRÔLE DE MISE EN PAGE (mesuré par l'appli elle-même, {len(res['boites'])} textes) : "
              f"❌ {len(res['defauts'])} DÉFAUT(S) VISIBLE(S) — l'écran N'EST PAS correct :"]
    lignes += [f"  - {d['texte']}" for d in res["defauts"][:12]]
    if len(res["defauts"]) > 12:
        lignes.append(f"  - … et {len(res['defauts']) - 12} autre(s)")
    lignes.append("  Règles : l'écart vertical entre deux lignes doit valoir AU MOINS la hauteur de la police "
                  "(dc.getFontHeight(font)) ; sur écran rond, la largeur disponible à la hauteur y vaut "
                  "2*sqrt(r²-(y-r)²) — rétrécis ou décale le texte en conséquence.")
    if image:
        lignes.append(f"  Capture annotée (rouge = défaut) : {image}")
    return "\n".join(lignes)


def sans_audit(console: str) -> str:
    return "\n".join(l for l in console.splitlines() if not l.startswith(("AUDIT_T|", "AUDIT_IMAGE|", "AUDIT_TAP")))


# ───────────────────────── second regard : un autre modèle de vision ─────────────────────────
OLLAMA = "http://127.0.0.1:11434/api/chat"
CRITIQUE_MODELE = "gemma4:26b"
CRITIQUE_CONSIGNE = """Tu es directeur artistique et testeur d'interfaces de montres connectées, très exigeant.
On te montre {n} capture(s) de l'écran d'une appli Garmin ({ecran}) dans le simulateur{maquette}.
Contexte : {contexte}

Cherche TOUS les défauts visuels, même petits :
- texte qui en chevauche un autre, texte coupé par le bord rond ou tronqué (« … » inattendu) ;
- éléments trop serrés, mauvais alignement, marges incohérentes, élément collé au bord ;
- texte trop petit pour être lu d'un coup d'œil au poignet, contraste insuffisant ;
- surbrillance / cadre qui déborde de sa ligne ou ne correspond pas au texte ;
- hiérarchie confuse (on ne voit pas ce qui est important) ;
{maquette_regle}
Réponds UNIQUEMENT en JSON : {{"defauts": [{{"capture": numéro, "grave": true|false, "description": "…"}}], "note": 0-10, "verdict": "OK"|"A_CORRIGER"}}
« grave » = un utilisateur le remarquerait ou serait gêné. verdict = "A_CORRIGER" s'il y a au moins un défaut grave."""


# 13/11/2026 — juge STABLE et STRICT (banc de la revue de design, ~/scripts/design_mcp/revue.py) :
#  - température 0,1 + réflexion : Gemma 4 tourne parfois en rond jusqu'à remplir le contexte (réponse vide) ;
#  - échantillonnage recommandé (1,0 / 0,95 / 64) : pas de boucle ;
#  - sur ROCm, deux évaluations « à froid » de la même entrée ne donnent pas le même texte (calcul GPU non déterministe) :
#    la stabilité se joue donc sur le VERDICT, par un JURY (2 avis ; un 3e départage) — mesuré : verdict constant d'un
#    passage à l'autre, note et détails qui varient ;
#  - une réponse vide, tronquée ou sans verdict n'est JAMAIS un « OK » (avant : « {} » valait OK) ; un « OK » exige la majorité.
OPTIONS_JUGE = {"num_ctx": 16384, "temperature": 1.0, "top_p": 0.95, "top_k": 64, "seed": 42, "num_predict": 7000}  # 16k comme avant : 32k chargeait trop la mémoire à côté d Halogen (incident du 13/11 19:01)


def _un_avis(texte: str, images_b64: list[str], graine: int, verdicts, liste) -> dict:
    corps = json.dumps({"model": CRITIQUE_MODELE, "stream": False, "format": "json", "think": True, "keep_alive": "3m",
                        "options": {**OPTIONS_JUGE, "seed": graine},
                        "messages": [{"role": "user", "content": texte, "images": images_b64}]}).encode()
    req = urllib.request.Request(OLLAMA, data=corps, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        rep = json.loads(r.read())
    if rep.get("done_reason") == "length":
        raise ValueError("le juge a tourné en rond jusqu'à la limite de longueur")
    d = json.loads(rep["message"].get("content", ""))
    if d.get("verdict") not in verdicts or not isinstance(d.get(liste), list):
        raise ValueError(f"avis incomplet : {str(d)[:160]}")
    return d


def appeler_juge(texte: str, images_b64: list[str], verdicts=("OK", "A_CORRIGER"), liste="defauts", votes: int = 2) -> dict:
    """Jury de Gemma 4 commun aux seconds regards (Garmin, téléphone). Renvoie l'avis majoritaire + « accord » (ex. 2/2)
    et les notes de chaque juré. Lève RuntimeError si aucun avis sûr (fail-closed : un OK isolé ne suffit pas)."""
    avis, erreurs, graine = [], [], OPTIONS_JUGE["seed"]
    while len(avis) < votes and graine < OPTIONS_JUGE["seed"] + votes + 2:
        try:
            avis.append(_un_avis(texte, images_b64, graine, verdicts, liste))
        except Exception as e:  # noqa: BLE001
            erreurs.append(str(e)[:120])
        graine += 1
        if len(avis) == 2 and votes == 2 and avis[0]["verdict"] != avis[1]["verdict"]:
            votes = 3                        # désaccord : un 3e juré départage
    if not avis:
        raise RuntimeError(f"avis illisible ({'; '.join(erreurs)})")
    compte = {v: sum(a["verdict"] == v for a in avis) for v in verdicts}
    majo = max(verdicts, key=lambda v: (compte[v], v != verdicts[0]))   # égalité → le verdict le plus sévère
    if majo == verdicts[0] and (compte[majo] < 2 or compte[majo] * 2 <= len(avis)):   # un « OK » exige 2 voix et la majorité
        raise RuntimeError(f"pas de majorité sûre pour « {majo} » ({compte}) — rien n'est validé")
    choisi = dict(next(a for a in avis if a["verdict"] == majo))
    notes = [a.get("note") for a in avis if isinstance(a.get("note"), (int, float))]
    choisi.update(verdict=majo, accord=f"{compte[majo]}/{len(avis)}", notes=notes,
                  note=round(sum(notes) / len(notes), 1) if notes else choisi.get("note"))
    return choisi


def _memoire_libre_go() -> float:
    for l in Path("/proc/meminfo").read_text().splitlines():
        if l.startswith("MemAvailable:"):
            return int(l.split()[1]) / 1e6
    return 0.0


def critiquer(captures: list[Path], maquettes: list[Path] | None = None, contexte: str = "", ecran: str = "écran rond 454x454") -> dict:
    """Juge les captures avec un autre modèle (Gemma 4). Renvoie {"disponible", "verdict", "defauts", "note", "brut"}."""
    captures = [Path(c) for c in captures if c and Path(c).exists()][:4]
    maquettes = [Path(m) for m in (maquettes or []) if Path(m).exists()][:4]
    if not captures:
        return {"disponible": False, "raison": "aucune capture"}
    if _memoire_libre_go() < 22:
        return {"disponible": False, "raison": f"mémoire insuffisante ({_memoire_libre_go():.0f} Go libres)"}
    mq = ""
    regle = ""
    if maquettes:
        mq = f", suivies de {len(maquettes)} image(s) de la MAQUETTE de design validée (les dernières images)"
        regle = ("- écart avec la maquette : couleurs, tailles, positions, éléments manquants (les textes/valeurs peuvent "
                 "différer, c'est la PRÉSENTATION qui doit correspondre) ;")
    texte = CRITIQUE_CONSIGNE.format(n=len(captures), ecran=ecran, maquette=mq, contexte=contexte[:1500] or "(aucun)",
                                     maquette_regle=regle)
    images = [base64.b64encode(p.read_bytes()).decode() for p in captures + maquettes]
    try:
        d = appeler_juge(texte, images)
    except RuntimeError as e:
        return {"disponible": False, "raison": f"critique indisponible : {e}"}
    defauts = [x for x in d.get("defauts", []) if isinstance(x, dict)]
    graves = [x for x in defauts if x.get("grave")]
    verdict = "A_CORRIGER" if graves or d.get("verdict") == "A_CORRIGER" else "OK"
    return {"disponible": True, "verdict": verdict, "defauts": defauts, "graves": graves, "note": d.get("note"),
            "accord": d.get("accord"), "notes": d.get("notes"),
            "captures": [str(c) for c in captures], "maquettes": [str(m) for m in maquettes]}


def texte_critique(c: dict) -> str:
    if not c.get("disponible"):
        return f"👁‍🗨 Second regard (Gemma 4) indisponible : {c.get('raison')}"
    if c["verdict"] == "OK":
        return f"👁‍🗨 Second regard (jury Gemma 4, accord {c.get('accord')}) : ✅ rien de grave (note {c.get('note')}/10)."
    l = [f"👁‍🗨 Second regard (jury Gemma 4, accord {c.get('accord')}) : ❌ À CORRIGER (note {c.get('note')}/10)"]
    for x in c["defauts"][:10]:
        n = x.get("capture")
        nom = Path(c["captures"][n - 1]).name if isinstance(n, int) and 0 < n <= len(c["captures"]) else "?"
        l.append(f"  - {'GRAVE ' if x.get('grave') else ''}[{nom}] {x.get('description', '')}")
    return "\n".join(l)
