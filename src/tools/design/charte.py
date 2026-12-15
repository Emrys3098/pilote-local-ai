"""DESIGN.md — la charte partagée d'un design (13/11/2026, idée reprise de la vidéo « agent designer » de Fabs).

Source de vérité visuelle que TOUS les agents lisent : l'outil Design (qui l'écrit), le dev (Pilote, Qwen dans le chat)
qui la reproduit, et le relecteur (design_revue) qui compare l'écran rendu à cette charte et aux maquettes.

Deux sortes de sections :
  - MESURÉES (palette, couleurs, typographie, formes, contrastes, maquettes, notes du moteur) : relevées dans le code du
    design à chaque version, jamais écrites à la main — on ne croit que les vrais chiffres ;
  - ÉCRITES (direction artistique, personnages et références, règles fixes, historique, sections libres) : gardées d'une
    version à l'autre, modifiables par design_charte.
"""
from __future__ import annotations

import collections
import re
import time
from pathlib import Path

MESUREES = ["Palette (jetons du code)", "Couleurs les plus utilisées", "Typographie", "Formes", "Contrastes (WCAG)",
            "Maquettes de référence", "Notes du moteur de design"]
ORDRE = ["Direction artistique", *MESUREES[:5], "Personnages et images de référence", "Règles fixes", "Maquettes de référence",
         "Notes du moteur de design", "Historique"]
REGLES_FIXES = """- Logo et icônes SANS texte dans l'image : le nom de l'appli est écrit en code (texte HTML/CSS, police de la charte).
  Un modèle d'image qui doit écrire un mot redessine aussi le logo : il change à chaque fois.
- Personnage, mascotte, boss : TOUJOURS son image de référence (+ sa fiche ci-dessus), jamais la description seule —
  sans référence, le modèle dessine quelqu'un d'autre (cheveux, taille, détails).
- Images d'interface compressées : moins de 100 Ko chacune (WebP ou PNG optimisé, à la taille d'affichage).
- Couleurs et polices : uniquement celles de cette charte (jetons ci-dessus). Une nouvelle couleur = mise à jour de la charte d'abord.
- Contraste du texte : au moins 4,5:1 (3:1 pour les gros titres).
- Le relecteur (design_revue) décrit les écarts ; il ne corrige pas lui-même. Le dev corrige."""

_COULEUR = re.compile(r"#[0-9a-fA-F]{8}\b|#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3,4}\b|rgba?\([^)]{5,60}\)|hsla?\([^)]{5,60}\)|oklch\([^)]{5,60}\)")
_VAR = re.compile(r"(--[\w-]+)\s*:\s*([^;{}]+?)\s*(?:;|})")
_FONT = re.compile(r"font-family\s*:\s*([^;{}]+?)\s*(?:;|})", re.I)
_GFONT = re.compile(r"fonts\.googleapis\.com/css2?\?([^\"')\s>]+)")
_RAYON = re.compile(r"border-radius\s*:\s*([^;{}]+?)\s*(?:;|})", re.I)
_OMBRE = re.compile(r"box-shadow\s*:\s*([^;{}]+?)\s*(?:;|})", re.I)
_TAILLE = re.compile(r"font-size\s*:\s*([^;{}]+?)\s*(?:;|})", re.I)


# ───────────────────────────── Lecture du code ─────────────────────────────
SOURCES = (".jsx", ".tsx", ".css", ".html", ".htm", ".js", ".vue", ".svelte")


def code_du_design(espace: Path, limite: int = 600_000) -> str:
    """Sources du design (App.jsx, .css, .html…) — PAS la page compilée (3 Mo de moteur React autour)."""
    morceaux = []
    if espace.is_file():
        return espace.read_text(errors="replace")[:limite]
    for f in sorted(espace.rglob("*")):
        if f.is_file() and f.suffix.lower() in SOURCES and f.stat().st_size < 400_000 and \
                not any(x in f.parts for x in ("node_modules", ".qwen", "references", "dist", ".git")):
            morceaux.append(f.read_text(errors="replace"))
        if sum(map(len, morceaux)) > limite:
            break
    return "\n".join(morceaux)[:limite]


def _hex(c: str) -> str | None:
    """Couleur CSS simple → #rrggbb (hex et rgb seulement ; le reste est laissé tel quel)."""
    c = c.strip().lower()
    if c.startswith("#"):
        h = c[1:]
        if len(h) in (3, 4):
            h = "".join(x * 2 for x in h[:3])
        return "#" + h[:6] if len(h) >= 6 else None
    m = re.match(r"rgba?\(\s*(\d+)[ ,]+(\d+)[ ,]+(\d+)", c)
    if m:
        return "#" + "".join(f"{min(255, int(x)):02x}" for x in m.groups())
    return None


def _lum(h: str) -> float:
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda x: x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contraste(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def mesurer(code: str) -> dict:
    """Relevé chiffré du code : jetons, couleurs, polices, formes."""
    sans_svg = re.sub(r"<svg[\s\S]*?</svg>", " ", code, flags=re.I)   # les dessins SVG ne sont pas la charte
    variables = {}
    for nom, val in _VAR.findall(sans_svg):
        if nom.startswith(("--od-", "--phone-", "--tw-", "--ocd-")):   # cadre d'aperçu / outils, pas la charte
            continue
        if nom not in variables and len(val) < 120:
            variables[nom] = val.strip()
    couleurs = collections.Counter()
    for c in _COULEUR.findall(sans_svg):
        h = _hex(c)
        if h or re.match(r"^(hsla?|oklch)\(\s*[\d.]", c.strip()):   # ignore les gabarits JS (« rgba(${r}…) »)
            couleurs[h or c.strip()] += 1
    polices = collections.Counter(p.strip().strip("'\"") for f in _FONT.findall(sans_svg) for p in [f.split(",")[0]]
                                  if not p.strip().startswith("var("))
    gfonts = []
    for q in _GFONT.findall(code):
        for fam in re.findall(r"family=([^&:]+)", q):
            gfonts.append(fam.replace("+", " "))
    return {
        "variables": variables,
        "couleurs": couleurs.most_common(14),
        "polices": polices.most_common(6),
        "polices_google": sorted(set(gfonts)),
        "rayons": collections.Counter(r.strip() for r in _RAYON.findall(sans_svg)).most_common(5),
        "ombres": collections.Counter(o.strip() for o in _OMBRE.findall(sans_svg)).most_common(3),
        "tailles": collections.Counter(t.strip() for t in _TAILLE.findall(sans_svg)).most_common(8),
    }


def _sur(nom: str) -> str:
    """« primary-ink » / « on-primary » → « primary » (couleur de texte posée SUR ce jeton) ; sinon ''."""
    n = nom.lower().lstrip("-")
    for suf in ("-ink", "-fg", "-text", "-foreground", "-contrast"):
        if n.endswith(suf):
            return n[: -len(suf)]
    return n[3:] if n.startswith("on-") else ""


DECOR = ("border", "line", "track", "ring", "shadow", "outline", "divider", "stroke", "grid", "glow")


def _role(nom: str) -> str:
    n = nom.lower()
    if any(d in n for d in DECOR):
        return "décor"
    if _sur(n) or any(m in n for m in ("text", "-fg", "foreground", "ink", "texte")) or n.strip("-") == "fg":
        return "texte"
    for mots, role in ((("bg", "background", "fond", "surface", "paper", "canvas", "soft", "tint", "sunk", "panel",
                         "card", "parchment"), "fond"),
                       (("primary", "accent", "brand", "main", "cta", "action"), "accent"),
                       (("muted", "secondary", "subtle", "border", "line"), "secondaire"),
                       (("danger", "error", "erreur"), "erreur"), (("success", "ok", "valid"), "succès"),
                       (("warn", "alerte"), "alerte")):
        if any(m in n for m in mots):
            return role
    return ""


def _contrastes(variables: dict, couleurs: list) -> list[tuple[str, str, float]]:
    """Paires texte/fond déduites des noms de jetons ; à défaut, couleur la plus claire vs la plus sombre."""
    resolu = {nom.lstrip("-"): _hex(val) for nom, val in variables.items() if _hex(val)}
    paires = _contraste_jetons(resolu)
    if not paires:
        hexes = [c for c, _ in couleurs if isinstance(c, str) and c.startswith("#") and len(c) == 7][:8]
        if len(hexes) >= 2:
            clair = max(hexes, key=_lum)
            for h in hexes:
                if h != clair:
                    paires.append((h, clair, contraste(h, clair)))
    return paires[:16]


# ───────────────────────────── DESIGN.md : charte du moteur + charte partagée ─────────────────────────────
# Le fichier = [charte écrite par le moteur de design (en-tête YAML de jetons + explications)]
#              MARQUE
#              [charte partagée : sections de l'équipe d'agents, gardées d'une version à l'autre]
MARQUE = "<!-- ═══ CHARTE PARTAGÉE (agents) : sections ci-dessous gardées d'une version à l'autre ═══ -->"


def separer(texte: str) -> tuple[str, str]:
    """→ (partie moteur, partie partagée)."""
    if MARQUE in texte:
        a, b = texte.split(MARQUE, 1)
        return a.rstrip(), b.strip()
    if texte.lstrip().startswith("# DESIGN.md — "):   # ancien format : tout est partagé
        return "", texte
    return texte.rstrip(), ""


def jetons_couleur(moteur: str) -> dict[str, str]:
    """Couleurs de l'en-tête YAML du moteur (colors: / tokens: color:) → {chemin.du.jeton: #rrggbb}."""
    if not moteur.lstrip().startswith("---"):
        return {}
    entete = moteur.lstrip()[3:].split("\n---", 1)[0]
    pile: list[tuple[int, str]] = []
    out = {}
    for l in entete.splitlines():
        m = re.match(r"^(\s*)([\w.-]+)\s*:\s*(.*)$", l)
        if not m:
            continue
        ind, cle, val = len(m[1]), m[2], m[3].strip().strip("'\"")
        while pile and pile[-1][0] >= ind:
            pile.pop()
        chemin = ".".join([c for _, c in pile] + [cle])
        if not val:
            pile.append((ind, cle))
            continue
        h = _hex(val) if _COULEUR.fullmatch(val) else None
        if h and ("color" in chemin.lower() or "colour" in chemin.lower()):
            out[chemin] = h
    return out


def lire_sections(texte: str) -> dict[str, str]:
    sections, cle, buf = {}, None, []
    for l in texte.splitlines():
        if l.startswith("## "):
            if cle:
                sections[cle] = "\n".join(buf).strip()
            cle, buf = _nettoyer_cle(l[3:]), []
        elif cle:
            buf.append(l)
    if cle:
        sections[cle] = "\n".join(buf).strip()
    return sections


def _nettoyer_cle(cle: str) -> str:
    return cle.replace("*(mesuré)*", "").strip()


def _partagee(sections: dict[str, str]) -> str:
    corps = []
    for cle in ORDRE + [k for k in sections if k not in ORDRE]:
        if sections.get(cle):
            corps.append(f"## {cle}{' *(mesuré)*' if cle in MESUREES else ''}\n{sections[cle].strip()}\n")
    return ("> Charte partagée : source de vérité visuelle. Tous les agents la lisent AVANT de travailler (designer, dev, "
            "relecteur). Les sections *mesurées* sont relevées dans le code à chaque version ; les autres se modifient avec "
            "design_charte.\n\n" + "\n".join(corps))


def assembler(titre: str, moteur: str, sections: dict[str, str]) -> str:
    tete = moteur.rstrip() + "\n\n" if moteur.strip() else f"# DESIGN.md — {titre}\n\n"
    return tete + MARQUE + "\n\n" + _partagee(sections)


def _contraste_jetons(jetons: dict[str, str]) -> list[tuple[str, str, float]]:
    court = {k.split(".")[-1]: h for k, h in jetons.items()}
    fonds = [(k, h) for k, h in court.items() if _role(k) == "fond" and not _sur(k)]
    fonds.sort(key=lambda kh: not any(x in kh[0] for x in ("paper", "bg", "background", "surface", "panel")))
    out = []
    for k, h in court.items():
        base = _sur(k)
        if base:                         # texte posé sur un jeton précis (bouton) : seulement cette paire
            if base in court:
                out.append((k, base, contraste(h, court[base])))
        elif _role(k) == "texte":
            for kf, hf in fonds[:2]:
                if h != hf:
                    out.append((k, kf, contraste(h, hf)))
    return out[:20]


def generer(job: dict, espace: Path, dossier_resultat: Path, page_nom: str, ancien: str = "") -> str:
    """DESIGN.md d'une version de design.
    espace : sources du design (où le moteur a pu écrire son propre DESIGN.md) ;
    ancien : DESIGN.md du design parent ou de la charte fournie (sa partie partagée est gardée)."""
    moteur_md = (espace / "DESIGN.md").read_text(errors="replace") if (espace / "DESIGN.md").is_file() else ""
    moteur, _ = separer(moteur_md)            # le moteur a pu recopier l'ancienne partie partagée : on la reprend d'« ancien »
    if not moteur and ancien:
        moteur = separer(ancien)[0]          # retouche sans nouvelle charte moteur : on garde la précédente
    garde = {k: v for k, v in lire_sections(separer(ancien)[1]).items() if k not in MESUREES}
    m = mesurer(code_du_design(espace))
    jetons = jetons_couleur(moteur)
    s: dict[str, str] = {}
    s["Direction artistique"] = garde.pop("Direction artistique", "") or job.get("demande", "")[:3000]
    if not jetons:   # pas de charte moteur exploitable : on relève tout dans le code
        lignes = [f"| `{n}` | `{v}` | {_role(n)} |" for n, v in list(m["variables"].items())[:60]
                  if _COULEUR.search(v) or any(x in n.lower() for x in ("font", "radius", "shadow", "space", "gap", "size"))]
        s["Palette (jetons du code)"] = ("| Jeton | Valeur | Rôle |\n|---|---|---|\n" + "\n".join(lignes)) if lignes else \
            "Aucun jeton CSS (--variable) dans le code : utiliser les couleurs ci-dessous."
        typo = []
        if m["polices"]:
            typo.append("Polices : " + ", ".join(f"**{p}** ×{n}" for p, n in m["polices"]))
        if m["polices_google"]:
            typo.append("Chargées depuis Google Fonts : " + ", ".join(m["polices_google"]))
        if m["tailles"]:
            typo.append("Tailles relevées : " + ", ".join(f"`{t}`" for t, _ in m["tailles"]))
        s["Typographie"] = "\n".join(typo) or "—"
        formes = ([("Arrondis : " + ", ".join(f"`{r}` ×{n}" for r, n in m["rayons"]))] if m["rayons"] else []) + \
                 ([("Ombres : " + "; ".join(f"`{o}`" for o, _ in m["ombres"]))] if m["ombres"] else [])
        s["Formes"] = "\n".join(formes) or "—"
    hors = []
    if jetons:
        connues = set(jetons.values())
        hors = [(c, n) for c, n in m["couleurs"] if isinstance(c, str) and c.startswith("#") and c not in connues]
    s["Couleurs les plus utilisées"] = (", ".join(f"`{c}` ×{n}" for c, n in m["couleurs"]) or "—") + \
        (("\n\nUtilisées dans le code mais ABSENTES des jetons de la charte : " + ", ".join(f"`{c}` ×{n}" for c, n in hors[:10]))
         if hors else "")
    paires = _contraste_jetons(jetons) if jetons else _contrastes(m["variables"], m["couleurs"])
    if paires:
        s["Contrastes (WCAG)"] = "_Paires déduites des NOMS des jetons (texte sur fond principal) ; design_revue mesure les vrais " \
            "contrastes de chaque texte à l'écran._\n" + "\n".join(
            f"- `{a}` sur `{b}` : **{r}:1** {'✅' if r >= 4.5 else '⚠️ trop faible pour du texte courant (gros titres seulement)' if r >= 3 else '❌ illisible en texte'}"
            for a, b, r in paires)
    s["Personnages et images de référence"] = garde.pop("Personnages et images de référence", "") or \
        "_Aucun pour l'instant. Chaque personnage : personnage_fiche (outil Création), puis design_charte pour l'ajouter ici._"
    s["Règles fixes"] = garde.pop("Règles fixes", "") or REGLES_FIXES
    maquettes = [f"- `{f.name}`" for f in sorted(dossier_resultat.glob("apercu-*.png"))]
    maquettes.append(f"- page interactive : `{page_nom}` (dossier `{dossier_resultat}`)")
    s["Maquettes de référence"] = "\n".join(maquettes)
    if job.get("message_moteur"):
        s["Notes du moteur de design"] = job["message_moteur"][:2500]
    ligne = f"- {time.strftime('%d/%m/%Y %H:%M')} — version `{job['id']}`" + \
            (f" (retouche de `{job['parent']}`)" if job.get("parent") else "") + f" : {job.get('demande', '')[:300]}"
    s["Historique"] = (garde.pop("Historique", "") + "\n" + ligne).strip()
    s.update(garde)   # sections libres ajoutées par design_charte
    return assembler(job.get("titre") or job.get("demande", "design")[:60], moteur, s)


def modifier_section(texte: str, section: str, contenu: str, ajouter: bool = False) -> str:
    section = _nettoyer_cle(section)
    if section in MESUREES:
        raise ValueError(f"« {section} » est mesurée dans le code : change le design (design_retoucher), pas la charte à la main.")
    moteur, partagee = separer(texte)
    s = lire_sections(partagee)
    s[section] = (s.get(section, "") + "\n" + contenu).strip() if ajouter else contenu.strip()
    return assembler("design", moteur, s)


def resume_pour_consigne(texte: str, limite: int = 12000) -> str:
    """Charte à injecter dans la consigne d'un moteur de design (sans l'historique ni les notes du moteur)."""
    moteur, partagee = separer(texte)
    s = lire_sections(partagee)
    for k in ("Historique", "Notes du moteur de design", "Maquettes de référence"):
        s.pop(k, None)
    return (moteur[:7000] + "\n\n" + "\n\n".join(f"## {k}\n{v}" for k, v in s.items() if v))[:limite]
