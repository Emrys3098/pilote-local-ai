import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from notejeu import DEMARRER, ev, noter_jeu  # noqa: E402

J = "const j = window.__jeu; const s = j.vaisseau;"
TESTS = [
    ("menu puis jeu", [ev("[window.__jeu && window.__jeu.etat === 'menu', 'état initial ' + (window.__jeu && window.__jeu.etat)]")] + DEMARRER +
        [ev(J + "return [j.etat === 'jeu' && j.vies === 3 && j.vague === 1, `état ${j.etat}, vies ${j.vies}, vague ${j.vague}`]")], 1),
    ("vaisseau gardé dans l'écran", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(400, 300); return 1"), {"t": "bas", "k": "ArrowLeft"}, {"t": "bas", "k": "ArrowUp"},
        ev(J + "for (let k = 0; k < 300; k++) { j.nettoyer(); j.avancer(1); } window.a = [s.x, s.y]; return 1"), {"t": "haut", "k": "ArrowLeft"}, {"t": "haut", "k": "ArrowUp"},
        {"t": "bas", "k": "ArrowRight"}, {"t": "bas", "k": "ArrowDown"}, ev(J + "for (let k = 0; k < 300; k++) { j.nettoyer(); j.avancer(1); } return 1"),
        {"t": "haut", "k": "ArrowRight"}, {"t": "haut", "k": "ArrowDown"},
        ev(J + "const [x0, y0] = window.a; return [x0 >= 0 && y0 >= 0 && x0 < 30 && s.x + s.l <= 960 && s.y + s.h <= 640 && s.x + s.l > 930, `coin haut-gauche (${x0}, ${y0}), bas-droit (${s.x + s.l}, ${s.y + s.h})`]")], 2),
    ("vitesse 4 à 7 px/pas", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(400, 300); return 1"), {"t": "bas", "k": "ArrowRight"},
        ev(J + "j.avancer(20); return 1"), {"t": "haut", "k": "ArrowRight"},
        ev(J + "const d = (s.x - 400) / 20; return [d >= 3.8 && d <= 7.2, `${d.toFixed(2)} px/pas`]")], 1),
    ("cadence de 6 tirs/s", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); window.t0 = j.tirsTires; return 1"), {"t": "bas", "k": "Space"},
        ev(J + "j.avancer(120); return 1"), {"t": "haut", "k": "Space"},
        ev(J + "const n = j.tirsTires - window.t0; return [n >= 11 && n <= 13, `${n} tirs en 2 s (attendu 12)`]")], 2),
    ("tirer détruit un ennemi : +100", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(460, 560); window.sc = j.score; j.apparaitre(s.x + s.l / 2 - 20, 200, 2); "
        "window.cible = j.ennemis[j.ennemis.length - 1]; return 1"),
        {"t": "bas", "k": "Space"}, ev(J + "j.avancer(150); return 1"), {"t": "haut", "k": "Space"},
        ev(J + "const d = j.score - window.sc, partie = !j.ennemis.includes(window.cible); return [partie && d >= 100 && d % 100 === 0, `ennemi détruit ${partie}, score +${d}`]")], 2),
    ("collision : −1 vie puis invincible", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(460, 500); j.apparaitre(s.x, s.y, 5); j.avancer(2); const v1 = j.vies, i1 = j.invincible; "
        "j.avancer(5); return [v1 === 2 && j.vies === 2 && i1 > 100, `vies ${v1} puis ${j.vies}, invincible ${i1}`]")], 2),
    ("bonus de tir double", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(460, 500); j.donnerBonus('double', s.x, s.y); j.avancer(3); window.d = j.tirDouble; window.n0 = j.tirs.length; return 1"),
        {"t": "bas", "k": "Space"}, ev(J + "j.avancer(1); return 1"), {"t": "haut", "k": "Space"},
        ev(J + "return [window.d === true && j.tirs.length - window.n0 === 2, `tirDouble ${window.d}, projectiles ajoutés ${j.tirs.length - window.n0}`]")], 2),
    ("3 vies perdues : perdu", DEMARRER + [ev(J + "j.pause(true); for (let k = 0; k < 3; k++) { j.nettoyer(); j.placer(460, 500); j.apparaitre(s.x, s.y, 5); j.avancer(2); j.nettoyer(); j.avancer(130); } "
        "return [j.etat === 'perdu' && j.vies === 0, `état ${j.etat}, vies ${j.vies}`]")], 2),
    ("vagues jusqu'au boss puis victoire", DEMARRER + [ev(J + "j.pause(true); const vues = [j.vague]; for (let k = 0; k < 6000 && j.vague < 5; k++) { j.nettoyer(); j.avancer(1); if (vues[vues.length - 1] !== j.vague) vues.push(j.vague); } "
        "for (let k = 0; k < 600 && !j.boss; k++) j.avancer(1); const b = j.boss; if (!b) return [false, `vagues ${vues}, pas de boss`]; const pv0 = b.pv; "
        "j.placer(Math.max(0, Math.min(960 - s.l, b.x + b.l / 2 - s.l / 2)), 560); window.pv0 = pv0; window.vues = vues; j.invincible = 99999; return 1"),
        {"t": "bas", "k": "Space"}, ev(J + "for (let k = 0; k < 6000 && j.etat === 'jeu'; k++) { j.invincible = 99999; if (j.boss) j.placer(Math.max(0, Math.min(960 - s.l, j.boss.x + j.boss.l / 2 - s.l / 2)), 560); j.avancer(1); } return 1"),
        {"t": "haut", "k": "Space"},
        ev(J + "return [window.vues.join() === '1,2,3,4,5' && window.pv0 === 40 && j.etat === 'gagne', `vagues ${window.vues}, PV du boss ${window.pv0}, état final ${j.etat}`]")], 4),
    ("R recommence", DEMARRER + [ev(J + "j.pause(true); j.nettoyer(); j.placer(460, 500); j.apparaitre(s.x, s.y, 5); j.avancer(2); j.pause(false); return 1"),
        {"t": "appui", "k": "r"}, {"t": "attendre", "ms": 200}, ev(J + "return [j.etat === 'jeu' && j.vies === 3 && j.score === 0 && j.vague === 1, `état ${j.etat}, vies ${j.vies}, vague ${j.vague}`]")], 1),
]


def noter(projet):
    return noter_jeu(projet, TESTS, "un shoot'em up vertical 2D : vaisseau, ennemis variés, explosions, fond qui défile, interface")
