"""« Spécialistes » de Qwen3.8-Flash-Next : l'équivalent des adaptateurs LoRA, sans toucher aux poids (02/12/2026).

Un spécialiste = un domaine (garmin, …) avec :
  - un PACK figé (pack-vN.md) : méthode + pièges + exemples validés, placé à une position FIXE en fin du bloc
    système → même préfixe d'une conversation à l'autre, repris du cache de Halogen au lieu d'être relu ;
  - une BASE D'EXEMPLES (cartes.jsonl + vecteurs.npy) : les 3-4 cartes les plus proches de la demande sont
    jointes juste avant le dernier message (petites, recalculées à chaque tour comme les skills ⚡).
Les packs et cartes sont fabriqués par Qwen la nuit (fabriquer.py) ; ici, seulement la lecture.

Registre : ~/data/specialistes/registre.json
  {"garmin": {"nom": "...", "declencheur": "<regex>", "actif": true, "pack": "pack-v1.md", "exemples": true}}
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("specialistes")

RACINE = Path("/home/user/data/specialistes")
REGISTRE = RACINE / "registre.json"
OLLAMA_EMBED = "http://127.0.0.1:11434/api/embed"
MODELE_EMBED = "qwen3-embedding:0.6b"
K_EXEMPLES = 4
MAX_CARACTERES_EXEMPLES = 14_000     # ≈ 4k jetons recalculés par tour, au plus
SEUIL_SIMILARITE = 0.35

_lock = threading.Lock()
_cache: dict = {}                     # chemin → (mtime, contenu)


def _lire(chemin: Path, charger):
    try:
        mt = chemin.stat().st_mtime
    except OSError:
        return None
    with _lock:
        c = _cache.get(chemin)
        if c and c[0] == mt:
            return c[1]
    try:
        val = charger(chemin)
    except Exception:  # noqa: BLE001
        log.exception("Spécialistes : lecture impossible de %s", chemin)
        return None
    with _lock:
        _cache[chemin] = (mt, val)
    return val


def registre() -> dict:
    return _lire(REGISTRE, lambda p: json.loads(p.read_text())) or {}


def _texte(c) -> str:
    if isinstance(c, list):
        return " ".join(p.get("text") or "" for p in c if isinstance(p, dict))
    return c if isinstance(c, str) else ""


def _textes_user(messages: list[dict]) -> list[str]:
    out = []
    for m in messages:
        if m.get("role") == "user":
            t = _texte(m.get("content"))
            if t and not t.lstrip().startswith("### Task:"):
                out.append(t)
    return out


def est_annexe(messages: list[dict]) -> bool:
    """Requêtes annexes d'Open WebUI (titre, étiquettes, suites…) : jamais de pack."""
    users = [m for m in messages if m.get("role") == "user"]
    return bool(users) and _texte(users[-1].get("content")).lstrip().startswith("### Task:")


def actifs(messages: list[dict]) -> list[str]:
    """Domaines dont le déclencheur apparaît dans N'IMPORTE QUEL message de l'utilisateur de la conversation :
    une fois entré, le spécialiste reste (sinon le pack changerait de place et tout serait relu)."""
    if est_annexe(messages):
        return []
    textes = _textes_user(messages)
    out = []
    for nom, s in sorted(registre().items()):
        if not s.get("actif") or not s.get("pack") or not s.get("declencheur"):
            continue
        try:
            if any(re.search(s["declencheur"], t, re.IGNORECASE) for t in textes):
                out.append(nom)
        except re.error:
            log.warning("Spécialiste %s : déclencheur invalide", nom)
    return out


def pack(nom: str, fichier: str | None = None) -> str | None:
    """Texte EXACT du pack (octet pour octet identique d'un appel à l'autre : c'est ce qui le garde en cache)."""
    s = registre().get(nom) or {}
    f = fichier or s.get("pack")
    if not f:
        return None
    return _lire(RACINE / nom / f, lambda p: p.read_text())


def _cartes(nom: str):
    d = RACINE / nom
    cartes = _lire(d / "cartes.jsonl", lambda p: [json.loads(l) for l in p.read_text().splitlines() if l.strip()])
    try:
        import numpy as np
        vec = _lire(d / "vecteurs.npy", lambda p: np.load(p))
    except ImportError:
        vec = None
    if not cartes or vec is None or len(vec) != len(cartes):
        return None, None
    return cartes, vec


def embed(textes: list[str], timeout: float = 8.0) -> list[list[float]]:
    req = urllib.request.Request(OLLAMA_EMBED, data=json.dumps({"model": MODELE_EMBED, "input": textes}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["embeddings"]


def exemples_proches(nom: str, question: str, k: int = K_EXEMPLES, exclure_sources: tuple = ()) -> list[dict]:
    """Les k cartes les plus proches de la question (hors cartes déjà dans le pack). Jamais bloquant : [] si
    Ollama ne répond pas."""
    cartes, vec = _cartes(nom)
    if not cartes or not question.strip():
        return []
    try:
        import numpy as np
        t0 = time.time()
        q = np.asarray(embed([question[-4000:]])[0], dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        sims = vec @ q
        ordre = np.argsort(-sims)
    except Exception as e:  # noqa: BLE001
        log.warning("Spécialiste %s : recherche d'exemples impossible (%s)", nom, e)
        return []
    out, taille = [], 0
    for i in ordre:
        c = cartes[int(i)]
        if float(sims[i]) < SEUIL_SIMILARITE or len(out) >= k:
            break
        if c.get("dans_pack") or any(str(c.get("source", "")).startswith(x) for x in exclure_sources):
            continue
        t = len(c.get("contenu", ""))
        if taille + t > MAX_CARACTERES_EXEMPLES:
            continue
        out.append({**c, "similarite": round(float(sims[i]), 3)})
        taille += t
    log.info("Spécialiste %s : %d exemples proches en %.0f ms", nom, len(out), (time.time() - t0) * 1000)
    return out


def bloc_pack(nom: str) -> str | None:
    p = pack(nom)
    if not p:
        return None
    s = registre().get(nom) or {}
    return (f"[Spécialiste « {s.get('nom', nom)} » — savoir-faire de référence pour ce domaine, tiré de travaux "
            f"vérifiés. Applique-le quand la demande en relève ; ne le mentionne pas à l'utilisateur.]\n{p}")


def bloc_exemples(nom: str, question: str) -> str | None:
    ex = exemples_proches(nom, question)
    if not ex:
        return None
    parties = [f"[Exemples résolus et vérifiés les plus proches de cette demande (spécialiste {nom}) : inspire-toi de "
               f"leur méthode, sans les recopier aveuglément ni les mentionner.]"]
    for c in ex:
        parties.append(f"### {c.get('titre', '')}\nQuand : {c.get('quand', '')}\n{c.get('contenu', '')}")
    return "\n\n".join(parties)


def derniere_question(messages: list[dict]) -> str:
    t = _textes_user(messages)
    return t[-1] if t else ""


if __name__ == "__main__":   # petit contrôle : python3 specialistes.py "texte"
    import sys
    logging.basicConfig(level=logging.INFO)
    msgs = [{"role": "user", "content": " ".join(sys.argv[1:]) or "fais une appli garmin"}]
    print("actifs :", actifs(msgs))
    for n in actifs(msgs):
        print(n, "pack :", len(pack(n) or ""), "caractères")
        print((bloc_exemples(n, msgs[0]["content"]) or "(aucun exemple)")[:1500])
