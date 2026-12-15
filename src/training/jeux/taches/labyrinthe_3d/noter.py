import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from notejeu import DEMARRER, ev, noter_jeu  # noqa: E402

J = "const j = window.__jeu; const p = j.joueur; const T = j.taille; const G = j.grille;"
CASE = "const cs = (x, z) => G[Math.floor(z / T)] && G[Math.floor(z / T)][Math.floor(x / T)];"
TESTS = [
    ("menu puis jeu", [ev("[window.__jeu && window.__jeu.etat === 'menu', 'état initial ' + (window.__jeu && window.__jeu.etat)]")] + DEMARRER +
        [ev(J + "return [j.etat === 'jeu' && j.nbCles === 0 && !j.porteOuverte, `état ${j.etat}, clés ${j.nbCles}`]")], 1),
    ("grille conforme et atteignable", DEMARRER + [ev(J + CASE + "const H = G.length, L = G[0].length; let bord = true; "
        "for (let l = 0; l < H; l++) for (let c = 0; c < L; c++) if ((l === 0 || c === 0 || l === H - 1 || c === L - 1) && G[l][c] !== '#') bord = false; "
        "const k = (c, l) => l * L + c, vu = new Set([k(Math.floor(j.depart.x / T), Math.floor(j.depart.z / T))]), f = [...vu]; "
        "while (f.length) { const n = f.pop(), c = n % L, l = Math.floor(n / L); for (const [dc, dl] of [[1,0],[-1,0],[0,1],[0,-1]]) { const cc = c + dc, ll = l + dl; "
        "if (G[ll] && G[ll][cc] === '.' && !vu.has(k(cc, ll))) { vu.add(k(cc, ll)); f.push(k(cc, ll)); } } } "
        "const ok = [...j.cles, j.sortie].every(o => vu.has(k(Math.floor(o.x / T), Math.floor(o.z / T)))); "
        "return [H >= 11 && L >= 11 && T === 4 && bord && ok && j.cles.length === 3 && cs(j.depart.x, j.depart.z) === '.', `${L}×${H}, taille ${T}, bord ${bord}, atteignable ${ok}, ${j.cles.length} clés`]")], 3),
    ("avancer à 4 m/s", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.z, j.depart.angle); return 1"), {"t": "bas", "k": "ArrowUp"},
        ev(J + "j.avancer(15); return 1"), {"t": "haut", "k": "ArrowUp"},
        ev(J + "const d = Math.hypot(p.x - j.depart.x, p.z - j.depart.z); return [Math.abs(d - 1) < 0.08, `${d.toFixed(3)} m en 0,25 s (attendu 1)`]")], 2),
    ("pivoter à 2,5 rad/s", DEMARRER + [ev(J + "j.pause(true); j.placer(j.depart.x, j.depart.z, 0); return 1"), {"t": "bas", "k": "ArrowRight"},
        ev(J + "j.avancer(30); return 1"), {"t": "haut", "k": "ArrowRight"},
        ev(J + "const a = Math.abs(p.angle); return [Math.abs(a - 1.25) < 0.08, `${a.toFixed(3)} rad en 0,5 s (attendu 1,25)`]")], 2),
    ("les murs arrêtent le joueur", DEMARRER + [{"t": "bas", "k": "ArrowUp"},
        ev(J + CASE + "j.pause(true); let essais = 0, mauvais = 0, dmin = 99, glisse = 0; "
        "for (let l = 1; l < G.length - 1 && essais < 6; l++) for (let c = 1; c < G[0].length - 1 && essais < 6; c++) { if (G[l][c] !== '.') continue; "
        "for (const [dc, dl, ang] of [[1,0,0],[0,1,Math.PI/2],[-1,0,Math.PI],[0,-1,-Math.PI/2]]) { if (G[l + dl][c + dc] !== '#' || essais >= 6) continue; essais++; "
        "const x0 = (c + .5) * T, z0 = (l + .5) * T; j.placer(x0, z0, ang + 0.3); j.avancer(60); "
        "if (cs(p.x, p.z) !== '.') mauvais++; const bx = dc ? (c + (dc > 0 ? 1 : 0)) * T : null, bz = dl ? (l + (dl > 0 ? 1 : 0)) * T : null; "
        "const d = bx !== null ? Math.abs(p.x - bx) : Math.abs(p.z - bz); dmin = Math.min(dmin, d); } } "
        "return [essais >= 3 && mauvais === 0 && dmin >= 0.29, `${essais} murs testés, ${mauvais} traversés, distance mini au mur ${dmin.toFixed(3)} m`]")], 4),
    ("clés et porte", DEMARRER + [ev(J + "j.pause(true); const s = j.sortie; j.placer(s.x, s.z, 0); j.avancer(2); const e0 = j.etat; "
        "for (const c of j.cles) { j.placer(c.x + 0.5, c.z, 0); j.avancer(2); } const n = j.nbCles, ouv = j.porteOuverte; j.placer(s.x, s.z, 0); j.avancer(2); "
        "return [e0 === 'jeu' && n === 3 && j.cles.every(c => c.prise) && ouv && j.etat === 'gagne', `sans clé : ${e0} ; clés ${n}, porte ouverte ${ouv}, à la sortie : ${j.etat}`]")], 3),
    ("R recommence", DEMARRER + [ev(J + "j.pause(true); const c = j.cles[0]; j.placer(c.x, c.z, 0); j.avancer(2); j.pause(false); return 1"), {"t": "appui", "k": "r"}, {"t": "attendre", "ms": 200},
        ev(J + "return [j.etat === 'jeu' && j.nbCles === 0 && j.cles.every(c => !c.prise) && Math.hypot(p.x - j.depart.x, p.z - j.depart.z) < 0.01, `état ${j.etat}, clés ${j.nbCles}`]")], 1),
]


def noter(projet):
    return noter_jeu(projet, TESTS, "un labyrinthe 3D en vue subjective : murs texturés, éclairage d'ambiance, clés animées, porte de sortie, mini-carte", poids_vision=5)
