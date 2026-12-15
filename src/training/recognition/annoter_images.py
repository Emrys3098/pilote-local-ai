"""Annotation des images de référence par Qwen (vision de Halogen) en suivant LA GRILLE du domaine et les consignes
de l'admin. Usage (via taches.lancer) : annoter_images.py <tid> <domaine> <fiche|*> <par_fiche>
Ne prend que des images pas encore annotées ; s'efface dès que quelqu'un utilise l'IA (reprend ensuite).
Les annotations servent ensuite à consolider les fiches (reco_consolider) : ce que Qwen « retient » de chaque fiche.
"""
from __future__ import annotations

import base64
import io
import json
import re
import sys
import time

import urllib.request
from PIL import Image, ImageOps

import base as B
import taches as TA

HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
MODELE = "halogen-qwen3.8-flash-next"
ANGLES = ["côté gauche", "côté droit", "trois-quarts avant", "trois-quarts arrière", "face (avant)", "arrière",
          "dessus", "dessous", "détail partiel"]
CONDITIONS = ["jour net", "flou", "noir et blanc", "infrarouge / thermique", "nuit", "brume / pluie", "lointain", "partiel"]


def consigne_annotation(D: B.Domaine, fiche_nom: str = "") -> str:
    g = D.grille()
    lignes = [f"Tu annotes une photo de référence pour une base de reconnaissance — domaine « {D.nom} » : "
              f"{g.get('description') or 'non décrit'}. "
              "Observe UNIQUEMENT ce qui est visible ; si un critère n'est pas visible, réponds \"inconnu\". "
              "N'invente rien d'après ce que tu sais de l'objet." + (f" (Fiche annoncée : {fiche_nom}.)" if fiche_nom else "")]
    if g.get("methode"):
        lignes += ["", "Méthode de l'admin pour ce domaine :", g["methode"]]
    lignes += [
              "", "Critères à remplir (id : question [valeurs permises]) :"]
    for c in g["criteres"]:
        v = f" [{' | '.join(c['valeurs'])}]" if c.get("valeurs") else ""
        multi = " (plusieurs valeurs possibles : liste)" if c.get("type") == "choix_multiple" else ""
        lignes.append(f"- {c['id']} : {c.get('question') or c.get('nom', c['id'])}{v}{multi}" + (f" — consigne : {c['consigne']}" if c.get("consigne") else ""))
    if g["consignes"]:
        lignes += ["", "Consignes de l'expert :"] + [f"- {c['texte']}" for c in g["consignes"]]
    lignes += ["", "Ajoute \"pertinente\" : \"oui\" si la photo montre vraiment l'objet de la fiche (au moins en partie, comme "
               "sujet principal), \"non\" sinon (autre objet, autre sujet, document, dessin hors sujet…).",
               f"Ajoute aussi \"angle\" parmi {ANGLES} et \"conditions\" (liste) parmi {CONDITIONS}.",
               "Réponds par UN SEUL objet JSON {id: valeur}, sans texte autour."]
    return "\n".join(lignes)


def _image_b64(chemin: str) -> str:
    im = ImageOps.exif_transpose(Image.open(chemin)).convert("RGB")
    im.thumbnail((1280, 1280))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return base64.b64encode(b.getvalue()).decode()


def annoter_une(D: B.Domaine, chemin: str, fiche_nom: str = "") -> dict:
    corps = {"model": MODELE, "max_tokens": 1500, "temperature": 0.2,
             "messages": [{"role": "user", "content": [
                 {"type": "text", "text": consigne_annotation(D, fiche_nom)},
                 {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _image_b64(chemin)}}]}]}
    req = urllib.request.Request(HALOGEN, data=json.dumps(corps).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        txt = json.load(r)["choices"][0]["message"]["content"] or ""
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S)
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise ValueError("pas de JSON dans la réponse")
    a = json.loads(m.group(0))
    for k0, v0 in list(a.items()):                               # cohérence : « X_present » = non → rien à décrire de X
        if k0.endswith("_present") and B.norm(v0) == "non":
            pre = k0[:-len("present")]
            for k in list(a):
                if k.startswith(pre) and k != k0:
                    a[k] = "inconnu"
    return a


def main(tid: str, domaine: str, fiche: str, par_fiche: int) -> None:
    D = B.Domaine(domaine)
    with D.db() as c:
        fs = [r[0] for r in c.execute("select distinct fiche from images")] if fiche == "*" else [B.cle(fiche)]
        a_faire = []
        for k in fs:
            a_faire += [(r[0], r[1], k) for r in c.execute(
                "select id, chemin from images where fiche=? and annote_par='' order by random() limit ?", (k, par_fiche))]
        noms = {r[0]: r[1] for r in c.execute("select fiche, nom from fiches")}
    total = len(a_faire)
    TA.ecrire(tid, type="annotation", domaine=D.nom, etat="en cours", total=total, avance=0, message=f"{total} images à annoter")
    n = err = 0
    t0 = time.time()
    while a_faire:
        occ = TA.ia_occupee()
        if occ:
            TA.ecrire(tid, etat="pause", message="en pause : " + ", ".join(occ)[:200])
            time.sleep(60)
            continue
        iid, chemin, k = a_faire.pop(0)
        try:
            a = annoter_une(D, chemin, noms.get(k, k))
            angle = a.pop("angle", "")
            cond = a.pop("conditions", "")
            exclue = 1 if B.norm(a.get("pertinente", "oui")).startswith("non") else 0
            with D.db() as c:
                c.execute("update images set annotations=?, annote_par='Qwen (auto)', angle=coalesce(nullif(angle,''),?), "
                          "conditions=coalesce(nullif(conditions,''),?), exclue=? where id=?",
                          (json.dumps(a, ensure_ascii=False), str(angle), json.dumps(cond, ensure_ascii=False), exclue, iid))
            n += 1
        except Exception:  # noqa: BLE001
            err += 1
        par_img = (time.time() - t0) / max(1, n + err)
        TA.ecrire(tid, avance=n + err, message=f"{n} annotées, {err} échecs, ≈ {par_img:.0f} s/image")
    TA.ecrire(tid, etat="terminée", message=f"{n} images annotées, {err} échecs")


if __name__ == "__main__":
    tid = sys.argv[1]
    try:
        main(tid, sys.argv[2], sys.argv[3], int(sys.argv[4]))
    except Exception as e:  # noqa: BLE001
        TA.ecrire(tid, etat="erreur", message=str(e)[:300])
