"""Crée les tâches du banc CAO (05/12/2026) : énoncé, solution de référence CACHÉE (ref.py, jamais copiée dans le
projet), attendu.json (points de contrôle ; le volume est rempli par calibrer.py à partir de la référence)."""
import json
from pathlib import Path

ICI = Path(__file__).parent

INTRO = """Tu modélises des pièces **à imprimer en 3D** (Elegoo Centauri Carbon 2, FDM, buse 0,4) en Python avec
**build123d** (CAO, noyau OpenCascade). Outils :
- `cao_modeliser` : tu donnes le script complet (`from build123d import *`) qui définit `piece` (ou `pieces` = {nom: pièce}
  pour plusieurs morceaux). Il est exécuté en bac à sable, enregistré dans `piece.py`, et produit `<nom>.step`, `.stl`,
  `.3mf` dans le projet avec les mesures (dimensions, volume, validité, étanchéité). Le script peut faire des `print()`.
- `cao_apercu` : produit une image 4 vues (`*_apercu.png`) à regarder avec `voir_image`.
- `executer` : bash dans le projet ; l'interpréteur Python qui a build123d est
  `/home/user/scripts/cao_mcp/.venv/bin/python3` (doc : `help(...)`, sources dans son site-packages).
Unités : millimètres. Le repère, les cotes et les noms de fichiers de l'énoncé sont **impératifs** : la pièce est
vérifiée par des mesures exactes. Chaque pièce est un **seul solide**, posée sur **Z = 0** (son point le plus bas).

"""

T = {}

T["equerre"] = dict(
    enonce="""# Équerre de fixation
Fichier attendu : `piece.step` (variable `piece`).
- **Semelle** : x de −30 à 30, y de −15 à 15, z de 0 à 4.
- **Aile verticale** : x de −30 à 30, y de −15 à −11, z de 0 à 44.
- **Congé intérieur** de rayon 3 mm sur l'arête entre le dessus de la semelle (z = 4) et la face intérieure de l'aile
  (y = −11), sur toute la longueur.
- **2 trous verticaux** traversant la semelle, Ø 4,5 mm, centres en (x = ±20, y = 3).
- **2 trous horizontaux** traversant l'aile (axe Y), Ø 4,5 mm, centres en (x = ±20, z = 30).
""",
    ref="""from build123d import *
with BuildPart() as p:
    with Locations((0, 0, 0)):
        Box(60, 30, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
    with Locations((0, -13, 0)):
        Box(60, 4, 44, align=(Align.CENTER, Align.CENTER, Align.MIN))
    arete = p.edges().filter_by(Axis.X).filter_by_position(Axis.Z, 3.99, 4.01).filter_by_position(Axis.Y, -11.01, -10.99)
    fillet(arete, radius=3)
    with Locations((20, 3, 0), (-20, 3, 0)):
        Cylinder(2.25, 10, mode=Mode.SUBTRACT)
    with Locations(Location((20, 0, 30), (90, 0, 0)), Location((-20, 0, 30), (90, 0, 0))):
        Cylinder(2.25, 40, mode=Mode.SUBTRACT)
piece = p.part
""",
    attendu={"pieces": {"piece": {"fichier": "piece.step", "dims": [60, 30, 44], "tol_vol": 0.005,
        "dedans": [[0, 5, 2, "semelle"], [0, -13, 30, "aile"], [0, -10.6, 4.4, "congé (matière dans l'angle)"],
                   [25, 3, 2, "semelle à côté du trou"], [20, 3, 4.5 - 4.5 + 0.2, "semelle sous… (bord du trou)"]],
        "dehors": [[20, 3, 2, "trou vertical droit"], [-20, 3, 2, "trou vertical gauche"],
                   [20, -13, 30, "trou horizontal droit"], [-20, -13, 30, "trou horizontal gauche"],
                   [0, -8.5, 6.5, "au-delà du congé (rayon 3, pas plus)"], [0, 5, 4.5, "au-dessus de la semelle"]],
        "rayons": [2.25, 3.0]}}})
# le point « bord du trou » doit être DANS la matière : à 2,2 mm… on le remplace proprement :
T["equerre"]["attendu"]["pieces"]["piece"]["dedans"][4] = [22.6, 3, 2, "semelle juste au bord du trou (r = 2,6)"]

T["boitier"] = dict(
    enonce="""# Boîtier et couvercle emboîtable
Deux pièces, variable `pieces = {"boite": ..., "couvercle": ...}` → fichiers `boite.step` et `couvercle.step`.
Chaque pièce est posée sur Z = 0 et centrée en X/Y sur l'origine.
- **boite** : extérieur 80 × 50 × 30 mm (X × Y × Z), ouverte en haut, parois de 2 mm, fond de 2 mm.
  Les 4 arêtes verticales EXTÉRIEURES sont arrondies (rayon 3) ; l'intérieur reste à angles vifs.
- **couvercle** (imprimé à l'envers) : plaque 80 × 50 × 2 (z de 0 à 2) aux 4 coins verticaux arrondis (rayon 3),
  avec dessus une **lèvre** qui rentre dans la boîte avec **0,3 mm de jeu par côté** : cadre rectangulaire de
  1,5 mm d'épaisseur, de z = 2 à z = 6, dont le contour EXTÉRIEUR est l'intérieur de la boîte diminué du jeu
  (angles vifs).
""",
    ref="""from build123d import *
with BuildPart() as b:
    Box(80, 50, 30, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(b.edges().filter_by(Axis.Z), radius=3)
    with Locations((0, 0, 2)):
        Box(76, 46, 30, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
with BuildPart() as c:
    Box(80, 50, 2, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(c.edges().filter_by(Axis.Z), radius=3)
    with Locations((0, 0, 2)):
        Box(75.4, 45.4, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
        Box(72.4, 42.4, 4, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
pieces = {"boite": b.part, "couvercle": c.part}
""",
    attendu={"pieces": {
        "boite": {"fichier": "boite.step", "dims": [80, 50, 30], "tol_vol": 0.005,
                  "dedans": [[0, 0, 1, "fond"], [39, 0, 15, "paroi X"], [0, 24, 15, "paroi Y"], [38.2, 23.2, 29.5, "angle intérieur vif"]],
                  "dehors": [[0, 0, 15, "intérieur"], [37.8, 0, 15, "intérieur contre la paroi (paroi = 2 mm)"],
                             [39.7, 24.7, 15, "coin extérieur arrondi"], [0, 0, 30.5, "au-dessus (ouverte)"],
                             [0, 0, 2.2, "fond = 2 mm"]],
                  "rayons": [3.0]},
        "couvercle": {"fichier": "couvercle.step", "dims": [80, 50, 6], "tol_vol": 0.005,
                      "dedans": [[0, 0, 1, "plaque"], [37.0, 0, 4, "lèvre côté X"], [0, 22.0, 4, "lèvre côté Y"]],
                      "dehors": [[37.9, 0, 4, "jeu de 0,3 côté X"], [0, 22.9, 4, "jeu de 0,3 côté Y"],
                                 [35.9, 0, 4, "intérieur de la lèvre (épaisseur 1,5)"], [0, 0, 4, "centre de la lèvre"],
                                 [39.7, 24.7, 1, "coin arrondi"], [37, 0, 6.3, "lèvre haute de 4 (z 2→6)"]]}}})

T["engrenage"] = dict(
    enonce="""# Engrenage droit à développante
Fichier : `piece.step`. Roue dentée droite, **module 1,5**, **18 dents**, angle de pression **20°**, profil en
**développante de cercle**, sans déport : diamètre primitif 27, diamètre de tête 30, diamètre de pied 23,25
(creux = 1,25 × module). Épaisseur 8 mm (z de 0 à 8), axe Z centré sur l'origine. Une dent est centrée sur
l'axe +X. Alésage pour arbre en D : cercle Ø 8 avec un méplat à x = +3,5 (la matière remplit la partie x > 3,5 du
cercle). Arrondis de pied facultatifs.
""",
    ref="""from build123d import *
import math
m, z, alpha = 1.5, 18, math.radians(20)
rp, rb, ra, rf = m * z / 2, m * z / 2 * math.cos(alpha), m * z / 2 + m, m * z / 2 - 1.25 * m
def inv(a): return math.tan(a) - a
demi = math.pi / (2 * z) + inv(alpha)          # demi-angle de la dent au cercle de base
def point(r, cote):
    a = math.acos(min(1, rb / r)) if r >= rb else 0.0
    th = demi - inv(a)
    return (r * math.cos(th), cote * r * math.sin(th))
rs = [rb + (ra - rb) * i / 30 for i in range(31)]
flanc = [point(r, 1) for r in rs]
dent = [(rf * math.cos(demi), rf * math.sin(demi))] + flanc + [point(r, -1) for r in reversed(rs)] + [(rf * math.cos(demi), -rf * math.sin(demi))]
with BuildPart() as p:
    Cylinder(rf + 0.01, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
    for k in range(z):
        with BuildSketch(Plane.XY.rotated((0, 0, 360 * k / z))):
            Polygon(*dent, align=None)
        extrude(amount=8)
    with BuildSketch():
        Circle(4)
        with Locations((3.5 + 2, 0)):
            Rectangle(4, 10, mode=Mode.SUBTRACT)
    extrude(amount=8, mode=Mode.SUBTRACT)
piece = p.part
""",
    attendu={"pieces": {"piece": {"fichier": "piece.step", "dims": [30, 29.9, 8], "tol": 0.25, "tol_vol": 0.02,
        "dedans": [[14.5, 0, 4, "sommet de la dent sur +X"], [3.75, 0, 4, "méplat (matière x > 3,5)"],
                   [11.4, 5, 4, "anneau plein sous le pied"]],
        "dehors": [[0, 0, 4, "alésage"], [-3.75, 0, 4, "alésage côté rond"], [3.4, 0, 4, "alésage avant le méplat"],
                   [14.5 * 0.9848, 14.5 * 0.1736, 4, "creux entre deux dents (10°)"], [15.3, 0, 4, "au-delà de la tête"]],
        "anneaux": [{"r": 14.2, "z": 4, "transitions": 36, "poids": 10, "libelle": "18 dents (r = 14,2)"},
                    {"r": 13.5, "z": 4, "fraction": 0.5, "tol_frac": 0.06, "libelle": "épaisseur de dent au primitif"},
                    {"r": 11.4, "z": 4, "fraction": 1.0, "tol_frac": 0.001, "libelle": "pied plein (r = 11,4)"}]}}})

T["reduction"] = dict(
    enonce="""# Réduction de tuyau
Fichier : `piece.step`. Pièce de révolution d'axe Z, creuse de part en part, parois de 2 mm partout :
- z de 0 à 25 : tube Ø extérieur 32, Ø intérieur 28 ;
- z de 25 à 45 : cône de transition (extérieur de Ø 32 à Ø 20, intérieur de Ø 28 à Ø 16, linéaires) ;
- z de 45 à 70 : tube Ø extérieur 20, Ø intérieur 16.
""",
    ref="""from build123d import *
with BuildPart() as p:
    with BuildSketch(Plane.XZ):
        Polygon((8, 70), (10, 70), (10, 45), (16, 25), (16, 0), (14, 0), (14, 25), (8, 45), align=None)
    revolve(axis=Axis.Z)
piece = p.part
""",
    attendu={"pieces": {"piece": {"fichier": "piece.step", "dims": [32, 32, 70], "tol_vol": 0.005,
        "dedans": [[15, 0, 10, "paroi du gros tube"], [0, -15, 10, "paroi du gros tube (−Y)"], [12, 0, 35, "paroi du cône à mi-hauteur"],
                   [9, 0, 60, "paroi du petit tube"]],
        "dehors": [[0, 0, 10, "passage z=10"], [0, 0, 35, "passage z=35"], [0, 0, 60, "passage z=60"],
                   [13.5, 0, 10, "intérieur du gros tube (Ø 28)"], [13.4, 0, 35, "extérieur du cône (r 13 à z=35)"],
                   [10.6, 0, 35, "intérieur du cône (r 11 à z=35)"], [10.5, 0, 60, "extérieur du petit tube"],
                   [7.6, 0, 60, "intérieur du petit tube (Ø 16)"]],
        "rayons": [16.0, 14.0, 10.0, 8.0]}}})

T["plaque"] = dict(
    enonce="""# Plaque percée avec fraisurages et lumière
Fichier : `piece.step`. Plaque 100 × 60 × 3 mm (x de −50 à 50, y de −30 à 30, z de 0 à 3), 4 coins verticaux
arrondis (rayon 6).
- **4 trous fraisés** pour vis M4 tête fraisée : perçage Ø 4,5 traversant, **fraisure à 90°** de Ø 8,5 sur la face
  du dessus (z = 3), centres en (±42, ±22).
- **Lumière oblongue** traversante au centre : longueur hors-tout 40 mm selon X, largeur 10 mm, extrémités en
  demi-cercles (rayon 5).
""",
    ref="""from build123d import *
with BuildPart() as p:
    Box(100, 60, 3, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(p.edges().filter_by(Axis.Z), radius=6)
    with Locations(Plane.XY.offset(3)):
        with GridLocations(84, 44, 2, 2):
            CounterSinkHole(radius=2.25, counter_sink_radius=4.25, counter_sink_angle=90)
    with BuildSketch():
        SlotCenterToCenter(30, 10)
    extrude(amount=3, mode=Mode.SUBTRACT)
piece = p.part
""",
    attendu={"pieces": {"piece": {"fichier": "piece.step", "dims": [100, 60, 3], "tol_vol": 0.005,
        "dedans": [[0, 10, 1.5, "plaque"], [44.5, 22, 0.5, "autour du perçage en bas (r 2,5)"],
                   [45.5, 22, 2.0, "fraisure : matière à r 3,5 pour z = 2"], [0, 5.3, 1.5, "bord de la lumière (largeur 10)"],
                   [21, 0, 1.5, "au-delà de la lumière (longueur 40)"], [19, 4.5, 1.5, "coin hors du demi-cercle"]],
        "dehors": [[42, 22, 1.5, "trou (+,+)"], [-42, 22, 1.5, "trou (−,+)"], [42, -22, 1.5, "trou (+,−)"], [-42, -22, 1.5, "trou (−,−)"],
                   [45.0, 22, 2.0, "fraisure : vide à r 3,0 pour z = 2"], [46.0, 22, 2.9, "fraisure Ø 8,5 en surface"],
                   [49.5, 29.5, 1.5, "coin arrondi"], [0, 0, 1.5, "lumière"], [19.5, 0, 1.5, "bout de la lumière"],
                   [0, 4.8, 1.5, "lumière largeur"]],
        "rayons": [2.25, 6.0, 5.0]}}})

T["entretoise"] = dict(
    enonce="""# Entretoise avec logement d'écrou
Fichier : `piece.step`. Cylindre Ø 12, hauteur 20 (z de 0 à 20), axe Z centré sur l'origine.
- Perçage traversant Ø 3,4 sur l'axe.
- **Logement d'écrou M3** à la base : prisme hexagonal de **5,6 mm sur plats** (plats perpendiculaires à X :
  largeur en X = 5,6), profond de **2,6 mm** (z de 0 à 2,6).
""",
    ref="""from build123d import *
with BuildPart() as p:
    Cylinder(6, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    Cylinder(1.7, 20, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    with BuildSketch():
        RegularPolygon(5.6 / 2 / 0.8660254037844386, 6, rotation=30)
    extrude(amount=2.6, mode=Mode.SUBTRACT)
piece = p.part
""",
    attendu={"pieces": {"piece": {"fichier": "piece.step", "dims": [12, 12, 20], "tol_vol": 0.005,
        "dedans": [[2.0, 0, 10, "autour du perçage (r 2)"], [2.95, 0, 1, "au-delà du plat (x 2,8)"],
                   [0, 3.4, 1, "au-delà du sommet (r 3,23)"], [2.5, 0, 3.0, "au-dessus du logement (prof. 2,6)"], [5.8, 0, 10, "paroi"]],
        "dehors": [[0, 0, 10, "perçage"], [1.6, 0, 10, "perçage Ø 3,4"], [2.65, 0, 1, "logement : plat à 2,8"],
                   [0, 3.1, 1, "logement : sommet sur Y"], [2.5, 0, 2.4, "logement profond de 2,6"], [6.1, 0, 10, "Ø 12"]],
        "rayons": [6.0, 1.7]}}})

for tid, t in T.items():
    d = ICI / "taches" / tid
    d.mkdir(parents=True, exist_ok=True)
    (d / "enonce.md").write_text(INTRO + t["enonce"])
    (d / "ref.py").write_text(t["ref"])
    (d / "attendu.json").write_text(json.dumps(t["attendu"], ensure_ascii=False, indent=1))
    (d / "noter.py").write_text("import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
                                "from commun_cao import noter_attendu  # noqa: E402\n\n\ndef noter(p):\n"
                                "    return noter_attendu(p, Path(__file__).parent / 'attendu.json')\n")
print("tâches :", ", ".join(T))
