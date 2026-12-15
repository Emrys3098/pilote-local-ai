"""Pipette : relève sur la CAPTURE d'écran (pixels seulement, comme un humain avec une pipette) les couleurs
exactes d'un élément — fond, texte, bordure — et identifie sa police en rendant des candidats et en comparant
les pixels. Rien n'est lu dans le code ni dans les styles de la page : utilisable sur une appli fermée."""
from collections import Counter
from pathlib import Path

from PIL import Image


def _rgb(c):
    return f"rgb({c[0]}, {c[1]}, {c[2]})"


def _dist(a, b):
    return sum(abs(x - y) for x, y in zip(a[:3], b[:3]))


def _analyse(img, box):
    """Fond, bordure (couleur, épaisseur), rayon des coins et pixels intérieurs (hors bordure et hors coins)."""
    x, y, l, h = box
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(img.width, x + l), min(img.height, y + h)
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    px = img.load()
    fond = Counter(px[i, j][:3] for j in range(y0, y1) for i in range(x0, x1)).most_common(1)[0][0]
    bordure, bw = None, 0
    if x1 - x0 > 4 and y1 - y0 > 4:
        anneau = [px[i, y0][:3] for i in range(x0 + 2, x1 - 2)] + [px[i, y1 - 1][:3] for i in range(x0 + 2, x1 - 2)] + \
                 [px[x0, j][:3] for j in range(y0 + 2, y1 - 2)] + [px[x1 - 1, j][:3] for j in range(y0 + 2, y1 - 2)]
        c, n = Counter(anneau).most_common(1)[0]
        jm, im = (y0 + y1) // 2, (x0 + x1) // 2
        # une vraie bordure passe aussi au milieu des 4 côtés (sinon c'est le parent vu par des coins arrondis)
        milieux = (px[x0, jm][:3], px[x1 - 1, jm][:3], px[im, y0][:3], px[im, y1 - 1][:3])
        if n > 0.5 * len(anneau) and _dist(c, fond) > 6 and all(_dist(m, c) <= 6 for m in milieux):
            bordure = c
            while bw < 8 and x0 + bw < x1 and _dist(px[x0 + bw, jm][:3], c) <= 6:
                bw += 1
    dehors = set()
    coin = px[x0, y0][:3]
    if _dist(coin, fond) > 10:
        # le parent se voit dans les coins arrondis (cercle, ellipse, pilule) : on l'enlève par remplissage
        pile = [(x0, y0), (x1 - 1, y0), (x0, y1 - 1), (x1 - 1, y1 - 1)]
        while pile:
            i, j = pile.pop()
            if (i, j) in dehors or not (x0 <= i < x1 and y0 <= j < y1):
                continue
            if _dist(px[i, j][:3], coin) >= _dist(px[i, j][:3], fond):   # plus proche du fond de l'élément : dedans
                continue
            dehors.add((i, j))
            pile += [(i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)]
        for _ in range(2):   # + la frange anticrénelée de l'arrondi (et l'anneau de 2 px où l'arc touche le bord)
            dehors |= {(i + di, j + dj) for i, j in dehors for di in (-1, 0, 1) for dj in (-1, 0, 1)}
        dehors |= {(i, j) for j in range(y0, y1) for i in range(x0, x1) if min(i - x0, x1 - 1 - i, j - y0, y1 - 1 - j) < 2}
        rayon = 1 if dehors else 0
    else:
        k = 0
        if bordure:   # le trait de bordure croise la diagonale à 0,293·R
            while k < min(x1 - x0, y1 - y0) // 2 and _dist(px[x0 + k, y0 + k][:3], bordure) > 12:
                k += 1
        rayon = min((x1 - x0) / 2, (y1 - y0) / 2, k / 0.293) if k else 0
    interieur = []
    for j in range(y0 + bw, y1 - bw):
        for i in range(x0 + bw, x1 - bw):
            if (i, j) in dehors:
                continue
            if rayon and not dehors:
                cx = x0 + rayon if i < x0 + rayon else (x1 - rayon if i >= x1 - rayon else None)
                cy = y0 + rayon if j < y0 + rayon else (y1 - rayon if j >= y1 - rayon else None)
                if cx is not None and cy is not None and (i + 0.5 - cx) ** 2 + (j + 0.5 - cy) ** 2 > (rayon - bw - 1.5) ** 2:
                    continue
            interieur.append((i, j))
    return {"fond": fond, "bordure": bordure, "bw": bw, "rayon": round(rayon), "interieur": interieur, "px": px}


def couleurs(img, box):
    """box = [x, y, l, h] dans la capture. Rend fond, texte (estimation), bordure (ou rien)."""
    a = _analyse(img, box)
    if not a:
        return {}
    res = {"fond": _rgb(a["fond"])}
    if a["bordure"]:
        res["bordure"] = f"{a['bw']}px {_rgb(a['bordure'])}"
    if a["rayon"] >= 2:
        res["arrondi"] = f"≈{a['rayon']}px"
    if not a["bordure"]:   # bordure d'un seul côté (séparateur de lignes, soulignement d'onglet…)
        px_ = a["px"]
        x, y, l, h = box
        x0, y0, x1, y1 = max(0, x), max(0, y), min(img.width, x + l), min(img.height, y + h)
        cotes = {"haut": lambda k: [px_[i, y0 + k][:3] for i in range(x0 + 2, x1 - 2)],
                 "bas": lambda k: [px_[i, y1 - 1 - k][:3] for i in range(x0 + 2, x1 - 2)],
                 "gauche": lambda k: [px_[x0 + k, j][:3] for j in range(y0 + 2, y1 - 2)],
                 "droite": lambda k: [px_[x1 - 1 - k, j][:3] for j in range(y0 + 2, y1 - 2)]}
        for nom, ligne in cotes.items():
            if min(x1 - x0, y1 - y0) < 8:
                break
            c0, ep = None, 0
            while ep < 6:
                v = ligne(ep)
                if not v:
                    break
                c, n = Counter(v).most_common(1)[0]
                if n < 0.85 * len(v) or _dist(c, a["fond"]) <= 6 or (c0 and _dist(c, c0) > 6):
                    break
                c0, ep = c, ep + 1
            if ep:
                res[f"bordure {nom}"] = f"{ep}px {_rgb(c0)}"
    px, fond = a["px"], a["fond"]
    loin = [(px[i, j][:3], _dist(px[i, j], fond)) for i, j in a["interieur"]]
    dmax = max((d for _, d in loin), default=0)
    if dmax > 30:
        res["texte"] = _rgb(Counter(p for p, d in loin if d >= 0.8 * dmax).most_common(1)[0][0])
    return res


def capture(png):
    return Image.open(png).convert("RGB")


# ─── police : rendre des candidats et comparer les pixels ─────────────────────────────────────────────────

FAMILLES = ["sans-serif", "serif", "monospace", "system-ui", "Courier New", "DejaVu Sans", "Noto Sans", "Inter", "Cantarell",
            "Adwaita Sans", "Comfortaa", "Hack", "Carlito", "Caladea", "Noto Serif", "DejaVu Serif"]
GRAISSES = ["400", "700", "500", "600"]   # 400/700 d'abord : sans demi-gras, 600 se rend comme 700
ESPACEMENTS = [0, 0.5, 1, 1.5, 2, 3]
TAILLES = [x for x in range(8, 49)] + [13.3333, 52, 56, 60, 64, 72, 80, 96]


def _parse(c):
    return tuple(int(v) for v in c[c.index("(") + 1:-1].split(",")[:3])


def _encre(img, zone, fond, pixels=None):
    """Carte d'encre (distance au fond) de la zone (ou des pixels donnés), recadrée sur l'encre."""
    x0, y0, x1, y1 = zone
    px = img.load()
    pixels = pixels or [(i, j) for j in range(max(0, y0), min(img.height, y1)) for i in range(max(0, x0), min(img.width, x1))]
    d = {(i, j): _dist(px[i, j], fond) for i, j in pixels}
    dmax = max(d.values(), default=0)
    if dmax < 30:
        return None
    pts = {k for k, v in d.items() if v > 0.15 * dmax}
    # traits droits au bord (soulignement, séparateur, pointillés) : ce n'est pas du texte
    for _ in range(4):
        if not pts:
            return None
        ys = sorted({j for _, j in pts}); xs = sorted({i for i, _ in pts})
        larg, haut = xs[-1] - xs[0] + 1, ys[-1] - ys[0] + 1
        retire = False
        lignes = {j for _, j in pts}; cols = {i for i, _ in pts}
        # bande (≤ 4 px) collée au bord et séparée du reste par une ligne vide : un trait, pas du texte
        for bord, pas in ((ys[0], 1), (ys[-1], -1)):
            bande = [bord + pas * k for k in range(4) if bord + pas * k in lignes]
            bande = [b for n, b in enumerate(bande) if b == bord + pas * n]
            apres = bord + pas * len(bande)
            if bande and apres not in lignes and len(lignes) > len(bande) and \
                    all(sum(1 for _, jj in pts if jj == b) > 0.3 * larg for b in bande):
                pts = {q for q in pts if q[1] not in bande}; retire = True
        for i, voisin in ((xs[0], xs[0] + 1), (xs[-1], xs[-1] - 1)):
            if voisin not in cols and sum(1 for ii, _ in pts if ii == i) > 0.6 * haut:
                pts = {q for q in pts if q[0] != i}; retire = True
        if not retire:
            break
    if not pts:
        return None
    ix0, iy0 = min(i for i, _ in pts), min(j for _, j in pts)
    ix1, iy1 = max(i for i, _ in pts) + 1, max(j for _, j in pts) + 1
    return {"l": ix1 - ix0, "h": iy1 - iy0, "carte": [[d.get((i, j), 0) for i in range(ix0, ix1)] for j in range(iy0, iy1)]}


def _flou(c):
    """Flou horizontal [1 2 1] : rend la comparaison insensible au placement sous-pixel du texte."""
    k = [[(r[max(0, i - 1)] + 2 * v + r[min(len(r) - 1, i + 1)]) / 4 for i, v in enumerate(r)] for r in c["carte"]]
    return {**c, "carte": k}


def _ecart(a, b, flou=False):
    """Écart moyen entre deux cartes d'encre de même taille (±1 px toléré, on prend le meilleur calage)."""
    if abs(a["l"] - b["l"]) > 1 or abs(a["h"] - b["h"]) > 1:
        return None
    if flou:
        a, b = _flou(a), _flou(b)
    meilleur = None
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            s = n = 0
            for j in range(a["h"]):
                for i in range(a["l"]):
                    jj, ii = j + dy, i + dx
                    v = b["carte"][jj][ii] if 0 <= jj < b["h"] and 0 <= ii < b["l"] else 0
                    s += abs(a["carte"][j][i] - v)
                    n += 1
            e = s / max(1, n)
            meilleur = e if meilleur is None or e < meilleur else meilleur
    return meilleur


def _somme(c):
    return sum(map(sum, c["carte"]))


def _page_candidats(texte, fond, couleur, cible, candidats=None, italique=False, barre=False):
    """Page HTML : filtre en canevas les candidats dont l'encre a la taille de la cible, puis les affiche."""
    import json as J
    cands = candidats or [[f, g, t, v, e] for e in (ESPACEMENTS if len(texte.strip()) > 1 else [0]) for v in _variantes(texte) for f in FAMILLES for g in GRAISSES for t in TAILLES]
    return f"""<!doctype html><meta charset=utf-8><body style="margin:0;background:{fond}">
<script>
const C = {J.dumps(cands)}, L = {cible['l']}, Hh = {cible['h']}, filtrer = {str(candidats is None).lower()};
const ctx = document.createElement('canvas').getContext('2d');
const vus = new Set(), garde = []; let x = 0, y = 0, lig = 0;
C.forEach(([f, g, t, T, ls, dx = 0, dy = 0], n) => {{
  ctx.letterSpacing = ls + 'px';
  const fam = /^(sans-serif|serif|monospace)$/.test(f) ? f : '"' + f + '"';
  ctx.font = `{'italic ' if italique else ''}${{g}} ${{t}}px ${{fam}}`;
  const m = ctx.measureText(T);
  const l = m.actualBoundingBoxLeft + m.actualBoundingBoxRight, h = m.actualBoundingBoxAscent + m.actualBoundingBoxDescent;
  if (filtrer && (Math.abs(l - L) > 3 || Math.abs(h - Hh) > 3)) return;
  const cle = T + '|' + (+g >= 600 ? 'gras' : 'normal') + '|' + m.width.toFixed(3) + '|' + h.toFixed(2) + '|' + l.toFixed(2);   // même rendu = doublon (famille absente, 600≡700 ; une chasse fixe a les mêmes mesures en gras)
  if (filtrer && vus.has(cle)) return; vus.add(cle);
  garde.push([Math.abs(l - L) + Math.abs(h - Hh), n, f, g, t, T, ls, fam, m, dx, dy]);
}});
garde.sort((a, b) => a[0] - b[0]);
garde.slice(0, 700).forEach(([_, n, f, g, t, T, ls, fam, m, dx, dy]) => {{
  const w = Math.ceil(m.width) + 40, hh = Math.ceil(t * 2) + 20;
  if (x + w > 1270) {{ x = 0; y += lig; lig = 0; }}
  if (y + hh > 14000) return;   // une capture plus haute échoue : les mieux classés sont déjà placés
  const s = document.createElement('span');
  s.id = 'c' + n; s.textContent = T;
  s.style.cssText = `position:absolute;left:${{x + 20 + dx}}px;top:${{y + 10 + dy}}px;white-space:pre;color:{couleur};font:{'italic ' if italique else ''}${{g}} ${{t}}px ${{fam}};letter-spacing:${{ls}}px{';text-decoration:line-through' if barre else ''}`;
  document.body.appendChild(s); x += w; lig = Math.max(lig, hh);
}});
document.body.style.height = (y + lig + 20) + 'px';
</script>"""


def identifier(img, box, texte, fond, couleur, Navigateur, servir, dossier, italique=None, barre=False):
    """Police (graisse taille famille) et couleur exacte du texte d'un élément, par rendu et comparaison.
    Droit d'abord ; si ce n'est pas sûr, on essaie aussi l'italique et on garde le meilleur."""
    if italique is None:
        droit = identifier(img, box, texte, fond, couleur, Navigateur, servir, dossier, False)
        if droit and droit["ecart"] <= 6:
            return droit
        meilleur = droit
        for ital, bar, nom in ((True, False, "italique"), (False, True, "barré"), (True, True, "italique barré")):
            v = identifier(img, box, texte, fond, couleur, Navigateur, servir, dossier, ital, bar)
            if v and (not meilleur or v["ecart"] < meilleur["ecart"] - 1):
                v["style"] = nom
                meilleur = v
            if meilleur and meilleur["ecart"] <= 6:
                break
        return meilleur
    import os
    fond_t = _parse(fond)
    x, y, l, h = box
    a = _analyse(img, box)
    px_ = img.load()
    autour = [px_[i, j][:3] for i, j in ((x - 2, y + h // 2), (x + l + 1, y + h // 2), (x + l // 2, y - 2), (x + l // 2, y + h + 1))
              if 0 <= i < img.width and 0 <= j < img.height]
    sans_fond = bool(autour) and all(_dist(c, fond_t) <= 6 for c in autour)
    # sans cadre NI fond propre : le texte peut déborder de la boîte (un bouton à fond plein, lui, ne déborde pas)
    if a and not a["bordure"] and a["rayon"] == 0 and sans_fond:
        a["interieur"] = [(i, j) for j in range(max(0, y - 4), min(img.height, y + h + 4)) for i in range(max(0, x - 8), min(img.width, x + l + 8))]
    cible = a and _encre(img, (x, y, x + l, y + h), fond_t, a["interieur"])
    if not cible or not texte.strip() or "\n" in texte:
        return None

    def rendre(coul, candidats=None):
        n = len(os.listdir(dossier))
        f = Path(dossier) / f"cands-{n}.html"
        f.write_text(_page_candidats(texte, fond, coul, cible, candidats, italique, barre))
        png = str(Path(dossier) / f"cands-{n}.png")
        with Navigateur() as nav:
            rel = nav.jouer(servir(dossier) + f.name, png=png, page_entiere=True)
        if not Path(png).is_file():
            return []
        im = Image.open(png).convert("RGB")
        res = []
        for e in rel.get("elements", []):
            if e["sel"].startswith("#c"):
                bx = e["box"]
                c = _encre(im, (bx[0] - 6, bx[1] - 4, bx[0] + bx[2] + 6, bx[1] + bx[3] + 4), fond_t)
                if c:
                    res.append((int(e["sel"][2:]), c))
        return res

    cands = [[f, g, t, v, e] for e in (ESPACEMENTS if len(texte.strip()) > 1 else [0]) for v in _variantes(texte) for f in FAMILLES for g in GRAISSES for t in TAILLES]
    notes = sorted((e, n) for n, c in rendre(couleur) if (e := _ecart(cible, c, flou=True)) is not None)
    if not notes:
        return None
    # 2e tour : le texte est placé au 1/4 de pixel près — on rejoue les meilleurs avec 8 décalages
    # (et verticalement : un texte centré dans un bouton tombe aussi entre deux pixels)
    fins = [cands[n] + [dx / 8, 0] for _, n in notes[:30] for dx in range(8)] + \
           [cands[n] + [dx / 4, dy / 4] for _, n in notes[:12] for dx in range(4) for dy in range(1, 4)]
    notes2 = sorted((e, m, c) for m, c in rendre(couleur, fins) if (e := _ecart(cible, c)) is not None)
    if not notes2:
        return None
    _, m, c = notes2[0]
    fam, g, t, v, ls, dx, dy = fins[m]
    # couleur : l'encre est proportionnelle à l'écart texte-fond → on corrige l'estimation, deux fois
    coul = _parse(couleur)
    for _ in range(2):
        k = _somme(cible) / max(1, _somme(c))
        coul = tuple(max(0, min(255, round(fb + k * (cc - fb)))) for cc, fb in zip(coul, fond_t))
        r = rendre(_rgb(coul), [[fam, g, t, v, ls, dx, dy]])
        if not r:
            break
        c = r[0][1]
    t = round(t, 4) if isinstance(t, float) else t
    vus, autres = {(fam, g, t)}, []
    for _, mm, _ in notes2:
        f2 = tuple(fins[mm][:3])
        if f2 not in vus and len(autres) < 3:
            vus.add(f2); autres.append(" ".join(map(str, f2)))
    res = {"police": f"{g} {t}px {fam}", "texte": _rgb(coul), "ecart": round(notes2[0][0], 1), "autres": autres}
    if ls:
        res["espacement_lettres"] = f"{ls}px"
    if v != texte:
        res["casse"] = "majuscules" if v == texte.upper() else ("minuscules" if v == texte.lower() else "capitalisée")
    return res


def _variantes(texte):
    v = [texte]
    for w in (texte.upper(), texte.lower(), texte.title()):
        if w not in v:
            v.append(w)
    return v


# ─── forme : arrondi, anneau et ombre portée, par rendu de candidats ─────────────────────────────────────

MARGE, GARDE = 50, 70   # marge autour de l'élément ; on ne garde que GARDE px de chaque bord (le milieu est retiré)


def _plan(echantillons):
    """Fond de page (uni ou dégradé) : plan c = a + b·x + d·y par canal, aux moindres carrés."""
    n = len(echantillons)
    sx = sum(e[0] for e in echantillons); sy = sum(e[1] for e in echantillons)
    sxx = sum(e[0] ** 2 for e in echantillons); syy = sum(e[1] ** 2 for e in echantillons)
    sxy = sum(e[0] * e[1] for e in echantillons)
    m = [[n, sx, sy], [sx, sxx, sxy], [sy, sxy, syy]]

    def resoudre(v):
        import copy
        a = copy.deepcopy(m); b = list(v)
        for k in range(3):
            p = max(range(k, 3), key=lambda r: abs(a[r][k]))
            if abs(a[p][k]) < 1e-9:
                return [v[0] / n, 0, 0]
            a[k], a[p], b[k], b[p] = a[p], a[k], b[p], b[k]
            for r in range(k + 1, 3):
                f = a[r][k] / a[k][k]
                a[r] = [x - f * y for x, y in zip(a[r], a[k])]; b[r] -= f * b[k]
        x = [0, 0, 0]
        for k in (2, 1, 0):
            x[k] = (b[k] - sum(a[k][j] * x[j] for j in range(k + 1, 3))) / a[k][k]
        return x
    coefs = [resoudre([sum(e[2][c] for e in echantillons), sum(e[2][c] * e[0] for e in echantillons),
                       sum(e[2][c] * e[1] for e in echantillons)]) for c in range(3)]
    return lambda x, y: tuple(k[0] + k[1] * x + k[2] * y for k in coefs)


def _ombre_css(o):
    x, y, b, s, a, c = o
    coul = "0, 0, 0" if c is None else ", ".join(map(str, c))
    return f"{x}px {y}px {b}px {s}px rgba({coul}, {round(a, 2)})"


def forme(img, box, Navigateur, servir, dossier):
    """Arrondi exact, anneau extérieur et ombre portée d'un élément qui a un fond ou une bordure à lui.
    On rend des candidats sur fond transparent, on les pose sur le fond réel de la page, on garde le plus proche."""
    import os
    a = _analyse(img, box)
    if not a:
        return {}
    px = a["px"]
    x, y, w, h = box
    mg, mh = min(MARGE, x), min(MARGE, y)
    md, mb = min(MARGE, img.width - x - w), min(MARGE, img.height - y - h)
    if min(mg, mh, md, mb) < 0 or w < 6 or h < 6:
        return {}
    # coordonnées réduites : on retire le milieu de l'élément s'il est grand
    w2 = 2 * GARDE if w > 2 * GARDE + 4 else w
    h2 = 2 * GARDE if h > 2 * GARDE + 4 else h

    def vrai(i, j):   # (i, j) dans la case réduite → pixel de la capture
        xi = i - mg if i - mg < GARDE or w2 == w else i - mg + (w - w2)
        yj = j - mh if j - mh < GARDE or h2 == h else j - mh + (h - h2)
        return x + xi, y + yj
    W, H = mg + w2 + md, mh + h2 + mb
    # fond de page : pixels du cadre extérieur, loin de l'élément
    ech = []
    for j in range(H):
        for i in range(W):
            if min(i, j, W - 1 - i, H - 1 - j) < 4 and (i < mg or i >= mg + w2 or j < mh or j >= mh + h2):
                X, Y = vrai(i, j)
                ech.append((X, Y, px[X, Y][:3]))
    if len(ech) < 20:
        return {}
    fond, bord = a["fond"], a["bordure"]
    # au contact de l'élément, côté par côté : couleur et épaisseur de la première bande
    runs = []
    for (i0, j0, di, dj) in ((x - 1, y + h // 2, -1, 0), (x + w, y + h // 2, 1, 0), (x + w // 2, y - 1, 0, -1), (x + w // 2, y + h, 0, 1)):
        if not (0 <= i0 < img.width and 0 <= j0 < img.height):
            runs.append((0, None)); continue
        c0, k = px[i0, j0][:3], 0
        while k < 25:
            ii, jj = i0 + di * k, j0 + dj * k
            if not (0 <= ii < img.width and 0 <= jj < img.height) or _dist(px[ii, jj][:3], c0) > 6:
                break
            k += 1
        runs.append((k, c0))
    meme = [c for _, c in runs if c and _dist(c, runs[0][1] or (0, 0, 0)) <= 6]
    coul_anneau, anneau = None, 0
    if len(meme) == 4 and max(k for k, _ in runs) - min(k for k, _ in runs) <= 1 and max(k for k, _ in runs) < 25 \
            and _dist(runs[0][1], fond) > 6:
        coul_anneau, anneau = runs[0][1], min(k for k, _ in runs)   # anneau plein : box-shadow 0 0 0 Npx ou outline
    proches = Counter(c for _, c in runs if c and _dist(c, fond) > 6).most_common(1)
    if not coul_anneau and not proches and all(c and _dist(c, fond) <= 6 for _, c in runs):
        B = lambda X, Y: fond   # fond transparent : l'élément a la couleur de son parent (bouton à bordure seule)
    elif not coul_anneau and proches and proches[0][1] >= 3:
        c_ = proches[0][0]   # le parent direct, uni, au contact sur au moins 3 côtés
        B = lambda X, Y: c_
    else:
        # sinon (anneau, ombre, dégradé) : le cadre extérieur ; un voisin de la couleur de l'élément n'est pas le fond
        autres = [e for e in ech if _dist(e[2], fond) > 6 and not (coul_anneau and _dist(e[2], coul_anneau) <= 6)] or ech
        c_, n_ = Counter(e[2] for e in autres).most_common(1)[0]
        if n_ >= 0.15 * len(ech):
            B = lambda X, Y: c_
        else:   # dégradé : plan rogné deux fois sur les points qui s'en écartent (voisins)
            B = _plan(autres)
            for _ in range(2):
                autres = sorted(autres, key=lambda e: _dist(e[2], B(e[0], e[1])))[:max(20, int(len(autres) * 0.6))]
                B = _plan(autres)
    if _dist(fond, B(x + w // 2, y - 1 if y else y + h)) < 8 and not bord:
        return {}   # pas de fond propre : rien à mesurer
    # masque : tout l'extérieur + une bande de 14 px à l'intérieur, sans le texte ni les enfants
    masque = []
    for j in range(H):
        for i in range(W):
            X, Y = vrai(i, j)
            p = px[X, Y][:3]
            dedans = mg <= i < mg + w2 and mh <= j < mh + h2
            if dedans:
                prof = min(i - mg, mg + w2 - 1 - i, j - mh, mh + h2 - 1 - j)
                if prof > 14:
                    continue
                refs = [fond, B(X, Y)] + ([bord] if bord else [])
                if min(_dist(p, r) for r in refs) > 60:
                    continue
            else:
                b = B(X, Y)
                # un voisin (autre élément) n'est pas une ombre : on ne garde que le fond et ce qui l'assombrit
                if _dist(p, b) > 6 and not all(p[c] <= b[c] + 3 for c in range(3)) and not (coul_anneau and _dist(p, coul_anneau) <= 6):
                    continue
            masque.append((i, j, p, B(X, Y)))
    rmax = min(w, h) / 2

    def rendre(cands):
        """cands = [(rayon, [ombres])] → écart moyen de chacun."""
        n = len(os.listdir(dossier))
        cols = max(1, 1260 // (W + 10))
        html = ['<!doctype html><meta charset=utf-8><body style="margin:0;background:transparent">']
        for k, (r, ombres) in enumerate(cands):
            cx, cy = (k % cols) * (W + 10), (k // cols) * (H + 10)
            sh = ", ".join(([f"0 0 0 {anneau}px rgb{coul_anneau}"] if anneau else []) + [_ombre_css(o) for o in ombres]) or "none"
            bd = f"border:{a['bw']}px solid rgb{bord};" if bord else ""
            html.append(f'<div style="position:absolute;left:{cx + mg}px;top:{cy + mh}px;width:{w2}px;height:{h2}px;'
                        f'box-sizing:border-box;background:rgb{fond};{bd}border-radius:{r if isinstance(r, str) else str(r) + "px"};box-shadow:{sh}"></div>')
        hauteur = ((len(cands) - 1) // cols + 1) * (H + 10)
        html.append(f'<div style="height:{hauteur}px"></div>')
        f = Path(dossier) / f"forme-{n}.html"
        f.write_text("".join(html))
        png = str(Path(dossier) / f"forme-{n}.png")
        with Navigateur() as nav:
            nav.jouer(servir(dossier) + f.name, png=png, page_entiere=True, transparent=True)
        im = Image.open(png).convert("RGBA").load()
        res = []
        for k in range(len(cands)):
            cx, cy = (k % cols) * (W + 10), (k // cols) * (H + 10)
            tot = 0
            for i, j, p, b in masque:
                r_, g_, b_, al = im[cx + i, cy + j]
                al /= 255
                tot += abs(r_ * al + b[0] * (1 - al) - p[0]) + abs(g_ * al + b[1] * (1 - al) - p[1]) + abs(b_ * al + b[2] * (1 - al) - p[2])
            res.append(tot / max(1, len(masque)))
        return res, im, cols

    # 1) arrondi seul
    rs = sorted(set(list(range(0, int(min(rmax, 60)) + 1)) + [int(rmax)])) + (["50%"] if w != h and (w2, h2) == (w, h) else [])
    notes, _, _ = rendre([(r, []) for r in rs])
    e0, r = min(zip(notes, rs))
    # 2) ombre : s'il reste un écart à l'extérieur
    ext = [abs(sum(p) - sum(b)) for i, j, p, b in masque if not (mg - anneau <= i < mg + w2 + anneau and mh - anneau <= j < mh + h2 + anneau)]
    ombre = None
    if ext and sum(ext) / len(ext) > 1.5:
        grille = [(0, yy, bb, 0, aa, None) for bb in (0, 6, 12, 20, 30, 45) for yy in (0, 3, 6, 10, 15, 20) for aa in (.12, .25, .45, .7, 1)]
        notes, _, _ = rendre([(r, [o]) for o in grille])
        e1, k = min((n, k) for k, n in enumerate(notes))
        if e1 < e0 * 0.85 - 0.3:
            ombre, meilleur = grille[k], e1
            pas = {0: (1, 2, 4, 8), 1: (1, 2, 4, 8), 2: (1, 2, 4, 8, 16), 3: (1, 2, 4), 4: (.02, .05, .1, .2)}
            for _ in range(5):
                vois = []
                for p, ds in pas.items():
                    for d in ds:
                        for sgn in (-1, 1):
                            o = list(ombre); o[p] = round(o[p] + sgn * d, 2)
                            if o[2] < 0 or not 0.02 <= o[4] <= 1:
                                continue
                            vois.append((r, [tuple(o)]))
                vois += [(r + d, [ombre]) for d in (-2, -1, 1, 2) if not isinstance(r, str) and 0 <= r + d <= rmax]
                notes, _, _ = rendre(vois)
                e2, k = min((n, k) for k, n in enumerate(notes))
                if e2 >= meilleur - 0.05:
                    break
                meilleur, (r, (ombre,)) = e2, vois[k]
            # couleur de l'ombre : on la déduit de l'opacité rendue en noir
            notes, im, cols = rendre([(r, [ombre])])
            sc, poids = [0, 0, 0], 0
            for i, j, p, b in masque:
                if mg <= i < mg + w2 and mh <= j < mh + h2:
                    continue
                al = im[i, j][3] / 255
                if al > 0.15:
                    for c in range(3):
                        sc[c] += (p[c] - b[c] * (1 - al)) / al * al
                    poids += al
            # opacité et couleur se compensent : on essaie plusieurs opacités, la couleur suit
            essais = []
            for f in (1, 1.1, 1.25, 1.5, 2, 3, 4):
                al2 = min(1, ombre[4] * f)
                if essais and al2 == essais[-1][4]:
                    continue
                sc, poids = [0, 0, 0], 0
                for i, j, p, b in masque:
                    if mg <= i < mg + w2 and mh <= j < mh + h2:
                        continue
                    al = im[i, j][3] / 255 * al2 / ombre[4]
                    if al > 0.15:
                        for c in range(3):
                            sc[c] += (p[c] - b[c] * (1 - al))
                        poids += al
                if poids:
                    essais.append(ombre[:4] + (al2, tuple(max(0, min(255, round(v / poids))) for v in sc)))
            if essais:
                n2, _, _ = rendre([(r, [o]) for o in essais])
                e3, k = min((n, k) for k, n in enumerate(n2))
                # une ombre teintée ne l'emporte que si elle est nettement meilleure que le noir (sinon la teinte
                # n'est que l'erreur d'estimation du fond, et opacité/couleur se compensent)
                if e3 < meilleur * 0.9:
                    ombre, meilleur = essais[k], e3
            # dernier affinage fin : décalage et flou au pixel, opacité au centième
            for _ in range(4):
                vois = []
                for p, ds in ((1, (1,)), (2, (1, 2)), (4, (.01, .02, .03)), (0, (1,)), (3, (1,))):
                    for d in ds:
                        for sgn in (-1, 1):
                            o = list(ombre); o[p] = round(o[p] + sgn * d, 2)
                            if o[2] >= 0 and 0.02 <= o[4] <= 1:
                                vois.append((r, [tuple(o)]))
                notes, _, _ = rendre(vois)
                e2, k = min((n, k) for k, n in enumerate(notes))
                if e2 >= meilleur - 0.01:
                    break
                meilleur, (r, (ombre,)) = e2, vois[k]
            # valeurs rondes (ce qu'un humain écrit) : gardées si elles expliquent l'image presque aussi bien
            def ronds(v, pas_=(2, 5, 10)):
                return sorted({v} | {round(v / m) * m for m in pas_})
            x0, y0_, b0, s0, a0, c0 = ombre
            alphas = sorted({a0} | {round(round(a0 / .05) * .05 + d, 2) for d in (-.05, 0, .05)} | {round(a0, 1)})
            cands = [(r, [(xx, yy, bb, ss, aa, c0)]) for xx in ronds(x0) for yy in ronds(y0_) for bb in ronds(b0)
                     for ss in sorted({s0, 0}) for aa in alphas if 0.02 <= aa <= 1 and bb >= 0]
            def rondeur(o):
                return sum(v % 10 != 0 for v in o[:4]) + sum(v % 5 != 0 for v in o[:4]) + (round(o[4] * 100) % 5 != 0)
            if len(cands) <= 400:
                notes, _, _ = rendre(cands)
                bons = [(rondeur(c[1][0]), n, c) for n, c in zip(notes, cands) if n <= meilleur * 1.08]
                if bons:
                    _, n, (r, (ombre,)) = min(bons, key=lambda b: (b[0], b[1]))
                    meilleur = min(meilleur, n)
                if ombre[5] is not None and max(ombre[5]) <= 6:
                    ombre = ombre[:5] + (None,)
            e0 = meilleur
    if r == "50%":
        res = {"arrondi": "50% (ellipse)"}
    else:
        res = {"arrondi": f"{r}px" + (" (cercle/pilule : 50%)" if r >= rmax - 0.5 and r > 4 else "")}
    if anneau:
        res["anneau"] = f"{anneau}px {_rgb(coul_anneau)} (box-shadow 0 0 0 {anneau}px, ou outline)"
    if ombre:
        res["ombre"] = _ombre_css(ombre)
    res["ecart_forme"] = round(e0, 1)
    return res
