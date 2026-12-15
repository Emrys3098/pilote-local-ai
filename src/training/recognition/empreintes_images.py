"""Empreintes DINOv3 des images de référence (par lots, reprise sans rien refaire) + recherche par ressemblance.

  empreintes_images.py <tid> indexer <domaine>  → calcule les empreintes manquantes ; se met en pause dès que quelqu'un
                                             utilise l'IA ou hors créneau (même règle que la file d'indexation)
  empreintes_images.py - chercher <domaine> <image> <k> [fiche1,fiche2…]   → JSON des images les plus proches
Stockage : domaines/<domaine>/index/lot-NNNNN.npz (ids + vecteurs bf16→f16 normalisés, 2048 valeurs : CLS + moyenne des patchs).
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np

import base as B
import taches as TA

LOT = 512


def charger_index(D: B.Domaine) -> tuple[np.ndarray, np.ndarray]:
    ids, vs = [], []
    for f in sorted(D.index.glob("lot-*.npz")):
        z = np.load(f)
        ids.append(z["ids"])
        vs.append(z["v"])
    if not ids:
        return np.zeros(0, "i8"), np.zeros((0, 2048), "f2")
    return np.concatenate(ids), np.concatenate(vs)


def indexer(tid: str, domaine: str) -> None:
    import empreinte as E
    D = B.Domaine(domaine)
    ids, _ = charger_index(D)
    faits = set(ids.tolist())
    with D.db() as c:
        a_faire = [(r[0], r[1]) for r in c.execute("select id, chemin from images order by id") if r[0] not in faits]
    total = len(a_faire)
    TA.ecrire(tid, type="empreintes", domaine=D.nom, etat="en cours", total=total, avance=0, message=f"{total} images à traiter")
    n = 0
    num = len(list(D.index.glob("lot-*.npz")))
    while a_faire:
        occ = TA.ia_occupee()
        if occ:
            TA.ecrire(tid, etat="pause", message="en pause : " + ", ".join(occ)[:200])
            time.sleep(60)
            continue
        lot, a_faire = a_faire[:LOT], a_faire[LOT:]
        bons, vecs = [], []
        for i in range(0, len(lot), 32):
            sous = lot[i:i + 32]
            ok = []
            for iid, ch in sous:
                try:
                    E._prep(ch)
                    ok.append((iid, ch))
                except Exception:  # noqa: BLE001
                    pass
            if ok:
                vecs.append(E.empreintes([c for _, c in ok]))
                bons += [iid for iid, _ in ok]
        if bons:
            np.savez(D.index / f"lot-{num:05d}.npz", ids=np.array(bons, "i8"), v=np.concatenate(vecs))
            num += 1
        n += len(lot)
        TA.ecrire(tid, etat="en cours", avance=n, message=f"{n} / {total}")
    TA.ecrire(tid, etat="terminée", avance=n, message=f"{n} images indexées")


def chercher(domaine: str, image: str, k: int = 20, fiches: list[str] | None = None) -> list[dict]:
    import empreinte as E
    from PIL import Image, ImageOps
    D = B.Domaine(domaine)
    ids, vs = charger_index(D)
    if not len(ids):
        return []
    # la photo telle quelle + sa version noir et blanc (photo infrarouge / N&B) : on garde la meilleure ressemblance
    gris = str(D.dossier / ".requete_gris.png")
    ImageOps.grayscale(ImageOps.exif_transpose(Image.open(image))).convert("RGB").save(gris)
    q = E.empreintes([image, gris]).astype("f4")
    s = (vs.astype("f4") @ q.T).max(1)
    with D.db() as c:
        info = {r[0]: dict(r) for r in c.execute("select id, chemin, fiche, exemplaire, angle, conditions, source from images where exclue=0")}
    ordre = np.argsort(-s)
    out = []
    for i in ordre:
        r = info.get(int(ids[i]))
        if not r or (fiches and r["fiche"] not in fiches):
            continue
        out.append({**r, "ressemblance": round(float(s[i]), 3)})
        if len(out) >= k:
            break
    return out


if __name__ == "__main__":
    if sys.argv[2] == "indexer":
        try:
            indexer(sys.argv[1], sys.argv[3])
        except Exception as e:  # noqa: BLE001
            TA.ecrire(sys.argv[1], etat="erreur", message=str(e)[:300])
    elif sys.argv[2] == "chercher":
        fl = sys.argv[6].split(",") if len(sys.argv) > 6 and sys.argv[6] else None
        print(json.dumps(chercher(sys.argv[3], sys.argv[4], int(sys.argv[5]), fl), ensure_ascii=False))
