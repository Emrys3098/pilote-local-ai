import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from notejeu import DEMARRER, ev, noter_jeu  # noqa: E402

J = "const j = window.__jeu;"
# plateforme la plus large hors sol (le sol = la plus basse)
PF = J + "const sol = Math.max(...j.plateformes.map(p => p.y)); const pf = j.plateformes.filter(p => p.y < sol - 20).sort((a, b) => b.l - a.l)[0];"
TESTS = [
    ("menu puis jeu", [ev("[window.__jeu && window.__jeu.etat === 'menu', 'état initial ' + (window.__jeu && window.__jeu.etat)]")], 1),
    ("Entrée lance la partie", DEMARRER + [ev(J + "return [j.etat === 'jeu' && j.vies === 3 && j.score === 0, `état ${j.etat}, vies ${j.vies}, score ${j.score}`]")], 1),
    ("niveau conforme", DEMARRER + [ev(J + "const n = j.plateformes.length, p = j.pieces.length, e = j.ennemis.length; "
        "return [j.niveau.largeur >= 2400 && n >= 7 && p === 8 && e === 2 && !!j.drapeau, `largeur ${j.niveau.largeur}, ${n} plateformes, ${p} pièces, ${e} ennemis`]")], 2),
    ("marcher et s'arrêter", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.y); j.avancer(60); window.x0 = j.joueur.x; return 1"),
        {"t": "bas", "k": "ArrowRight"}, ev(J + "j.avancer(40); window.v = j.joueur.vx; window.x1 = j.joueur.x; return 1"), {"t": "haut", "k": "ArrowRight"},
        ev(J + "j.avancer(90); const d = window.x1 - window.x0; return [d > 40 && window.v >= 3 && window.v <= 6.01 && Math.abs(j.joueur.vx) < 0.05, "
           "`avancé de ${d.toFixed(1)} px, vitesse ${window.v.toFixed(2)}, puis vx ${j.joueur.vx.toFixed(2)}`]")], 2),
    ("gravité et atterrissage sur une plateforme", DEMARRER + [ev(PF + "j.pause(true); j.placer(pf.x + pf.l / 2 - j.joueur.l / 2, pf.y - 150); j.avancer(150); "
        "const pied = j.joueur.y + j.joueur.h; return [j.joueur.auSol && Math.abs(pied - pf.y) <= 2, `pieds à ${pied.toFixed(1)}, dessus plateforme ${pf.y}, auSol ${j.joueur.auSol}`]")], 2),
    ("saut depuis le sol, pas de double saut", DEMARRER + [ev(PF + "j.pause(true); j.placer(pf.x + pf.l / 2 - j.joueur.l / 2, pf.y - j.joueur.h - 1); j.avancer(30); return j.joueur.auSol"),
        {"t": "bas", "k": "Space"}, ev(J + "j.avancer(2); window.v1 = j.joueur.vy; window.y1 = j.joueur.y; return 1"), {"t": "haut", "k": "Space"},
        ev(J + "j.avancer(12); window.v2 = j.joueur.vy; return 1"), {"t": "bas", "k": "Space"}, ev(J + "j.avancer(2); window.v3 = j.joueur.vy; return 1"), {"t": "haut", "k": "Space"},
        ev(J + "j.avancer(240); return [window.v1 < -2 && window.v3 >= window.v2 && j.joueur.auSol, `vy après saut ${window.v1.toFixed(2)}, 2e appui en l'air : vy ${window.v2.toFixed(2)} → ${window.v3.toFixed(2)}, retombé ${j.joueur.auSol}`]")], 2),
    ("pièce : +10", DEMARRER + [ev(J + "j.pause(true); const p = j.pieces[0]; j.placer(p.x, p.y); j.avancer(2); return [p.prise === true && j.score === 10 || j.pieces[0].prise === true && j.score === 10, `prise ${j.pieces[0].prise}, score ${j.score}`]")], 2),
    ("ennemi de côté : −1 vie puis invincible", DEMARRER + [ev(J + "j.pause(true); const e = j.ennemis[0]; j.placer(e.x, e.y + e.h - j.joueur.h); j.avancer(2); const v1 = j.vies, i1 = j.invincible; "
        "j.placer(e.x, e.y + e.h - j.joueur.h); j.avancer(2); return [v1 === 2 && j.vies === 2 && i1 > 30, `vies ${v1} puis ${j.vies}, invincible ${i1}`]")], 2),
    ("écraser un ennemi : +50", DEMARRER + [ev(J + "j.pause(true); const e = j.ennemis[1]; let ok = false; for (let k = 0; k < 60 && !ok; k++) { if (k === 0) j.placer(e.x + e.l / 2 - j.joueur.l / 2, e.y - j.joueur.h - 40); j.avancer(1); ok = !j.ennemis[1].vivant; } "
        "return [ok && j.score === 50 && j.vies === 3, `vaincu ${!j.ennemis[1].vivant}, score ${j.score}, vies ${j.vies}`]")], 2),
    ("chute : −1 vie et retour au départ", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.niveau.hauteur + 50); j.avancer(5); "
        "return [j.vies === 2 && Math.abs(j.joueur.x - j.depart.x) < 30 && j.joueur.y < j.niveau.hauteur, `vies ${j.vies}, joueur en ${j.joueur.x.toFixed(0)},${j.joueur.y.toFixed(0)}`]")], 2),
    ("3 chutes : perdu", DEMARRER + [ev(J + "j.pause(true); for (let k = 0; k < 3; k++) { j.placer(j.depart.x, j.niveau.hauteur + 50); j.avancer(5); j.avancer(100); } "
        "return [j.etat === 'perdu' && j.vies === 0, `état ${j.etat}, vies ${j.vies}`]")], 2),
    ("drapeau inactif sans les pièces, victoire avec", DEMARRER + [ev(J + "j.pause(true); const d = j.drapeau; j.placer(d.x, d.y + d.h - j.joueur.h); j.avancer(2); const e1 = j.etat; "
        "for (const p of j.pieces) { j.placer(p.x, p.y); j.avancer(1); } j.placer(d.x, d.y + d.h - j.joueur.h); j.avancer(2); "
        "return [e1 === 'jeu' && j.score === 80 && j.etat === 'gagne', `avant : ${e1}, score ${j.score}, après : ${j.etat}`]")], 3),
    ("R recommence la partie", DEMARRER + [ev(J + "j.pause(true); const p = j.pieces[0]; j.placer(p.x, p.y); j.avancer(2); j.placer(j.depart.x, j.niveau.hauteur + 50); j.avancer(5); j.pause(false); return 1"),
        {"t": "appui", "k": "r"}, {"t": "attendre", "ms": 200}, ev(J + "return [j.etat === 'jeu' && j.vies === 3 && j.score === 0 && j.pieces.every(p => !p.prise), `état ${j.etat}, vies ${j.vies}, score ${j.score}`]")], 1),
    ("P met en pause", DEMARRER + [{"t": "appui", "k": "p"}, {"t": "attendre", "ms": 100}, ev(J + "return [j.etat === 'pause', 'état ' + j.etat]")], 1),
    ("caméra qui suit", DEMARRER + [ev(J + "j.pause(true); j.placer(j.niveau.largeur - 300, 0); j.avancer(3); return [j.camera.x > j.niveau.largeur - 1400, `caméra x=${j.camera.x}`]")], 1),
    ("patrouille des ennemis", DEMARRER + [ev(J + "j.pause(true); const px = j.ennemis.map(e => e.x), dir = j.ennemis.map(() => 0), demi = j.ennemis.map(() => 0); "
        "for (let k = 0; k < 900; k++) { j.avancer(1); j.ennemis.forEach((e, i) => { const d = Math.sign(e.x - px[i]); if (d && dir[i] && d !== dir[i]) demi[i]++; if (d) dir[i] = d; px[i] = e.x; }); } "
        "return [demi.every(n => n >= 2), `demi-tours en 900 pas : ${demi}`]")], 2),
]


def noter(projet):
    return noter_jeu(projet, TESTS, "un jeu de plateforme 2D à défilement avec pièces, ennemis, vies, score et drapeau")
