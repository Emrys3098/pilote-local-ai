import math, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
from commungarmin import noter as _noter, etats, proche

TESTS = '''import Toybox.Lang;
import Toybox.Test;
(:test) function testCacheCapSud(logger as Logger) as Boolean {
    var c = Nav.capDeg(43.9d, 4.3d, 43.8d, 4.3d); return c > 179.5d && c < 180.5d;
}
(:test) function testCacheCapOuest(logger as Logger) as Boolean {
    var c = Nav.capDeg(43.8d, 4.31d, 43.8d, 4.3d); return c > 269.0d && c < 271.0d;
}
(:test) function testCacheDistance(logger as Logger) as Boolean {
    var d = Nav.distanceM(43.8367d, 4.3601d, 43.8456932d, 4.3601d); return d > 995.0d && d < 1005.0d;
}
(:test) function testCacheFlecheDerriere(logger as Logger) as Boolean {
    var f = Nav.flecheDeg(180.0d, 0.0d); return f > 179.0d && f < 181.0d;
}
(:test) function testCacheFlecheBouclage(logger as Logger) as Boolean {
    var f = Nav.flecheDeg(10.0d, 350.0d); logger.debug("f=" + f); return f > 19.0d && f < 21.0d;
}
(:test) function testCacheFlecheGauche(logger as Logger) as Boolean {
    var f = Nav.flecheDeg(0.0d, 90.0d); return f > 269.0d && f < 271.0d;
}
'''

def cap(a, b, c, d):
    p1, p2, dl = math.radians(a), math.radians(c), math.radians(d - b)
    return (math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) + 360) % 360

def hv(a, b, c, d, R=6371000):
    p1, p2 = math.radians(a), math.radians(c)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))

def ecart(a, b):
    return abs((a - b + 180) % 360 - 180)

def scenario(g, console):
    rap, s = [], 0.0
    g.gps("43.8367,4.3601;43.8411966,4.3601", 50); time.sleep(56)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"nord 500 m : {x or 'aucune ligne ETAT'}")
    if proche(x.get("dist_depart"), 500, 25): s += 0.2
    if isinstance(x.get("cap_depart"), float) and ecart(x["cap_depart"], 180) <= 10: s += 0.1
    if isinstance(x.get("fleche"), float) and ecart(x["fleche"], 180) <= 12: s += 0.1
    g.gps("43.8411966,4.3601;43.8411966,4.365085", 40); time.sleep(46)
    e = etats(console()); x = e[-1] if e else {}
    cd, dd = cap(43.8411966, 4.365085, 43.8367, 4.3601), hv(43.8411966, 4.365085, 43.8367, 4.3601)
    rap.append(f"puis est 400 m : {x or '-'} (attendu dist {dd:.0f}, cap {cd:.0f}, flèche {(cd - 90) % 360:.0f})")
    if proche(x.get("dist_depart"), dd, 30): s += 0.15
    if isinstance(x.get("cap_depart"), float) and ecart(x["cap_depart"], cd) <= 10: s += 0.1
    if isinstance(x.get("cap_route"), float) and ecart(x["cap_route"], 90) <= 10: s += 0.1
    if isinstance(x.get("fleche"), float) and ecart(x["fleche"], (cd - 90) % 360) <= 12: s += 0.1
    g.action("bouton", "enter")
    g.gps("43.8411966,4.365085;43.8411966,4.366332", 10); time.sleep(16)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"après enter (+100 m est) : {x or '-'}")
    if proche(x.get("dist_depart"), 100, 25): s += 0.15
    return s, " | ".join(map(str, rap))

APP = ["fenix847mm", "epix2pro47mm"]

def noter(projet):
    return _noter(projet, APP, TESTS, scenario,
                  question_vision="Voit-on une flèche dessinée et une distance, sans texte coupé par le bord rond ?")
