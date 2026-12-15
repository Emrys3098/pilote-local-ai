"""Téléchargement d'images de référence depuis Wikimedia Commons (licences libres, sans clé) pour UNE fiche d'un domaine.
Usage (via taches.lancer) : telecharger_commons.py <tid> <domaine> <fiche> <categorie> <max_images> <profondeur>
Les sous-catégories (souvent une par objet précis, ex. « D650 Aquitaine (ship, 2012) ») donnent l'exemplaire.
Images réduites à 1280 px (≈ 200-400 Ko), arrêt si la place libre passe sous la réserve.
"""
from __future__ import annotations

import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request

import base as B
import taches as TA

API = "https://commons.wikimedia.org/w/api.php"
UA = "RecoNavaleLocale/0.1 (usage personnel hors ligne ; python-urllib)"
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def api(**p) -> dict:
    p.update(format="json", formatversion="2", maxlag="5")
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(p), headers={"User-Agent": UA})
    for essai in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            if d.get("error", {}).get("code") == "maxlag":
                time.sleep(5 * (essai + 1))
                continue
            return d
        except Exception:  # noqa: BLE001
            time.sleep(5 * (essai + 1))
    raise RuntimeError("API Commons injoignable")


def membres(cat: str, type_: str):
    cont = {}
    while True:
        d = api(action="query", list="categorymembers", cmtitle=cat, cmtype=type_, cmlimit="500", **cont)
        yield from d.get("query", {}).get("categorymembers", [])
        if "continue" not in d:
            return
        cont = {"cmcontinue": d["continue"]["cmcontinue"]}


def chercher_categories(requete: str, n: int = 10) -> list[dict]:
    d = api(action="query", list="search", srsearch=requete, srnamespace="14", srlimit=str(n))
    out = []
    for x in d.get("query", {}).get("search", []):
        ci = api(action="query", prop="categoryinfo", titles=x["title"]).get("query", {}).get("pages", [{}])[0]
        info = ci.get("categoryinfo", {})
        out.append({"categorie": x["title"], "fichiers": info.get("files", 0), "sous_categories": info.get("subcats", 0)})
    return out


def main(tid: str, domaine: str, fiche: str, categorie: str, maxi: int, profondeur: int) -> None:
    D = B.Domaine(domaine)
    if not categorie.startswith("Category:"):
        categorie = "Category:" + categorie
    k = B.cle(fiche)
    dossier = D.images / k
    dossier.mkdir(parents=True, exist_ok=True)
    TA.ecrire(tid, etat="en cours", message="liste des fichiers…", domaine=D.nom, fiche=k, categorie=categorie)
    vus, fichiers, file_cat = set(), [], [(categorie, 0, "")]
    while file_cat and len(fichiers) < maxi * 2:
        cat, prof, unite = file_cat.pop(0)
        if cat in vus:
            continue
        vus.add(cat)
        for m in membres(cat, "file"):
            fichiers.append((m["title"], unite))
        if prof < profondeur:
            for s in membres(cat, "subcat"):
                nom = s["title"].split(":", 1)[1]
                file_cat.append((s["title"], prof + 1, unite or (nom if re.search(r"\d|\(ship", nom) else "")))
    deja = {r[0] for r in D.db().execute("select source from images where fiche=?", (k,))}
    fichiers = [f for f in dict.fromkeys(fichiers) if "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(f[0].replace(" ", "_")) not in deja]
    TA.ecrire(tid, total=min(maxi, len(fichiers)), avance=0, message=f"{len(fichiers)} fichiers trouvés")
    n = 0
    for i in range(0, len(fichiers), 40):
        if n >= maxi:
            break
        lot = fichiers[i:i + 40]
        unites = dict(lot)
        d = api(action="query", titles="|".join(t for t, _ in lot), prop="imageinfo",
                iiprop="url|mime|extmetadata|size", iiurlwidth="1280")
        for pg in d.get("query", {}).get("pages", []):
            if n >= maxi:
                break
            ii = (pg.get("imageinfo") or [{}])[0]
            if ii.get("mime") not in EXT or min(ii.get("width", 0), ii.get("height", 0)) < 300:
                continue
            if B.place_libre_go(D.dossier) < B.RESERVE_GO:
                TA.ecrire(tid, etat="arrêtée", message=f"place libre < {B.RESERVE_GO:.0f} Go : arrêt (images gardées)")
                return
            url = ii.get("thumburl") or ii.get("url")
            meta = ii.get("extmetadata") or {}
            auteur = re.sub(r"<[^>]+>", "", html.unescape((meta.get("Artist") or {}).get("value", "")))[:200]
            licence = (meta.get("LicenseShortName") or {}).get("value", "")
            nom = B.cle(pg["title"].split(":", 1)[1].rsplit(".", 1)[0])[:80] + EXT[ii["mime"]]
            chemin = dossier / nom
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r:
                    chemin.write_bytes(r.read())
            except Exception:  # noqa: BLE001
                continue
            source = "https://commons.wikimedia.org/wiki/" + urllib.parse.quote(pg["title"].replace(" ", "_"))
            unite = unites.get(pg["title"], "")
            with D.db() as c:
                c.execute("insert or ignore into images (chemin, fiche, exemplaire, angle, conditions, source, licence, auteur,"
                          " annotations, annote_par, ajoute) values (?,?,?,?,?,?,?,?,?,?,?)",
                          (str(chemin), k, unite, "", "", source, licence, auteur, "{}", "", B.maintenant()))
            n += 1
            if n % 10 == 0:
                TA.ecrire(tid, avance=n, message=f"{n} images")
            time.sleep(0.3)                                      # politesse envers Commons
    TA.ecrire(tid, etat="terminée", avance=n, message=f"{n} images ajoutées à {D.nom}/{k}")


if __name__ == "__main__":
    tid = sys.argv[1]
    try:
        main(tid, sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), int(sys.argv[6]))
    except Exception as e:  # noqa: BLE001
        TA.ecrire(tid, etat="erreur", message=str(e)[:300])
