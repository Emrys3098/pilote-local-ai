import math, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
from commungarmin import noter as _noter, etats, proche

TESTS = '''import Toybox.Lang;
import Toybox.Test;
(:test) function testCacheEta(logger as Logger) as Boolean { return Nav.etaS(500.0d, 5.0d) == 100; }
(:test) function testCacheEtaArrondi(logger as Logger) as Boolean { return Nav.etaS(101.0d, 2.0d) == 51; }
(:test) function testCacheEtaArret(logger as Logger) as Boolean { return Nav.etaS(500.0d, 0.1d) == -1; }
(:test) function testCacheCap(logger as Logger) as Boolean {
    var c = Nav.capDeg(43.8367d, 4.3601d, 43.8381d, 4.3561d); logger.debug("c=" + c); return c > 290.0d && c < 300.0d;
}
(:test) function testCacheDistance(logger as Logger) as Boolean {
    var d = Nav.distanceM(43.8367d, 4.3601d, 43.8381d, 4.3561d); logger.debug("d=" + d); return d > 350.0d && d < 365.0d;
}
'''

def scenario(g, console):
    rap, s = [], 0.0
    g.gps("43.8367,4.3601", 1); time.sleep(6)
    g.action("bouton", "down"); time.sleep(1)
    g.action("bouton", "enter"); time.sleep(4)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"après choix : {x or 'aucune ligne ETAT'}")
    if x.get("cible") == 2.0: s += 0.2
    if proche(x.get("dist"), 357, 20): s += 0.1
    # vers la Maison Carrée à 5 m/s (357 m ≈ 72 s), puis immobile sur place
    g.gps("43.8367,4.3601;43.8374,4.3581;43.8381,4.3561", 36); time.sleep(40)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"à mi-chemin : {x or '-'}")
    if isinstance(x.get("dist"), float) and 60 < x["dist"] < 260: s += 0.1
    if isinstance(x.get("eta_s"), float) and isinstance(x.get("dist"), float) and x["eta_s"] > 0 \
            and abs(x["eta_s"] - x["dist"] / 5) <= max(8, 0.3 * x["dist"] / 5): s += 0.15
    if isinstance(x.get("cap"), float) and abs(((x["cap"] - 295) + 180) % 360 - 180) <= 15: s += 0.1
    time.sleep(36)
    g.gps("43.8381,4.3561", 1); time.sleep(10)      # immobile sur place : les positions continuent d'arriver
    tout = etats(console())
    rap.append(f"arrivée : {tout[-1] if tout else '-'} ; arrive=1 vu : {any(t.get('arrive') == 1.0 for t in tout)}")
    if any(t.get("arrive") == 1.0 and t.get("cible") == 2.0 for t in tout): s += 0.15
    if tout and tout[-1].get("cible") == 3.0: s += 0.2
    return s, " | ".join(map(str, rap))

APP = ["fenix847mm", "epix2pro47mm"]

def noter(projet):
    return _noter(projet, APP, TESTS, scenario,
                  question_vision="Voit-on un écran de navigation (nom de lieu, distance, flèche) lisible et non coupé ?")
