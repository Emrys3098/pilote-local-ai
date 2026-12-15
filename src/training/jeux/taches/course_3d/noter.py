import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from notejeu import DEMARRER, ev, noter_jeu  # noqa: E402

J = "const j = window.__jeu; const v = j.voiture;"
TESTS = [
    ("menu puis jeu", [ev("[window.__jeu && window.__jeu.etat === 'menu', 'état initial ' + (window.__jeu && window.__jeu.etat)]")] + DEMARRER +
        [ev(J + "return [j.etat === 'jeu' && j.tours === 0 && j.toursTotal === 3, `état ${j.etat}, tours ${j.tours}/${j.toursTotal}`]")], 1),
    ("circuit conforme", DEMARRER + [ev(J + "const c = j.piste.centre, w = j.piste.largeur, p = j.portes; "
        "return [c.length >= 16 && w >= 10 && w <= 16 && p.length >= 4, `${c.length} points, largeur ${w}, ${p.length} portes`]")], 1),
    ("départ sur la piste, accélération ≥ 5 m/s²", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.z, j.depart.angle); j.avancer(2); window.s = v.surPiste; window.p0 = [v.x, v.z]; return 1"),
        {"t": "bas", "k": "ArrowUp"}, ev(J + "j.avancer(60); return 1"), {"t": "haut", "k": "ArrowUp"},
        ev(J + "const dx = v.x - window.p0[0], dz = v.z - window.p0[1]; const proj = dx * Math.cos(j.depart.angle) + dz * Math.sin(j.depart.angle); "
           "return [window.s && v.vitesse >= 5 && proj > 2, `sur piste ${window.s}, vitesse ${v.vitesse.toFixed(1)} m/s après 1 s, avancé de ${proj.toFixed(1)} m`]")], 3),
    ("hors piste : 8 m/s max", DEMARRER + [ev(J + "j.pause(true); const xs = j.piste.centre.map(p => p[0]), zs = j.piste.centre.map(p => p[1]); "
        "j.placer(Math.max(...xs) + 300, Math.max(...zs) + 300, 0); return 1"), {"t": "bas", "k": "ArrowUp"},
        ev(J + "let m = 0; for (let k = 0; k < 400; k++) { j.avancer(1); m = Math.max(m, v.vitesse); } return [!v.surPiste && m <= 8.05 && m > 3, `surPiste ${v.surPiste}, vitesse max ${m.toFixed(2)}`]")], 2),
    ("freiner", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.z, j.depart.angle); return 1"), {"t": "bas", "k": "ArrowUp"},
        ev(J + "j.avancer(90); window.v0 = v.vitesse; return 1"), {"t": "haut", "k": "ArrowUp"}, {"t": "bas", "k": "ArrowDown"},
        ev(J + "j.avancer(30); return [v.vitesse < window.v0 - 3, `vitesse ${window.v0.toFixed(1)} → ${v.vitesse.toFixed(1)}`]")], 1),
    ("tourner, pas à l'arrêt", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.z, j.depart.angle); return 1"), {"t": "bas", "k": "ArrowLeft"},
        ev(J + "j.avancer(30); window.a0 = v.angle; return 1"), {"t": "bas", "k": "ArrowUp"}, ev(J + "j.avancer(60); return 1"), {"t": "haut", "k": "ArrowUp"}, {"t": "haut", "k": "ArrowLeft"},
        ev(J + "const fixe = Math.abs(window.a0 - j.depart.angle) < 0.01, tourne = Math.abs(v.angle - j.depart.angle) > 0.2; return [fixe && tourne, `à l'arrêt Δ=${(window.a0 - j.depart.angle).toFixed(3)}, en roulant Δ=${(v.angle - j.depart.angle).toFixed(2)}`]")], 2),
    ("un tour = portes dans l'ordre", DEMARRER + [ev(J + "j.pause(true); const P = j.portes; const passe = (i) => { j.placer(P[i].x, P[i].z, 0); j.avancer(1); }; "
        "passe(0); const t0 = j.tours; for (let i = 2; i < P.length; i++) passe(i); passe(0); const t1 = j.tours; "
        "for (let i = 1; i < P.length; i++) passe(i); passe(0); "
        "return [t0 === 0 && t1 === 0 && j.tours === 1 && j.meilleurTour !== null, `départ ${t0}, sans la porte 1 : ${t1}, dans l'ordre : ${j.tours}, meilleur ${j.meilleurTour}`]")], 3),
    ("3 tours : gagné", DEMARRER + [ev(J + "j.pause(true); const P = j.portes; for (let t = 0; t < 3; t++) { for (let i = 1; i < P.length; i++) { j.placer(P[i].x, P[i].z, 0); j.avancer(30); } j.placer(P[0].x, P[0].z, 0); j.avancer(30); } "
        "return [j.etat === 'gagne' && j.tours === 3, `état ${j.etat}, tours ${j.tours}`]")], 2),
    ("chrono", DEMARRER + [ev(J + "j.pause(true); const c0 = j.chrono; j.avancer(120); return [Math.abs(j.chrono - c0 - 2) < 0.05, `+${(j.chrono - c0).toFixed(3)} s pour 120 pas`]")], 1),
    ("caméra poursuite", DEMARRER + [ev(J + "j.pause(true); const P = j.portes; j.placer(P[2].x, P[2].z, 1); j.pause(false); return 1"), {"t": "attendre", "ms": 1500},
        ev(J + "const c = j.camera, d = Math.hypot(c.x - v.x, c.z - v.z); return [d < 40 && c.y > 1, `caméra à ${d.toFixed(1)} m de la voiture, hauteur ${c.y.toFixed(1)}`]")], 2),
    ("R recommence", DEMARRER + [ev(J + "j.pause(true); const P = j.portes; for (let i = 1; i < P.length; i++) { j.placer(P[i].x, P[i].z, 0); j.avancer(1); } j.placer(P[0].x, P[0].z, 0); j.avancer(1); j.pause(false); return 1"),
        {"t": "appui", "k": "r"}, {"t": "attendre", "ms": 200}, ev(J + "return [j.etat === 'jeu' && j.tours === 0 && j.chrono < 1, `état ${j.etat}, tours ${j.tours}, chrono ${j.chrono}`]")], 1),
]


def noter(projet):
    return noter_jeu(projet, TESTS, "un jeu de course de voiture 3D avec circuit, décor, caméra poursuite et interface tours/chrono", poids_vision=5)
