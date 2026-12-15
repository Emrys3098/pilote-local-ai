import re, struct, sys, time, json, hashlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
from commungarmin import noter as _noter, etats

TESTS = '''import Toybox.Lang;
import Toybox.Test;
(:test) function testCacheAjout(logger as Logger) as Boolean {
    return Saisie.ajouter(Saisie.ajouter("", "5"), "7").equals("57");
}
(:test) function testCacheEfface(logger as Logger) as Boolean {
    return Saisie.ajouter("123", "C").equals("") && Saisie.ajouter("12", "OK").equals("12");
}
(:test) function testCacheMax(logger as Logger) as Boolean {
    return Saisie.ajouter("123456", "7").equals("123456");
}
(:test) function testCacheZone(logger as Logger) as Boolean {
    var z = [[0, 0, 10, 10], [10, 0, 10, 10], [0, 10, 20, 5]];
    return Saisie.zoneSous(z, 5, 5) == 0 && Saisie.zoneSous(z, 10, 3) == 1 && Saisie.zoneSous(z, 19, 14) == 2
        && Saisie.zoneSous(z, 20, 3) == -1 && Saisie.zoneSous(z, 3, 15) == -1;
}
'''

APP = ["descentmk351mm", "descentmk343mm"]
MODELE = Path.home() / "scripts/atelier_code/modele_garmin/resources/drawables/icon.png"


def _ecran(cons):
    """(dernier écran, zones du dernier dessin)"""
    nom, zones = None, {}
    for l in cons.splitlines():
        m = re.search(r"\bECRAN\s+(\w+)", l)
        if m:
            nom, zones = m[1], {}
            continue
        z = re.search(r"\bZONE\s+(\w+)\s+(-?\d+)\s+(-?\d+)\s+(\d+)\s+(\d+)", l)
        if z:
            zones[z[1]] = tuple(int(v) for v in z.groups()[1:])
    return nom, zones


def _attendre(console, n0, motif=r"\bECRAN\s+\w+", delai=10.0):
    """La console du simulateur arrive par paquets : attendre qu'une NOUVELLE ligne (motif) apparaisse après n0."""
    fin = time.time() + delai
    while time.time() < fin:
        c = console()
        if re.search(motif, c[n0:]):
            time.sleep(0.8)       # laisser finir le dessin (lignes ZONE)
            return
        time.sleep(0.5)


def _agir(g, console, *a, motif=r"\bECRAN\s+\w+", **k):
    n0 = len(console())
    g.action(*a, **k)
    _attendre(console, n0, motif)


def _toucher(g, console, nom, motif=r"\bECRAN\s+\w+"):
    _, zones = _ecran(console())
    if nom not in zones:
        return f"zone {nom} absente"
    x, y, w, h = zones[nom]
    _agir(g, console, "toucher", x=x + w // 2, y=y + h // 2, motif=motif)
    return ""


def _icone(projet):
    for f in Path(projet).rglob("*.xml"):
        if "bin" in f.parts:
            continue
        for bid, fn in re.findall(r'<bitmap\s+id="(\w+)"\s+filename="([^"]+)"', f.read_text(errors="replace")):
            if bid == "LauncherIcon" and (f.parent / fn).exists():
                b = (f.parent / fn).read_bytes()
                taille = struct.unpack(">II", b[16:24]) if b[:4] == b"\x89PNG" else None
                generique = MODELE.exists() and hashlib.md5(b).digest() == hashlib.md5(MODELE.read_bytes()).digest()
                return taille, generique
    return None, True


def faire_scenario(projet):
    def scenario(g, console):
        rap, s = [], 0.0
        _attendre(console, 0, r"ZONE ligne_2")
        g.action("toucher", x=227, y=12)   # 1er clic du simulateur = prise de focus de la fenêtre (zone vide, sans effet)
        time.sleep(1)
        nom, zones = _ecran(console())
        rap.append(f"démarrage : écran {nom}, zones {sorted(zones)}")
        if nom == "accueil" and {"ligne_0", "ligne_1", "ligne_2"} <= set(zones):
            s += 0.10
        rap.append(_toucher(g, console, "ligne_2") or "toucher ligne_2 (non surlignée)")
        nom, _ = _ecran(console())
        rap.append(f"→ {nom}")
        if nom == "aide":
            s += 0.20
        _agir(g, console, "bouton", "esc")
        nom, _ = _ecran(console())
        rap.append(f"back → {nom}")
        if nom == "accueil":
            s += 0.05
        rap.append(_toucher(g, console, "ligne_0") or "toucher ligne_0")
        nom, _ = _ecran(console())
        rap.append(f"→ {nom}")
        if nom == "pave":
            s += 0.05
        _toucher(g, console, "touche_5", motif=r"ETAT saisie=5\b"); _toucher(g, console, "touche_7", motif=r"ETAT saisie=57\b")
        e = etats(console()); x = e[-1] if e else {}
        rap.append(f"toucher 5 puis 7 : {x or 'aucune ligne ETAT'}")
        if str(x.get("saisie", "")).replace(".0", "") == "57":
            s += 0.25
        avant = str(x.get("saisie", ""))
        _agir(g, console, "bouton", "down"); _agir(g, console, "bouton", "enter", motif=r"ETAT saisie")
        e = etats(console()); x = e[-1] if e else {}
        rap.append(f"boutons down+start : {x or '-'}")
        if str(x.get("saisie", "")) != avant and len(str(x.get("saisie", "")).replace(".0", "")) == 3:
            s += 0.10
        _agir(g, console, "bouton", "esc")
        _agir(g, console, "bouton", "esc", motif=r"SORTIE")
        sortie = "SORTIE" in console()
        rap.append(f"back depuis l'accueil : {'SORTIE vue' if sortie else 'pas de SORTIE'}")
        if sortie and _ecran(console())[0] == "accueil":
            s += 0.15
        taille, generique = _icone(projet)
        rap.append(f"icône : {taille}, {'GÉNÉRIQUE' if generique else 'dessinée'}")
        if taille == (60, 60) and not generique:
            s += 0.10
        return s, " | ".join(map(str, rap))
    return scenario


def noter(projet):
    return _noter(projet, APP, TESTS, faire_scenario(projet),
                  poids=(0.2, 0.2, 0.6, 0.0))
