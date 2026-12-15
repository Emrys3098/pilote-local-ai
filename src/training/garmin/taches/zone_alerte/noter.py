import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[2]))
from commungarmin import noter as _noter, etats, proche

TESTS = '''import Toybox.Lang;
import Toybox.Test;
(:test) function testCacheDedans(logger as Logger) as Boolean {
    return Zone.estDedans(43.8367d, 4.3601d, 43.8367d, 4.3601d, 150.0d);
}
(:test) function testCacheDehors(logger as Logger) as Boolean {
    return !Zone.estDedans(43.8394d, 4.3601d, 43.8367d, 4.3601d, 150.0d);   // ~300 m
}
(:test) function testCacheBord(logger as Logger) as Boolean {
    return Zone.estDedans(43.8380d, 4.3601d, 43.8367d, 4.3601d, 150.0d);    // ~145 m
}
(:test) function testCacheDistance(logger as Logger) as Boolean {
    var d = Zone.distanceM(43.8367d, 4.3601d, 43.8367d, 4.3663d); logger.debug("d=" + d);
    return d > 490.0d && d < 510.0d;
}
'''

def scenario(g, console):
    rap, s = [], 0.0
    g.gps("43.8367,4.3601", 1); time.sleep(8)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"au centre : {x or 'aucune ligne ETAT'}")
    if x.get("dedans") == 1.0 and x.get("sorties") == 0.0: s += 0.15
    g.gps("43.8367,4.3601;43.8393980,4.3601", 30); time.sleep(36)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"300 m au nord : {x or '-'}")
    if x.get("dedans") == 0.0 and x.get("sorties") == 1.0: s += 0.2
    if proche(x.get("dist_centre"), 300, 20): s += 0.1
    g.gps("43.8393980,4.3601;43.8367,4.3601", 30); time.sleep(36)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"retour centre : {x or '-'}")
    if x.get("dedans") == 1.0 and x.get("sorties") == 1.0: s += 0.15
    g.gps("43.8367,4.3601;43.8367,4.364216", 25); time.sleep(31)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"330 m à l'est : {x or '-'}")
    if x.get("dedans") == 0.0 and x.get("sorties") == 2.0: s += 0.2
    g.action("bouton", "up"); time.sleep(1)
    g.gps("43.8367,4.364216", 1); time.sleep(6)
    e = etats(console()); x = e[-1] if e else {}
    rap.append(f"rayon +50 : {x or '-'}")
    if proche(x.get("rayon"), 200, 1): s += 0.2
    return s, " | ".join(map(str, rap))

APP = ["fenix847mm", "epix2pro47mm"]

def noter(projet):
    return _noter(projet, APP, TESTS, scenario,
                  question_vision="L'écran montre-t-il clairement une ALERTE « hors zone » (couleur d'alerte, texte lisible non coupé) ?")
