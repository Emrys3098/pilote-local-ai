"""Rendu léger (numpy, tampon de profondeur) d'un maillage en 4 vues orthographiques — 05/12/2026.
Pas de Blender (jamais à côté de Qwen) ni de GPU. Ombrage selon la normale + contours de silhouette/arêtes vives."""
import numpy as np
from PIL import Image, ImageDraw, ImageFont

VUES = [  # (titre, direction de regard vers l'objet, vecteur haut)
    ("Perspective iso", np.array([-1.0, 1.0, -0.8]), np.array([0, 0, 1.0])),
    ("Face (vue depuis -Y)", np.array([0, 1.0, 0]), np.array([0, 0, 1.0])),
    ("Côté (vue depuis +X)", np.array([-1.0, 0, 0]), np.array([0, 0, 1.0])),
    ("Dessus (vue depuis +Z)", np.array([0, 0, -1.0]), np.array([0, 1.0, 0])),
]


def _repere(regard, haut):
    w = regard / np.linalg.norm(regard)
    u = np.cross(w, haut); u /= np.linalg.norm(u)
    v = np.cross(u, w)
    return u, v, w


def vue(m, regard, haut, taille=520, aretes=True):
    u, v, w = _repere(regard, haut)
    P = m.vertices - m.bounds.mean(axis=0)
    xy = np.c_[P @ u, P @ v]
    z = P @ w                                  # profondeur (plus petit = plus proche)
    demi = np.abs(xy).max() * 1.08 or 1.0
    px = (xy[:, 0] / demi * 0.5 + 0.5) * (taille - 1)
    py = (0.5 - xy[:, 1] / demi * 0.5) * (taille - 1)
    zbuf = np.full((taille, taille), np.inf)
    idbuf = np.full((taille, taille), -1, dtype=np.int64)
    F = m.faces
    n = m.face_normals
    visibles = np.where(n @ w < 1e-6)[0]       # faces tournées vers la caméra
    for f in visibles:
        a, b, c = F[f]
        x0, x1 = int(max(0, np.floor(min(px[a], px[b], px[c])))), int(min(taille - 1, np.ceil(max(px[a], px[b], px[c]))))
        y0, y1 = int(max(0, np.floor(min(py[a], py[b], py[c])))), int(min(taille - 1, np.ceil(max(py[a], py[b], py[c]))))
        if x1 < x0 or y1 < y0:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.0, np.arange(y0, y1 + 1) + 0.0)
        d = (py[b] - py[c]) * (px[a] - px[c]) + (px[c] - px[b]) * (py[a] - py[c])
        if abs(d) < 1e-12:
            continue
        l1 = ((py[b] - py[c]) * (gx - px[c]) + (px[c] - px[b]) * (gy - py[c])) / d
        l2 = ((py[c] - py[a]) * (gx - px[c]) + (px[a] - px[c]) * (gy - py[c])) / d
        l3 = 1 - l1 - l2
        dedans = (l1 >= -1e-6) & (l2 >= -1e-6) & (l3 >= -1e-6)
        if not dedans.any():
            continue
        zz = l1 * z[a] + l2 * z[b] + l3 * z[c]
        sub_z = zbuf[y0:y1 + 1, x0:x1 + 1]
        mieux = dedans & (zz < sub_z)
        sub_z[mieux] = zz[mieux]
        idbuf[y0:y1 + 1, x0:x1 + 1][mieux] = f
    lum = -w + np.cross(w, u) * 0.0 + u * 0.35 + v * 0.5
    lum /= np.linalg.norm(lum)
    ombre = 0.30 + 0.70 * np.clip(n @ lum, 0, 1)
    img = np.full((taille, taille, 3), 255, dtype=np.float64)
    ok = idbuf >= 0
    s = ombre[idbuf[ok]]
    img[ok] = np.c_[70 + 150 * s, 110 + 130 * s, 160 + 90 * s]
    # contours : changement de face non coplanaire ou de fond
    nb = np.where(ok[..., None], n[np.clip(idbuf, 0, None)], 0)
    bord = np.zeros_like(ok)
    for dy, dx in ((0, 1), (1, 0)):
        a_ok, b_ok = ok[:taille - dy, :taille - dx], ok[dy:, dx:]
        na, nbb = nb[:taille - dy, :taille - dx], nb[dy:, dx:]
        diff = (a_ok != b_ok) | (aretes & a_ok & b_ok & ((na * nbb).sum(-1) < 0.9))
        bord[:taille - dy, :taille - dx] |= diff
    img[bord] = (25, 30, 40)
    return Image.fromarray(img.astype(np.uint8)), demi


def planche(m, titre, chemin):
    aretes = len(m.faces) < 30000          # pièce mécanique : arêtes vives ; maillage organique : silhouette seule
    if len(m.faces) > 40000:
        m = m.simplify_quadric_decimation(face_count=40000)
    T = 520
    feuille = Image.new("RGB", (2 * T + 30, 2 * T + 110), "white")
    dr = ImageDraw.Draw(feuille)
    try:
        police = ImageFont.truetype("DejaVuSans.ttf", 22)
        petite = ImageFont.truetype("DejaVuSans.ttf", 16)
    except OSError:
        police = petite = ImageFont.load_default()
    dr.text((15, 12), titre, fill="black", font=police)
    for i, (nom, regard, haut) in enumerate(VUES):
        im, demi = vue(m, regard, haut, T, aretes)
        x, y = 10 + (i % 2) * (T + 10), 60 + (i // 2) * (T + 25)
        feuille.paste(im, (x, y))
        dr.rectangle([x, y, x + T - 1, y + T - 1], outline=(190, 190, 190))
        dr.text((x + 8, y + 6), nom, fill=(40, 40, 40), font=petite)
        if i:   # échelle (orthographique)
            mm = 10 ** np.floor(np.log10(demi))
            lpx = mm / (2 * demi) * (T - 1)
            dr.line([x + 12, y + T - 18, x + 12 + lpx, y + T - 18], fill="black", width=3)
            dr.text((x + 18 + lpx, y + T - 28), f"{mm:g} mm", fill="black", font=petite)
    feuille.save(chemin)
