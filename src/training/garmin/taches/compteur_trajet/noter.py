import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
from commungarmin import noter as _noter, etats, proche

TESTS = '''import Toybox.Lang;
import Toybox.Test;
(:test) function testCacheDistance1km(logger as Logger) as Boolean {
    var d = Geo.distanceM(43.8367d, 4.3601d, 43.8456932d, 4.3601d);
    logger.debug("d=" + d); return d > 995.0d && d < 1005.0d;
}
(:test) function testCacheDistanceNulle(logger as Logger) as Boolean {
    return Geo.distanceM(43.8d, 4.3d, 43.8d, 4.3d) < 0.01d;
}
(:test) function testCacheDistanceLongue(logger as Logger) as Boolean {
    var d = Geo.distanceM(48.8566d, 2.3522d, 43.2965d, 5.3698d);   // Paris -> Marseille ~660,5 km
    logger.debug("d=" + d); return d > 659000.0d && d < 662000.0d;
}
(:test) function testCacheCapNord(logger as Logger) as Boolean {
    var c = Geo.capDeg(43.8d, 4.3d, 43.9d, 4.3d); return c < 0.5d || c > 359.5d;
}
(:test) function testCacheCapEst(logger as Logger) as Boolean {
    var c = Geo.capDeg(43.8d, 4.3d, 43.8d, 4.31d); return c > 89.0d && c < 91.0d;
}
(:test) function testCacheCapSudOuest(logger as Logger) as Boolean {
    var c = Geo.capDeg(43.8d, 4.3d, 43.79d, 4.2862d); logger.debug("c=" + c); return c > 220.0d && c < 230.0d;
}
'''

def scenario(g, console):
    rap, s = [], 0.0
    g.gps("43.8367,4.3601;43.8456932,4.3601", 100); time.sleep(106)
    e = etats(console())
    d1 = e[-1].get("dist_m") if e else None
    rap.append(f"après 1 km : {e[-1] if e else 'aucune ligne ETAT'}")
    if proche(d1, 1000, 40): s += 0.4
    if e and proche(e[-1].get("vit_kmh"), 36, 8): s += 0.1
    g.action("bouton", "enter")
    g.gps("43.8456932,4.3601;43.8456932,4.3663", 50); time.sleep(56)
    e = etats(console())
    rap.append(f"en pause +500 m : {e[-1] if e else '-'}")
    if e and e[-1].get("pause") == 1.0 and proche(e[-1].get("dist_m"), d1 or -1, 25): s += 0.25
    g.action("bouton", "enter")
    g.gps("43.8456932,4.3663;43.8483912,4.3663", 30); time.sleep(36)
    e = etats(console())
    rap.append(f"reprise +300 m : {e[-1] if e else '-'}")
    if e and e[-1].get("pause") == 0.0 and proche(e[-1].get("dist_m"), (d1 or 0) + 300, 45): s += 0.25
    return s, " | ".join(map(str, rap))

APP = ["fenix847mm", "epix2pro47mm"]
PROJET = None

def noter(projet):
    global PROJET
    PROJET = projet
    return _noter(projet, APP, TESTS, scenario,
                  question_vision="Le texte affiché (distance, vitesse…) tient-il entièrement dans l'écran rond, sans être coupé ?")
