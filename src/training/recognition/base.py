"""Reconnaissance visuelle (25/11/2026) — cœur commun, SANS sujet imposé : l'admin crée autant de DOMAINES qu'il veut
(navires, consoles de jeu, avions, monnaies…) et enseigne à Qwen, pour chacun, quoi regarder et comment conclure.

Chaque domaine = un dossier $RECO_DONNEES/domaines/<domaine>/ (déplaçable seul vers un autre disque) :
  grille.json   description, méthode propre au domaine, critères (quoi observer), consignes de l'admin
  reco.db       fiches (ce qu'on reconnaît : classe de navire, modèle de console…), exemplaires (objets précis avec
                leur identifiant : matricule, numéro de série, immatriculation…), images de référence, corrections
  images/<fiche>/…   index/ (empreintes DINOv3)
Modèles de grilles réutilisables : ~/scripts/reconnaissance/modeles/*.json.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import shutil
import sqlite3
import time
import unicodedata
from pathlib import Path

ICI = Path(__file__).resolve().parent
MODELES = ICI / "modeles"
DONNEES = Path(os.environ.get("RECO_DONNEES", str(Path.home() / "data/reconnaissance")))
DOMAINES = DONNEES / "domaines"
TACHES = DONNEES / "taches"
RESERVE_GO = float(os.environ.get("RECO_RESERVE_GO", "40"))    # on n'écrit plus d'images sous ce seuil de place libre
TYPES = ("choix", "choix_multiple", "texte", "nombre", "identifiant")

for d in (DONNEES, DOMAINES, TACHES):
    d.mkdir(parents=True, exist_ok=True)

SCHEMA = """
create table if not exists fiches (fiche text primary key, nom text, groupe text, categorie text, criteres text,
  dimensions text, silhouette text, sources text, notes text, statut text, par text, maj text);
create table if not exists exemplaires (identifiant text, nom text, fiche text, groupe text, notes text,
  primary key (identifiant, fiche));
create table if not exists images (id integer primary key, chemin text unique, fiche text, exemplaire text, angle text,
  conditions text, source text, licence text, auteur text, annotations text, annote_par text, ajoute text,
  exclue integer default 0);
create table if not exists corrections (id integer primary key, quand text, image text, observations text,
  propose text, bonne_fiche text, explication text);
create index if not exists images_fiche on images(fiche);
"""


def maintenant() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def cle(texte: str) -> str:
    t = unicodedata.normalize("NFKD", str(texte)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:60]


def norm(v) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode().lower()).strip()


def norm_id(m: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKD", str(m)).encode("ascii", "ignore").decode().upper())


def place_libre_go(chemin: Path = DONNEES) -> float:
    return shutil.disk_usage(chemin).free / 1e9


# ── domaines ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def domaines() -> list[str]:
    return sorted(p.name for p in DOMAINES.iterdir() if (p / "grille.json").exists())


def modeles() -> dict[str, str]:
    return {p.stem: json.loads(p.read_text()).get("description", "") for p in sorted(MODELES.glob("*.json"))}


class Domaine:
    def __init__(self, nom: str):
        self.nom = cle(nom)
        self.dossier = DOMAINES / self.nom
        if not (self.dossier / "grille.json").exists():
            dispo = ", ".join(domaines()) or "aucun"
            raise LookupError(f"domaine inconnu : {nom!r} (domaines : {dispo} ; reco_domaine pour en créer un)")
        self.grille_f = self.dossier / "grille.json"
        self.db_f = self.dossier / "reco.db"
        self.images = self.dossier / "images"
        self.index = self.dossier / "index"
        for d in (self.images, self.index):
            d.mkdir(exist_ok=True)

    @staticmethod
    def creer(nom: str, description: str = "", modele: str = "", methode: str = "") -> "Domaine":
        k = cle(nom)
        if not k:
            raise ValueError("nom de domaine vide")
        d = DOMAINES / k
        d.mkdir(parents=True, exist_ok=True)
        f = d / "grille.json"
        if not f.exists():
            g = {"description": "", "methode": "", "criteres": [], "consignes": []}
            if modele:
                src = MODELES / f"{cle(modele)}.json"
                if not src.exists():
                    raise LookupError(f"modèle inconnu : {modele!r} (modèles : {', '.join(modeles()) or 'aucun'})")
                g = json.loads(src.read_text())
                g.pop("_note", None)
                g["consignes"] = []
            g["cree_le"] = maintenant()
            f.write_text(json.dumps(g, ensure_ascii=False, indent=1))
        dom = Domaine(k)
        if description or methode:
            dom.modifier_infos(description, methode)
        return dom

    # ── verrou / base ──
    @contextlib.contextmanager
    def verrou(self):
        with open(self.dossier / ".verrou", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_f, timeout=30)
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        return c

    # ── grille ──
    def grille(self) -> dict:
        g = json.loads(self.grille_f.read_text())
        for k in ("criteres", "consignes"):
            g.setdefault(k, [])
        return g

    def _ecrire_grille(self, g: dict) -> None:
        tmp = self.grille_f.with_suffix(".tmp")
        tmp.write_text(json.dumps(g, ensure_ascii=False, indent=1))
        os.replace(tmp, self.grille_f)

    def modifier_infos(self, description: str = "", methode: str = "") -> dict:
        with self.verrou():
            g = self.grille()
            if description:
                g["description"] = description.strip()
            if methode:
                g["methode"] = methode.strip()
            self._ecrire_grille(g)
            return g

    def criteres(self) -> dict[str, dict]:
        return {c["id"]: c for c in self.grille()["criteres"]}

    def modifier_critere(self, cid: str, champs: dict, supprimer: bool = False) -> dict | None:
        cid = cle(cid).replace("-", "_")
        with self.verrou():
            g = self.grille()
            lst = g["criteres"]
            i = next((k for k, c in enumerate(lst) if c["id"] == cid), None)
            if supprimer:
                if i is not None:
                    lst.pop(i)
                self._ecrire_grille(g)
                return None
            c = lst[i] if i is not None else {"id": cid, "nom": cid, "type": "choix", "poids": 2, "valeurs": [], "famille": "général"}
            for k, v in champs.items():
                if v not in (None, "", []):
                    c[k] = v
            if c.get("type") not in TYPES:
                c["type"] = "choix"
            c["poids"] = max(1, min(int(c.get("poids") or 2), 3))
            c["maj"] = maintenant()
            if i is None:
                lst.append(c)
            self._ecrire_grille(g)
            return c

    def ajouter_consigne(self, texte: str, famille: str = "", critere: str = "", par: str = "admin") -> dict:
        with self.verrou():
            g = self.grille()
            n = max([c.get("id", 0) for c in g["consignes"]] + [0]) + 1
            c = {"id": n, "texte": texte.strip(), "famille": famille, "critere": critere, "par": par, "quand": maintenant()}
            g["consignes"].append(c)
            self._ecrire_grille(g)
            return c

    def retirer_consigne(self, n: int) -> bool:
        with self.verrou():
            g = self.grille()
            avant = len(g["consignes"])
            g["consignes"] = [c for c in g["consignes"] if c.get("id") != int(n)]
            self._ecrire_grille(g)
            return len(g["consignes"]) < avant

    # ── fiches ──
    def fiche(self, nom: str) -> dict | None:
        with self.db() as c:
            r = c.execute("select * from fiches where fiche=?", (cle(nom),)).fetchone() or \
                c.execute("select * from fiches where lower(nom) like ? limit 1", (f"%{str(nom).lower()}%",)).fetchone()
            if not r:
                return None
            f = dict(r)
            for k in ("criteres", "dimensions", "silhouette"):
                f[k] = json.loads(f[k] or "{}")
            f["exemplaires"] = [dict(u) for u in c.execute("select identifiant, nom, notes from exemplaires where fiche=?", (f["fiche"],))]
            f["nb_images"] = c.execute("select count(*) from images where fiche=? and exclue=0", (f["fiche"],)).fetchone()[0]
            return f

    def enregistrer_fiche(self, nom: str, groupe: str = "", categorie: str = "", criteres: dict | None = None,
                          dimensions: dict | None = None, silhouette: dict | None = None, exemplaires: list | None = None,
                          sources: str = "", notes: str = "", par: str = "Qwen") -> dict:
        k = cle(nom)
        old = self.fiche(k) or {}
        defs = self.criteres()
        crit = dict(old.get("criteres") or {})
        for cid, v in (criteres or {}).items():
            if v in (None, "", []):
                continue
            crit[cid] = v if isinstance(v, list) or defs.get(cid, {}).get("type") not in ("choix", "choix_multiple") else [v]
        dims = {**(old.get("dimensions") or {}), **{a: b for a, b in (dimensions or {}).items() if b not in (None, "", 0)}}
        sil = {**(old.get("silhouette") or {}), **{a: b for a, b in (silhouette or {}).items() if b not in (None, "")}}
        with self.db() as c:
            c.execute("insert or replace into fiches values (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (k, old.get("nom") or nom, groupe or old.get("groupe", ""), categorie or old.get("categorie", ""),
                       json.dumps(crit, ensure_ascii=False), json.dumps(dims, ensure_ascii=False),
                       json.dumps(sil, ensure_ascii=False), "\n".join(x for x in (old.get("sources"), sources) if x),
                       notes or old.get("notes", ""), "validée" if par == "admin" else "à valider", par, maintenant()))
            for u in exemplaires or []:
                if isinstance(u, str):
                    u = {"nom": u}
                ident = norm_id(u.get("identifiant", "")) and u.get("identifiant", "").strip() or "?" + cle(u.get("nom", ""))
                c.execute("insert or replace into exemplaires values (?,?,?,?,?)",
                          (ident, u.get("nom", ""), k, groupe or old.get("groupe", ""), u.get("notes", "")))
        return self.fiche(k)

    def valider_fiche(self, nom: str) -> bool:
        with self.db() as c:
            return c.execute("update fiches set statut='validée', maj=? where fiche=?", (maintenant(), cle(nom))).rowcount > 0

    def fiches(self, groupe: str = "", categorie: str = "") -> list[dict]:
        with self.db() as c:
            rows = c.execute("select f.fiche, f.nom, f.groupe, f.categorie, f.statut, (select count(*) from images i where "
                             "i.fiche=f.fiche and i.exclue=0) n from fiches f order by f.groupe, f.nom").fetchall()
        return [dict(r) for r in rows if norm(groupe) in norm(r["groupe"]) and norm(categorie) in norm(r["categorie"])]

    # ── identification ──
    def scorer(self, observations: dict, longueur_m: float = 0, ratios: dict | None = None, groupe: str = "") -> list[dict]:
        """Accord = +poids, contradiction nette = −2×poids, critère absent de la fiche = neutre ; un identifiant lu
        (matricule, n° de série…) qui correspond à un exemplaire connu pèse +12."""
        defs = self.criteres()
        obs = {k: v for k, v in (observations or {}).items() if not (_vals(v) <= INCONNU)}
        idents = {k: v for k, v in obs.items() if defs.get(k, {}).get("type") == "identifiant"}
        with self.db() as c:
            lignes = c.execute("select * from fiches").fetchall()
            exs = [dict(u) for u in c.execute("select * from exemplaires")]
        trouves: dict[str, list] = {}
        for cid, v in idents.items():
            lu_id, lu_txt = norm_id(v), norm(v)
            for u in exs:
                ui = norm_id(u["identifiant"]) if not u["identifiant"].startswith("?") else ""
                ok = (ui and lu_id and (ui == lu_id or (len(lu_id) >= 2 and re.sub(r"^[A-Z]+", "", ui) == re.sub(r"^[A-Z]+", "", lu_id) != "")))
                ok = ok or (norm(u["nom"]) and len(lu_txt) >= 3 and (norm(u["nom"]) in lu_txt or lu_txt in norm(u["nom"])))
                if ok and u not in trouves.setdefault(u["fiche"], []):
                    trouves[u["fiche"]].append(u)
        res = []
        for r in lignes:
            fc = json.loads(r["criteres"] or "{}")
            dims = json.loads(r["dimensions"] or "{}")
            sil = json.loads(r["silhouette"] or "{}")
            score = maxi = 0.0
            pour, contre = [], []
            for cid, v in obs.items():
                d = defs.get(cid)
                if not d or d.get("type") == "identifiant" or cid not in fc or cid == "longueur_m":
                    continue
                p = float(d.get("poids", 2))
                o, f = _vals(v), _vals(fc[cid])
                if d.get("type") == "texte":
                    ok = any(a in b or b in a for a in o for b in f)
                elif d.get("type") == "nombre":
                    try:
                        ok = abs(float(v) - float(fc[cid])) <= 0.15 * max(1.0, abs(float(fc[cid])))
                    except (TypeError, ValueError):
                        continue
                else:
                    ok = bool(o & f)
                maxi += p
                if ok:
                    score += p
                    pour.append(d.get("nom", cid))
                else:
                    score -= 2 * p
                    contre.append(f"{d.get('nom', cid)} (vu : {', '.join(sorted(o))} ; fiche : {', '.join(sorted(f))})")
            if groupe and norm(groupe) not in norm(r["groupe"]):
                score -= 6
                contre.append(f"groupe {r['groupe']} ≠ {groupe}")
            lg = float(longueur_m or obs.get("longueur_m") or 0)
            if lg and dims.get("longueur_m"):
                ecart = abs(lg - float(dims["longueur_m"])) / float(dims["longueur_m"])
                maxi += 3
                if ecart <= 0.15:
                    score += 3
                    pour.append(f"longueur ≈ {dims['longueur_m']} m")
                elif ecart > 0.35:
                    score -= 4
                    contre.append(f"longueur {lg:g} m vs {dims['longueur_m']} m")
            for nr, v in (ratios or {}).items():
                if nr in sil:
                    try:
                        e = abs(float(v) - float(sil[nr]))
                    except (TypeError, ValueError):
                        continue
                    maxi += 1.5
                    if e <= 0.06:
                        score += 1.5
                        pour.append(f"proportions : {nr} ≈ {sil[nr]}")
                    elif e > 0.15:
                        score -= 2
                        contre.append(f"proportions : {nr} {v} vs {sil[nr]}")
            us = trouves.get(r["fiche"], [])
            if us:
                score += 12
                maxi += 12
                pour.insert(0, "identifiant/nom connu : " + ", ".join(f"{u['identifiant']} {u['nom']}".strip() for u in us))
            res.append({"fiche": r["fiche"], "nom": r["nom"], "groupe": r["groupe"], "categorie": r["categorie"],
                        "statut": r["statut"], "score": round(score, 1), "compares": round(maxi, 1), "pour": pour,
                        "contre": contre, "exemplaires": us})
        res.sort(key=lambda x: (x["score"], x["compares"]), reverse=True)
        if res:
            m = res[0]["score"]
            ex = [math.exp((x["score"] - m) / 3) for x in res]
            s = sum(ex)
            for x, e in zip(res, ex):
                x["confiance_%"] = round(100 * e / s)
        return res


def _vals(v) -> set[str]:
    if isinstance(v, list):
        return {norm(x) for x in v if str(x).strip()}
    return {norm(x) for x in re.split(r"[;|]", str(v)) if x.strip()} if v not in (None, "") else set()


INCONNU = {"", "inconnu", "inconnue", "?", "non visible", "non visibles", "illisible", "indetermine"}


# ── mesures (trigonométrie), valables pour n'importe quel objet ──────────────────────────────────────────────────────
ALIAS = {"proue_x": "debut_x", "poupe_x": "fin_x", "gauche_x": "debut_x", "droite_x": "fin_x",
         "flottaison_y": "base_y", "sol_y": "base_y", "bas_y": "base_y", "haut_y": "sommet_y"}


def mesurer(points: dict, angle_vue_deg: float = 0, distance_m: float = 0, focale_mm: float = 0,
            capteur_mm: float = 0, largeur_image_px: float = 0, longueur_connue_m: float = 0) -> dict:
    """points en pixels : debut_x, fin_x (extrémités de l'objet dans sa longueur ; proue_x/poupe_x acceptés),
    base_y (bas / flottaison / sol), sommet_y (point le plus haut), et <élément>_x / <élément>_y pour la position
    d'éléments repères. angle_vue_deg : 0 = vu exactement de côté ; la longueur apparente vaut L·cos(angle)."""
    p = {ALIAS.get(k, k): float(v) for k, v in points.items() if v not in (None, "")}
    if "debut_x" not in p or "fin_x" not in p:
        raise ValueError("il faut au moins debut_x et fin_x (pixels des deux extrémités)")
    lg_px = abs(p["fin_x"] - p["debut_x"])
    if lg_px < 5:
        raise ValueError("extrémités trop proches : objet vu de face ? prends une vue de côté ou de trois-quarts")
    cosa = math.cos(math.radians(min(abs(angle_vue_deg), 80)))
    lg_vraie = lg_px / cosa
    sens = 1 if p["fin_x"] > p["debut_x"] else -1
    ratios = {}
    if "base_y" in p and "sommet_y" in p:
        ratios["hauteur_sur_longueur"] = round(abs(p["base_y"] - p["sommet_y"]) / lg_vraie, 3)
    for k, v in p.items():
        if k.endswith("_x") and k not in ("debut_x", "fin_x"):
            ratios[f"position_{k[:-2]}"] = round(sens * (v - p["debut_x"]) / lg_px, 3)
        if k.endswith("_y") and k not in ("base_y", "sommet_y") and "base_y" in p:
            ratios[f"hauteur_{k[:-2]}_sur_longueur"] = round(abs(p["base_y"] - v) / lg_vraie, 3)
    out = {"longueur_apparente_px": round(lg_px), "longueur_redressee_px": round(lg_vraie), "ratios": ratios,
           "note": "positions : 0 = début, 1 = fin ; ratios indépendants de la distance (comparables aux fiches)"}
    if longueur_connue_m:
        out["metres_par_px"] = round(longueur_connue_m / lg_vraie, 5)
    if distance_m and focale_mm and capteur_mm and largeur_image_px:
        L = lg_px * (capteur_mm / largeur_image_px) * distance_m / focale_mm / cosa     # sténopé
        out["longueur_estimee_m"] = round(L, 3)
        if "hauteur_sur_longueur" in ratios:
            out["hauteur_estimee_m"] = round(ratios["hauteur_sur_longueur"] * L, 3)
    return out
