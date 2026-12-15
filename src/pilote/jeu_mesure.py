"""18/11/2026 — Pilote : verdict de jouabilité d'un jeu de PLATEFORME (demande admin : « le perso ne saute pas assez haut
pour passer les blocs », « il faut s'y reprendre 10 fois »).

La sonde jeu_mesurer.cjs JOUE le vrai jeu (clavier) et relève : hauteur du saut, petit saut, temps en l'air, vitesse,
taille du héros, place à l'écran, grilles des niveaux. Ici on en tire un verdict CHIFFRÉ, que Qwen ne peut pas
contourner en aplatissant les niveaux :
  - capacités minimales (saut ≥ SAUT_MIN tuiles, saut variable, distance de saut, taille à l'écran, plein écran) ;
  - chaque niveau doit se finir avec une MARGE (saut à 80 % de sa hauteur, 85 % de la vitesse) ;
  - chaque niveau doit DEMANDER de vrais sauts (anti-aplatissement : ≥ SAUTS_REELS_MIN montées/trous de 2 tuiles et +).
Seuils calibrés le 18/11/2026 sur 66 vrais jeux (~/data/jeux_reference/mesures/plateforme.json, fiche plateforme)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
import functools
import http.server
import threading
from collections import deque
from pathlib import Path

SONDE = Path(__file__).with_name("jeu_mesurer.cjs")

SAUT_MIN = 2.5            # tuiles — calibré sur 57 vrais jeux (médiane 3,6 ; 10e centile 1,75 avec dash/accroche, 2,3 sans)
PETIT_SAUT_MAX = 0.7      # petit saut / grand saut : le saut doit être à hauteur variable
DISTANCE_MIN = 3.0        # tuiles franchies d'un saut en courant (médiane 6,5 ; 10e centile 3,2)
HEROS_ECRAN_MIN = 1 / 25  # hauteur du héros / hauteur visible (médiane 1/14 ; 10e centile 1/24 ; petit Mario 1/19)
HEROS_ECRAN_MAX = 1 / 4
REMPLISSAGE_MIN = 0.9     # le jeu occupe ≥ 90 % de la largeur OU de la hauteur de la fenêtre
TUILES_VUE = (12, 48)     # tuiles visibles en largeur (observé 11 à 48, médiane 21)
MARGE_H, MARGE_V = 0.85, 0.85   # vrais niveaux finissables à 75 % du saut en médiane
SAUT_HEROS_MIN = 1.8      # saut ≥ 1,8 hauteur de héros (10e centile)
EN_LAIR = (0.45, 1.3)     # temps en l'air (s) : ni plombé ni flottant (médiane 0,77)
SAUTS_REELS_MIN = 3       # par niveau, sur le chemin départ → arrivée


# ── physique déduite de la mesure (saut supposé symétrique) ──
def physique(m: dict) -> dict:
    t = m["tuile"]
    H = (m.get("saut") or {}).get("hauteur") or 0
    T = (m.get("saut") or {}).get("enLair") or 0
    v = m.get("vitesse") or 0
    if H <= 0 or T <= 0:
        return {}
    return {"g": 8 * H / T ** 2, "v0": 4 * H / T, "vx": v, "tuile": t, "H": H, "T": T}


class Grille:
    def __init__(self, lignes: list[str]):
        self.l = lignes
        self.h = len(lignes)
        self.w = max((len(x) for x in lignes), default=0)

    def c(self, x: int, y: int) -> str:
        if x < 0 or x >= self.w:
            return "#"            # bords du niveau = murs
        if y < 0:
            return "."
        if y >= self.h:
            return "v"            # vide sous le niveau = chute
        return self.l[y][x] if x < len(self.l[y]) else "."


def _boite_libre(g: Grille, x: float, y: float, w: float, h: float, t: int) -> str:
    """'' si libre ; sinon le pire contenu touché ('#' solide, '^' danger)."""
    pire = ""
    for cy in range(int(y // t), int((y + h - 0.01) // t) + 1):
        for cx in range(int(x // t), int((x + w - 0.01) // t) + 1):
            c = g.c(cx, cy)
            if c == "#":
                return "#"
            if c == "^":
                pire = "^"
    return pire


def _posables(g: Grille, hw: float, hh: float, t: int) -> set[tuple[int, int]]:
    """Cases (cx, cy) où le héros peut se tenir debout : pieds sur la ligne cy+1 solide/traversable, corps libre."""
    res = set()
    for cy in range(g.h):
        for cx in range(g.w):
            if g.c(cx, cy + 1) not in "#=" or g.c(cx, cy) in "#^":
                continue
            x = cx * t + (t - hw) / 2
            y = (cy + 1) * t - hh
            if _boite_libre(g, x, y, hw, hh, t) == "":
                res.add((cx, cy))
    return res


def _trajectoire(g: Grille, p: dict, hw: float, hh: float, cx: int, cy: int, vx: float, v0: float):
    """Simule un saut (v0 > 0) ou une marche jusqu'au bord puis chute (v0 = 0) depuis la case posable (cx, cy) ;
    renvoie la case d'atterrissage (cx, cy) ou None (danger, chute dans le vide, trop long)."""
    t = p["tuile"]
    x = cx * t + (t - hw) / 2
    y = (cy + 1) * t - hh
    vy = -v0
    dt = 1 / 60
    for _ in range(60 * 5):
        nx = x + vx * dt
        if _boite_libre(g, nx, y, hw, hh, t) != "#":
            x = nx
        vy += p["g"] * dt
        ny = y + vy * dt
        if vy > 0:   # en descente : franchit-on le dessus d'une ligne solide / traversable ?
            for r in range(int((y + hh) // t), int((ny + hh - 0.01) // t) + 1):
                if r * t < y + hh - 0.01:
                    continue
                cols = range(int(x // t), int((x + hw - 0.01) // t) + 1)
                if any(g.c(c, r) in "#=" for c in cols):
                    centre = int((x + hw / 2) // t)
                    if v0 == 0 and r - 1 == cy:          # marche sur le même sol : on continue d'avancer
                        y, vy = r * t - hh, 0.0
                        break
                    return (centre, r - 1)
            if vy == 0.0:
                continue
        contenu = _boite_libre(g, x, ny, hw, hh, t)
        if contenu == "#":
            if vy < 0:          # tête contre un plafond
                vy = 0.0
                continue
            return None
        if contenu == "^":
            return None
        y = ny
        if y > (g.h + 2) * t:
            return None
    return None


def _voisins(g, p, hw, hh, pos, cx, cy, marge: bool):
    vx = p["vx"] * (MARGE_V if marge else 1.0)
    # vitesse initiale pour atteindre MARGE_H × la hauteur : v0' = v0·√MARGE_H
    v0 = p["v0"] * ((MARGE_H ** 0.5) if marge else 1.0)
    out = []
    for d in (-1, 1):                 # marcher
        if (cx + d, cy) in pos:
            out.append(((cx + d, cy), 0))
    for sens in (-1, 1):
        for f in (1.0, 0.5, 0.25):
            for j in (v0, 0.0):
                if j == 0 and f != 1.0:
                    continue
                arr = _trajectoire(g, p, hw, hh, cx, cy, sens * vx * f, j)
                if arr and arr in pos and arr != (cx, cy):
                    out.append((arr, cy - arr[1]))
    return out


def _chemin(g, p, hw, hh, pos, dep, arr, marge):
    file, prec = deque([dep]), {dep: None}
    while file:
        c = file.popleft()
        if abs(c[0] - arr[0]) <= 1 and abs(c[1] - arr[1]) <= max(1, int(hh // p["tuile"]) + 1):
            ch = []
            while c is not None:
                ch.append(c)
                c = prec[c]
            return ch[::-1], len(prec)
        for v, _ in _voisins(g, p, hw, hh, pos, *c, marge):
            if v not in prec:
                prec[v] = c
                file.append(v)
    return None, prec


def _poser(pos, cx, cy, g):
    """Case posable sous (cx, cy) (le départ / l'arrivée peuvent être donnés en l'air)."""
    for y in range(max(cy - 1, 0), g.h):
        for dx in (0, -1, 1):
            if (cx + dx, y) in pos:
                return (cx + dx, y)
    return None


def carte(g: "Grille", vus, colonne: int, chemin=None, largeur: int = 30) -> str:
    """18/11/2026 : extrait texte du niveau autour de `colonne` — # solide, = traversable, ^ danger, o case atteinte,
    * chemin, X = là où ça bloque. Qwen VOIT pourquoi ça bloque au lieu de relancer la mesure à l'aveugle."""
    x0 = max(0, colonne - largeur // 2)
    x1 = min(g.w, x0 + largeur)
    atteints = set(vus or [])
    ch = set(chemin or [])
    hauts = [y for y in range(g.h) if any(g.c(x, y) in "#=^" for x in range(x0, x1))]
    y0 = max(0, (min(hauts) if hauts else 0) - 5)
    lignes = ["     " + "".join(str(x // 10 % 10) if x % 10 == 0 else " " for x in range(x0, x1)),
              "     " + "".join(str(x % 10) for x in range(x0, x1))]
    for y in range(y0, g.h):
        l = ""
        for x in range(x0, x1):
            c = g.c(x, y)
            if c == ".":
                c = "*" if (x, y) in ch else "o" if (x, y) in atteints else "."
            l += c
        lignes.append(f"{y:3}  {l}")
    lignes.append("     " + "".join("X" if x == colonne else " " for x in range(x0, x1)))
    return "\n".join(lignes)


def analyser_niveau(niv: dict, p: dict, heros: dict) -> dict:
    g = Grille(niv["lignes"])
    t = p["tuile"]
    hw, hh = heros["largeur"], heros["hauteur"]
    pos = _posables(g, hw, hh, t)
    dep = _poser(pos, niv["depart"]["cx"], niv["depart"]["cy"], g)
    arr = (niv["arrivee"]["cx"], niv["arrivee"]["cy"])
    if dep is None:
        return {"ok": False, "motif": "le départ n'est posé sur aucun sol (héros dans un mur ou au-dessus du vide)"}
    ch, vus = _chemin(g, p, hw, hh, pos, dep, arr, marge=True)
    if ch is None:
        loin = max((c[0] for c in vus), default=dep[0])
        ch_plein, _ = _chemin(g, p, hw, hh, pos, dep, arr, marge=False)
        vue = carte(g, vus, loin)
        lim = (f"(saut confortable = {MARGE_H * p['H'] / t:.1f} tuiles de haut, {MARGE_V * p['vx'] * p['T'] / t:.1f} de long ; "
               "o = cases atteintes, X = colonne où l'on reste bloqué)")
        if ch_plein:
            return {"ok": False, "colonne": loin, "carte": vue,
                    "motif": f"saut À LA LIMITE vers la colonne {loin} : franchissable seulement avec un saut parfait (il faut "
                             f"s'y reprendre plusieurs fois) — garde {round((1 - MARGE_H) * 100)} % de marge {lim}"}
        return {"ok": False, "colonne": loin, "carte": vue,
                "motif": f"arrivée INATTEIGNABLE : bloqué vers la colonne {loin} sur {g.w} {lim}"}
    reels = 0
    for a, b in zip(ch, ch[1:]):
        entre = range(min(a[0], b[0]) + 1, max(a[0], b[0]))
        trou = len(entre) >= 2 and all((x, a[1]) not in pos and (x, b[1]) not in pos for x in entre)
        if a[1] - b[1] >= 2 or trou:
            reels += 1
    if reels < SAUTS_REELS_MIN:
        return {"ok": False, "sauts_reels": reels, "carte": carte(g, ch, ch[len(ch) // 2][0], ch, largeur=60), "motif": f"niveau trop plat : seulement {reels} vrai(s) saut(s) (montée ≥ 2 tuiles "
                f"ou trou ≥ 2 tuiles) sur le chemin — il en faut au moins {SAUTS_REELS_MIN} ; NE RABOTE PAS les niveaux, "
                "règle la physique"}
    return {"ok": True, "sauts_reels": reels, "longueur": len(ch)}


# ── 19/11/2026 (course V12) : un verdict STABLE ──────────────────────────────────────────────────────────────────────
# Constat : à 22:46 la mesure est ✅ ; à 22:48, SANS aucun changement de code, elle est ❌ sur 3 niveaux (temps en
# l'air lu 0,59 s au lieu de 0,63 s → saut « à la limite »). Qwen a alors retouché des niveaux bons (8 min), puis la
# même bascule a fait échouer tout l'essai de la dernière étape. Trois protections : la sonde saute 3 fois (médiane) ;
# un code INCHANGÉ depuis une mesure ✅ reprend ce résultat sans rejouer ; et si seuls les niveaux échouent alors que
# niveaux, héros, hauteur de saut et vitesse sont ceux de la dernière mesure ✅, l'écart sur le temps en l'air est du
# bruit de mesure : on juge avec la physique de référence.
TOLERANCE_REF = 0.03       # hauteur de saut et vitesse : même jeu si l'écart est ≤ 3 %
TOLERANCE_TEMPS = 0.10     # temps en l'air : bruit accepté ≤ 10 % (observé : 0,59 à 0,63 s, soit 7 %)
EXT_JEU = (".js", ".mjs", ".html", ".css", ".json", ".png", ".gif", ".jpg", ".webp")
HORS_JEU = (".git", ".pilote", "node_modules", "tests", "test")


def empreinte(dossier: Path) -> str:
    """Empreinte du JEU (code, pages, données, images — hors tests, .pilote, .git) : même empreinte = même jeu."""
    h = hashlib.sha1()
    dossier = Path(dossier)
    for f in sorted(dossier.rglob("*")):
        rel = f.relative_to(dossier)
        if not f.is_file() or rel.parts[0] in HORS_JEU or f.suffix.lower() not in EXT_JEU or ".test." in f.name:
            continue
        h.update(str(rel).encode())
        h.update(b"\0")
        h.update(f.read_bytes())
    return h.hexdigest()


def _proche(a, b, tol: float) -> bool:
    return bool(a) and bool(b) and abs(a - b) <= tol * abs(b)


def meme_jeu(m: dict, ref: dict) -> bool:
    """Vrai si la mesure m décrit le même jeu que la mesure de référence (✅) : mêmes grilles, même héros, même tuile,
    hauteur de saut et vitesse à TOLERANCE_REF près, temps en l'air à TOLERANCE_TEMPS près."""
    try:
        return (m.get("grilles") == ref.get("grilles") and m.get("heros") == ref.get("heros")
                and m.get("tuile") == ref.get("tuile")
                and _proche(m["saut"]["hauteur"], ref["saut"]["hauteur"], TOLERANCE_REF)
                and _proche(m["vitesse"], ref["vitesse"], TOLERANCE_REF)
                and _proche(m["saut"]["enLair"], ref["saut"]["enLair"], TOLERANCE_TEMPS))
    except (KeyError, TypeError):
        return False


def verdict(m: dict, reference: dict | None = None) -> dict:
    """{"ok", "problemes": [...], "chiffres": {...}} à partir du JSON de la sonde. `reference` (19/11/2026) = mesure
    brute de la dernière fois où CE jeu a été ✅ : sert seulement à écarter le bruit de mesure (voir plus haut)."""
    v = _verdict(m)
    if v["ok"] or not reference or not meme_jeu(m, reference):
        return v
    if any(not x.startswith(("niveau ", "CARTE du niveau")) for x in v["problemes"]):
        return v                                   # un vrai défaut (saut trop bas, héros trop petit…) reste un refus
    v2 = _verdict({**m, "saut": reference["saut"], "vitesse": reference["vitesse"]})
    if not v2["ok"]:
        return v
    v2["chiffres"]["note"] = (f"temps en l'air lu {m['saut']['enLair']:.2f} s cette fois contre "
                              f"{reference['saut']['enLair']:.2f} s à la dernière mesure ✅ du même jeu : bruit de mesure")
    return v2


def _verdict(m: dict) -> dict:
    pb = []
    if m.get("erreurs"):
        pb += m["erreurs"][:5]
    if not m.get("contrat"):
        return {"ok": False, "problemes": pb or ["contrat window.__mesure absent"], "chiffres": {}}
    t = m["tuile"]
    p = physique(m)
    ch = {}
    if not p:
        pb.append("le héros ne décolle pas (touche de saut ? auSol ?) : saut non mesurable")
        return {"ok": False, "problemes": pb, "chiffres": ch}
    H = p["H"] / t
    ch["saut_tuiles"] = round(H, 2)
    ch["temps_en_lair_s"] = round(p["T"], 2)
    ch["vitesse_tuiles_s"] = round(p["vx"] / t, 1)
    ch["distance_saut_tuiles"] = round(p["vx"] * p["T"] / t, 1)
    if H < SAUT_MIN:
        pb.append(f"saut trop bas : {H:.1f} tuiles (minimum {SAUT_MIN}, vrais jeux : médiane 3,6, Celeste 3,6, Mario 4,1) — augmente l'impulsion "
                  "du saut (v0 = √(2·g·h)), NE baisse PAS les obstacles")
    hh = (m.get("heros") or {}).get("hauteur") or 0
    if hh:
        ch["saut_heros"] = round(p["H"] / hh, 2)
        if p["H"] / hh < SAUT_HEROS_MIN:
            pb.append(f"saut trop bas pour la taille du héros : {p['H'] / hh:.1f} fois sa hauteur (minimum {SAUT_HEROS_MIN})")
    if not EN_LAIR[0] <= p["T"] <= EN_LAIR[1]:
        pb.append(f"temps en l'air de {p['T']:.2f} s (attendu {EN_LAIR[0]} à {EN_LAIR[1]} s) : saut "
                  + ("plombé, gravité trop forte" if p["T"] < EN_LAIR[0] else "flottant, gravité trop faible"))
    ps = (m.get("petit_saut") or {}).get("hauteur") or 0
    ch["petit_saut_ratio"] = round(ps / p["H"], 2) if p["H"] else None
    if ps and ps / p["H"] > PETIT_SAUT_MAX:
        pb.append(f"saut non variable : touche tapée = {ps / p['H']:.0%} du grand saut (maximum {PETIT_SAUT_MAX:.0%}) — "
                  "coupe la vitesse montante quand on relâche")
    if ch["distance_saut_tuiles"] < DISTANCE_MIN:
        pb.append(f"saut trop court en longueur : {ch['distance_saut_tuiles']} tuiles (minimum {DISTANCE_MIN})")
    hr = m["heros"]["hauteur"] / max(m["vue"]["hauteur"], 1)
    ch["heros_ecran"] = f"1/{round(1 / hr) if hr else '∞'}"
    if hr < HEROS_ECRAN_MIN:
        pb.append(f"héros trop petit à l'écran (1/{round(1 / hr)} de la hauteur visible, minimum 1/{round(1 / HEROS_ECRAN_MIN)}) "
                  "— montre moins de monde (zoom) ou agrandis le héros")
    elif hr > HEROS_ECRAN_MAX:
        pb.append("héros trop grand à l'écran : on ne voit pas venir les obstacles")
    tv = m["vue"]["largeur"] / t
    ch["tuiles_visibles"] = round(tv, 1)
    if not TUILES_VUE[0] <= tv <= TUILES_VUE[1]:
        pb.append(f"{tv:.0f} tuiles visibles en largeur (attendu {TUILES_VUE[0]} à {TUILES_VUE[1]})")
    a = m.get("affichage") or {}
    if a:
        r = max(a["largeur"] / a["fenetre_l"], a["hauteur"] / a["fenetre_h"])
        ch["remplissage"] = f"{r:.0%}"
        if r < REMPLISSAGE_MIN:
            pb.append(f"le jeu n'occupe que {r:.0%} de la fenêtre : il doit la REMPLIR (mise à l'échelle)")
    niveaux = []
    for i, niv in enumerate(m.get("grilles") or []):
        r = analyser_niveau(niv, p, m["heros"])
        niveaux.append(r)
        if not r["ok"]:
            pb.append(f"niveau {i + 1} : {r['motif']}")
            if r.get("carte") and not any("CARTE" in x for x in pb):
                pb.append(f"CARTE du niveau {i + 1} autour du blocage :\n{r['carte']}")
    ch["niveaux"] = [("✅" if r["ok"] else "❌") + (f" {r.get('sauts_reels')} sauts" if "sauts_reels" in r else "") for r in niveaux]
    if not niveaux:
        pb.append("aucune grille de niveau exposée (grille())")
    return {"ok": not pb, "problemes": pb, "chiffres": ch}


class _Silence(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


def _lire_etat(etat: Path | None) -> dict:
    try:
        return json.loads(Path(etat).read_text()) if etat and Path(etat).is_file() else {}
    except (OSError, ValueError):
        return {}


def deja_conforme(dossier: Path, etat: Path | None) -> bool:
    """19/11/2026 : vrai si CE code (même empreinte) a déjà été mesuré ✅ — la barrière n'exige pas de re-mesure."""
    e = _lire_etat(etat)
    return bool(e.get("ok")) and e.get("empreinte") == empreinte(dossier)


def _sonder(dossier: Path) -> dict:
    """Sert le projet et lance la sonde : JSON brut de jeu_mesurer.cjs."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Silence, directory=str(dossier)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = subprocess.run(["node", str(SONDE), f"http://127.0.0.1:{srv.server_address[1]}/index.html"],
                           capture_output=True, text=True, timeout=240)
        return json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
    except Exception as e:  # noqa: BLE001
        return {"erreurs": [f"mesure impossible : {type(e).__name__} {e}"]}
    finally:
        srv.shutdown()
        srv.server_close()


def _texte(v: dict) -> str:
    lignes = ["📏 jeu_mesurer — " + ("✅ CONFORME" if v["ok"] else "❌ NON CONFORME")]
    if v["chiffres"]:
        lignes.append("Mesuré en jouant : " + " · ".join(f"{k} = {x}" for k, x in v["chiffres"].items()))
    lignes += [f"- {x}" for x in v["problemes"]]
    return "\n".join(lignes)


def mesurer(dossier: Path, etat: Path | None = None, sonder=None) -> dict:
    """Renvoie {"ok", "problemes", "chiffres", "texte"}. `etat` (19/11/2026) = fichier HORS du dépôt où Pilote garde la
    dernière mesure ✅ du projet (empreinte du code + mesure brute) : un code inchangé reprend ce résultat sans rejouer
    ("repris": True), et une re-mesure du même jeu ne bascule plus sur un simple bruit de chronométrage.
    `sonder` : doublure de la sonde pour les tests."""
    dossier = Path(dossier)
    e = _lire_etat(etat)
    emp = empreinte(dossier) if etat else ""
    if etat and e.get("ok") and e.get("empreinte") == emp and e.get("verdict"):
        v = dict(e["verdict"])
        v["repris"] = True
        v["texte"] = (_texte(v) + f"\n(code INCHANGÉ depuis la mesure ✅ de {e.get('quand', '?')} : résultat repris, "
                      "inutile de relancer jeu_mesurer tant que tu ne modifies pas le jeu)")
        return v
    m = (sonder or _sonder)(dossier)
    v = verdict(m, e.get("mesure") if e.get("ok") else None)
    v["texte"] = _texte(v)
    if etat and v["ok"]:
        try:
            Path(etat).parent.mkdir(parents=True, exist_ok=True)
            brut = {k: m.get(k) for k in ("tuile", "heros", "saut", "vitesse", "grilles")}
            Path(etat).write_text(json.dumps({"ok": True, "empreinte": emp, "quand": time.strftime("%H:%M:%S"),
                                              "mesure": brut, "verdict": {k: v[k] for k in ("ok", "problemes", "chiffres")}},
                                             ensure_ascii=False))
        except OSError:
            pass
    return v
