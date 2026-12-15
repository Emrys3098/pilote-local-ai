#!/usr/bin/env python3
"""Redresse une photo de référence en PLAN de face à l'échelle réelle (pour l'importer dans Blender comme plan image).

Deux usages :
  1) GRILLE : redresser_photo.py grille <photo> <sortie.png>
     → copie de la photo avec une grille numérotée tous les 50 px (coordonnées en pixels de l'image ORIGINALE),
       pour lire les coins d'une face avec anim_regarder.
  2) REDRESSER : redresser_photo.py redresser <photo> <sortie.png> <largeur_mm> <hauteur_mm> x1,y1 x2,y2 x3,y3 x4,y4
     → les 4 coins de la face dans la photo, dans l'ordre HAUT-GAUCHE, HAUT-DROITE, BAS-DROITE, BAS-GAUCHE (tels qu'on
       veut les voir sur le plan : tourner la machine couchée = choisir l'ordre des coins). Sortie : image de face, sans
       perspective, à 10 px par mm (largeur_mm × hauteur_mm), prête à poser sur un plan Blender de la même taille.
"""
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

PX_PAR_MM = 10


def grille(src, dst):
    im = Image.open(src).convert("RGB")
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("DejaVuSans.ttf", 14)
    except OSError:
        f = ImageFont.load_default()
    w, h = im.size
    for x in range(0, w, 50):
        d.line([(x, 0), (x, h)], fill=(255, 0, 255) if x % 250 == 0 else (255, 160, 255), width=1)
        if x % 100 == 0:
            d.text((x + 2, 2), str(x), fill=(255, 0, 255), font=f)
    for y in range(0, h, 50):
        d.line([(0, y), (w, y)], fill=(0, 200, 255) if y % 250 == 0 else (150, 220, 255), width=1)
        if y % 100 == 0:
            d.text((2, y + 2), str(y), fill=(0, 150, 255), font=f)
    im.save(dst)
    print(f"grille écrite : {dst} ({w}×{h} px)")


def _coeffs(dst_pts, src_pts):
    """Coefficients PIL (transformation de la sortie vers la source)."""
    a = []
    for (x, y), (u, v) in zip(dst_pts, src_pts):
        a.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        a.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    b = np.array(src_pts).reshape(8)
    return np.linalg.solve(np.array(a, dtype=float), b).tolist()


def redresser(src, dst, l_mm, h_mm, coins):
    im = Image.open(src).convert("RGB")
    W, H = round(float(l_mm) * PX_PAR_MM), round(float(h_mm) * PX_PAR_MM)
    pts = [tuple(float(v) for v in c.split(",")) for c in coins]
    out = im.transform((W, H), Image.PERSPECTIVE, _coeffs([(0, 0), (W, 0), (W, H), (0, H)], pts), Image.BICUBIC)
    out.save(dst)
    print(f"plan écrit : {dst} ({W}×{H} px = {l_mm} × {h_mm} mm, {PX_PAR_MM} px/mm)")


def schema(src, dst, zone=None):
    im = Image.open(src).convert("L")
    if zone:
        x, y, l, h = (int(float(v)) for v in zone.split(","))
        im = im.crop((x, y, x + l, y + h))
    im = im.resize((im.width * 3, im.height * 3), Image.LANCZOS)
    a = np.asarray(im, dtype=float)
    k = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]], dtype=float) / 16          # léger flou (bruit JPEG)
    p = np.pad(a, 1, mode="edge")
    a = sum(k[i, j] * p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3))
    p = np.pad(a, 1, mode="edge")
    gx = (p[1:-1, 2:] - p[1:-1, :-2])
    gy = (p[2:, 1:-1] - p[:-2, 1:-1])
    g = np.hypot(gx, gy)
    seuil = np.percentile(g, 88)
    trait = g > max(seuil, 6.0)
    out = np.where(trait, 0, 255).astype(np.uint8)
    Image.fromarray(out).save(dst)
    print(f"schéma écrit : {dst} ({out.shape[1]}×{out.shape[0]} px)")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "grille":
        grille(a[1], a[2])
    elif a and a[0] == "schema" and len(a) in (3, 4):
        schema(a[1], a[2], a[3] if len(a) == 4 else None)
    elif len(a) == 9 and a[0] == "redresser":
        redresser(a[1], a[2], a[3], a[4], a[5:9])
    else:
        print(__doc__)
        sys.exit(1)
