"""18/11/2026 — Pilote : PLANCHE QUADRILLÉE d'un tileset copié (leçon de la course de référence Claude : « regarder le
tileset quadrillé avant d'écrire l'autotuile » — en V11, Qwen a pris des cases vides / mal découpées).
Agrandit l'image (pixels nets), trace la grille de la taille de tuile et numérote colonnes / lignes (et l'index)."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

SORTIE = Path.home() / ".local/state/pilote/captures/planches"
PAS_TILESET = ("back", "bg", "parallax", "fond", "sky", "ciel", "mountain", "montagne", "cloud", "nuage", "player",
               "hero", "enemy", "ennemi", "fox", "renard", "anim", "idle", "run", "jump")
MOTS_TILESET = ("tile", "tuile", "terrain", "ground", "sol", "platform", "plateforme", "block", "bloc", "props", "decor")


def taille_tuile(png: Path, defaut: int = 16) -> int:
    """Taille de tuile : JSON voisin (tilewidth / frame w) sinon 16 si l'image s'y prête, sinon 8 ou 32."""
    j = png.with_suffix(".json")
    if j.is_file():
        try:
            d = json.loads(j.read_text())
            for k in ("tilewidth", "tuile", "tile_size", "taille_tuile", "frame_w", "largeur_cadre"):
                if isinstance(d.get(k), int) and d[k] > 0:
                    return d[k]
        except (ValueError, OSError):
            pass
    w, h = Image.open(png).size
    for t in (defaut, 16, 32, 8, 24):
        if w % t == 0 and h % t == 0:
            return t
    return defaut


def est_tileset(png: Path) -> bool:
    try:
        w, h = Image.open(png).size
    except OSError:
        return False
    t = taille_tuile(png)
    nom = png.stem.lower()
    if any(m in nom for m in PAS_TILESET):
        return False
    return (w // t) * (h // t) >= 6 and any(m in nom for m in MOTS_TILESET)


def planche(png: Path, nom_projet: str) -> Path | None:
    try:
        img = Image.open(png).convert("RGBA")
    except OSError:
        return None
    t = taille_tuile(png)
    cols, rangs = img.width // t, img.height // t
    if cols * rangs < 2:
        return None
    z = max(2, min(8, 1400 // max(img.width, img.height)))
    marge = 26
    fond = Image.new("RGBA", (img.width * z + marge, img.height * z + marge), (40, 40, 48, 255))
    # damier sous l'image : on voit les cases VIDES (transparentes)
    dam = Image.new("RGBA", (img.width * z, img.height * z), (90, 90, 100, 255))
    dd = ImageDraw.Draw(dam)
    c = max(4, t * z // 4)
    for y in range(0, dam.height, c):
        for x in range(0, dam.width, c):
            if (x // c + y // c) % 2:
                dd.rectangle([x, y, x + c - 1, y + c - 1], fill=(120, 120, 130, 255))
    dam.alpha_composite(img.resize((img.width * z, img.height * z), Image.NEAREST))
    fond.paste(dam, (marge, marge))
    d = ImageDraw.Draw(fond)
    for i in range(cols + 1):
        x = marge + i * t * z
        d.line([x, marge, x, fond.height], fill=(255, 60, 60, 255), width=1)
        if i < cols:
            d.text((x + 2, 4), str(i), fill=(255, 220, 120, 255))
    for j in range(rangs + 1):
        y = marge + j * t * z
        d.line([marge, y, fond.width, y], fill=(255, 60, 60, 255), width=1)
        if j < rangs:
            d.text((3, y + 2), str(j), fill=(255, 220, 120, 255))
    if t * z >= 28:   # index de la tuile (ligne × colonnes + colonne) dans chaque case
        for j in range(rangs):
            for i in range(cols):
                d.text((marge + i * t * z + 2, marge + j * t * z + 2), str(j * cols + i), fill=(255, 255, 255, 200))
    SORTIE.mkdir(parents=True, exist_ok=True)
    out = SORTIE / f"{nom_projet}-{png.stem}-grille{t}.png"
    fond.convert("RGB").save(out)
    return out


def texte(png: Path, out: Path) -> str:
    t = taille_tuile(png)
    w, h = Image.open(png).size
    return (f"🔲 Planche quadrillée de {png.name} : tuiles de {t} px, {w // t} colonnes × {h // t} lignes (index = ligne × "
            f"{w // t} + colonne ; damier = case VIDE). REGARDE-LA avant d'écrire le découpage : choisis les cases pleines "
            "(sol, bords, coins), note leurs (colonne, ligne), méfie-toi des tilesets espacés d'une case.")
