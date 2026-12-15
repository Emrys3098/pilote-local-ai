#!/usr/bin/env python3
"""Fabrication d'un spécialiste PAR QWEN (la nuit, dans le créneau 🕘 Travaux) — 02/12/2026.

  python3 fabriquer.py cartes garmin      # Qwen lit chaque source et en tire des cartes (reprenable)
  python3 fabriquer.py pack garmin        # assemble pack-vN.md (candidat) + vecteurs d'embedding
  python3 fabriquer.py tout garmin        # les deux
  python3 fabriquer.py activer garmin [pack-vN.md]   # le candidat devient le pack servi aux conversations
  python3 fabriquer.py etat garmin

Sources : ~/data/specialistes/<nom>/sources.json  [{id, chemin, enonce?, priorite, pack: bool}]
  pack=false : la carte ne va QUE dans la base d'exemples (ex. solutions du banc → pas de fuite dans la mesure).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import specialistes as S  # noqa: E402

HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
MODELE = "halogen-qwen3.8-flash-next"
MAX_SOURCE_CAR = 48_000
PACK_MAX_CAR = 90_000          # ≈ 25-28k jetons
EXT_CODE = (".mc", ".xml", ".jungle", ".json")
NTFY = Path("/home/user/scripts/ai_orchestrator/notif_admin.sh")

SCHEMA = {"type": "object", "properties": {"cartes": {"type": "array", "items": {
    "type": "object", "properties": {
        "titre": {"type": "string"}, "quand": {"type": "string"}, "explication": {"type": "string"},
        "langage": {"type": "string"}, "code": {"type": "string"}, "pieges": {"type": "string"}},
    "required": ["titre", "quand", "explication", "langage", "code", "pieges"]}}}, "required": ["cartes"]}

CONSIGNE = """Tu fabriques le « spécialiste {domaine} » : un recueil de savoir-faire VÉRIFIÉ qui sera relu par toi-même
dans de futures conversations pour écrire du code juste du premier coup. Voici une source de code qui COMPILE et
FONCTIONNE ({origine}).{enonce}

Tire-en 1 à 4 CARTES, chacune sur une technique réutilisable que cette source montre bien (pas un résumé du projet) :
- titre : la technique, en quelques mots (ex. « Recevoir le GPS en continu et afficher la vitesse »)
- quand : la situation où s'en servir, avec les mots qu'emploierait quelqu'un qui la demande
- explication : 1 à 3 phrases
- langage : monkeyc ou xml
- code : l'extrait de code EXACT de la source qui réalise la technique, recopié tel quel, 20 à 70 lignes (fonctions
  complètes, avec leurs déclarations utiles) — OBLIGATOIRE, c'est la partie la plus précieuse de la carte
- pieges : ce qui casserait si on s'y prenait autrement (seulement ce que le code montre vraiment ; n'invente aucune
  API)
Ne garde que ce qui est utile et non trivial. Français pour le texte, code inchangé.

SOURCE :
{source}"""


def _dossier(nom: str) -> Path:
    return S.RACINE / nom


def _ntfy(msg: str) -> None:
    try:
        subprocess.run([str(NTFY), msg], timeout=30, check=False)
    except Exception:  # noqa: BLE001
        pass


def _dans_creneau() -> bool:
    try:
        sys.path.insert(0, "/home/user/scripts/travaux")
        import travaux as T
        return T.dans_creneau(cle="specialistes")
    except Exception:  # noqa: BLE001
        return True


def _lire_source(chemin: Path) -> list[str]:
    """Fichiers de code de la source, découpés en morceaux ≤ MAX_SOURCE_CAR."""
    fichiers = sorted(p for p in chemin.rglob("*") if p.is_file() and p.suffix in EXT_CODE
                      and not any(x in p.parts for x in ("bin", "captures", ".pilote", "gen", "mir")))
    morceaux, cur = [], ""
    for p in fichiers:
        try:
            t = p.read_text(errors="replace")
        except OSError:
            continue
        bloc = f"\n===== {p.relative_to(chemin)} =====\n{t[:MAX_SOURCE_CAR]}"
        if cur and len(cur) + len(bloc) > MAX_SOURCE_CAR:
            morceaux.append(cur)
            cur = ""
        cur += bloc
    if cur:
        morceaux.append(cur)
    return morceaux


def _qwen(prompt: str) -> list[dict]:
    payload = {"model": MODELE, "messages": [{"role": "user", "content": prompt}], "max_tokens": 12000,
               "reasoning_effort": "medium", "prompt_cache_policy": "no_store",
               "response_format": {"type": "json_schema", "json_schema": {"name": "cartes", "schema": SCHEMA}}}
    for essai in range(4):
        try:
            req = urllib.request.Request(HALOGEN, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=1800) as r:
                txt = json.loads(r.read())["choices"][0]["message"]["content"]
            return [_assembler(c) for c in json.loads(txt).get("cartes", [])]
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠️ essai {essai + 1} : {e}", flush=True)
            time.sleep(90)    # Halogen en pause (création, DeepSeek…) : on attend
    return []


def _assembler(c: dict) -> dict:
    code = (c.get("code") or "").strip("\n")
    contenu = c.get("explication", "").strip()
    if code:
        contenu += f"\n```{c.get('langage') or 'monkeyc'}\n{code}\n```"
    if (c.get("pieges") or "").strip():
        contenu += "\nPièges : " + c["pieges"].strip()
    return {"titre": c.get("titre", ""), "quand": c.get("quand", ""), "contenu": contenu}


def cartes(nom: str) -> tuple[int, bool]:
    d = _dossier(nom)
    sources = json.loads((d / "sources.json").read_text())
    brut = d / "cartes-brutes.jsonl"
    faits = set()
    if brut.exists():
        faits = {json.loads(l)["morceau"] for l in brut.read_text().splitlines() if l.strip()}
    n_nouv, t0 = 0, time.time()
    for src in sorted(sources, key=lambda s: s.get("priorite", 9)):
        morceaux = _lire_source(Path(src["chemin"]))
        enonce = ""
        if src.get("enonce") and Path(src["enonce"]).exists():
            enonce = "\n\nÉnoncé que cette source réalise :\n" + Path(src["enonce"]).read_text()[:6000]
        for i, m in enumerate(morceaux):
            cle = f"{src['id']}#{i}"
            if cle in faits:
                continue
            if not _dans_creneau():
                print("Fin du créneau : arrêt (reprise au prochain créneau).", flush=True)
                return n_nouv, False
            print(f"→ {cle} ({len(m)} car.)", flush=True)
            t = time.time()
            res = _qwen(CONSIGNE.format(domaine=nom, origine=src.get("origine", src["id"]), enonce=enonce, source=m))
            with brut.open("a") as f:
                f.write(json.dumps({"morceau": cle, "source": src["id"], "priorite": src.get("priorite", 9),
                                    "pack": src.get("pack", True), "cartes": res, "duree_s": round(time.time() - t)},
                                   ensure_ascii=False) + "\n")
            n_nouv += len(res)
            print(f"  {len(res)} cartes en {time.time() - t:.0f} s", flush=True)
    print(f"Cartes : {n_nouv} nouvelles en {(time.time() - t0) / 60:.0f} min", flush=True)
    return n_nouv, True


def _pieges(nom: str) -> str:
    if nom != "garmin":
        return ""
    p = json.loads(Path("/home/user/scripts/atelier_code/garmin_pieges.json").read_text()).get("pieges", [])
    lignes = [f"- {x['titre']} — ✗ {x.get('mauvais', '')} → ✓ {x.get('correct', '')}" for x in p]
    return "## Pièges déjà rencontrés (ne jamais les refaire)\n" + "\n".join(lignes)


def _erreurs_auto(nom: str, maxi: int = 45) -> str:
    """Erreurs de compilation que Qwen a VRAIMENT faites pendant l'auto-entraînement, avec la correction validée
    par le compilateur ; les plus fréquentes d'abord."""
    j = S.RACINE / nom / "auto" / "journal.jsonl"
    if not j.exists():
        return ""
    compte: dict[str, list] = {}
    for l in j.read_text().splitlines():
        r = json.loads(l)
        for c in r.get("corrections") or []:
            cle = re.sub(r"'[^']*'|\d+", "_", c.get("erreur", ""))[:90]
            if len(c.get("correct", "")) > 400 or not c.get("mauvais"):
                continue
            compte.setdefault(cle, []).append(c)
    top = sorted(compte.values(), key=len, reverse=True)[:maxi]
    if not top:
        return ""
    lignes = [f"- {v[0]['erreur'][:140]} — ✗ `{v[0]['mauvais'][:160]}` → ✓ {v[0]['correct'][:300]}" for v in top]
    return "\n## Erreurs que tu as déjà faites (vérifiées au compilateur)\n" + "\n".join(lignes) + "\n"


def pack(nom: str) -> Path:
    import numpy as np
    d = _dossier(nom)
    lignes = [json.loads(l) for l in (d / "cartes-brutes.jsonl").read_text().splitlines() if l.strip()]
    toutes = []
    for l in lignes:
        for j, c in enumerate(l["cartes"]):
            if len(c.get("contenu", "")) < 80:
                continue
            toutes.append({"id": f"{l['morceau']}/{j}", "source": l["source"], "priorite": l["priorite"],
                           "pack_ok": l["pack"], **c})
    # Pack : pièges + cartes autorisées, par priorité puis en alternant les sources (diversité), sous le budget.
    texte = [f"# Spécialiste {nom}\n", _pieges(nom), _erreurs_auto(nom), "\n## Techniques vérifiées\n"]
    taille = sum(len(t) for t in texte)
    par_source: dict[str, list] = {}
    for c in toutes:
        if c["pack_ok"]:
            par_source.setdefault(c["source"], []).append(c)
    ordre = sorted(par_source, key=lambda s: (par_source[s][0]["priorite"], s))
    choisies, tour = set(), 0
    while True:
        ajout = False
        for s in ordre:
            if tour < len(par_source[s]):
                c = par_source[s][tour]
                bloc = f"\n### {c['titre']}\nQuand : {c['quand']}\n{c['contenu']}\n"
                if taille + len(bloc) <= PACK_MAX_CAR:
                    texte.append(bloc)
                    taille += len(bloc)
                    choisies.add(c["id"])
                ajout = True
        tour += 1
        if not ajout:
            break
    versions = sorted(int(p.stem.split("-v")[1]) for p in d.glob("pack-v*.md"))
    v = (versions[-1] + 1) if versions else 1
    fpack = d / f"pack-v{v}.md"
    fpack.write_text("".join(texte))
    # Base d'exemples : toutes les cartes, avec leurs vecteurs.
    for c in toutes:
        c["dans_pack"] = c["id"] in choisies
    vecs = []
    for i in range(0, len(toutes), 16):
        lot = toutes[i:i + 16]
        vecs += S.embed([f"{c['titre']}\n{c['quand']}\n{c['contenu'][:1500]}" for c in lot], timeout=300)
    v_np = np.asarray(vecs, dtype=np.float32)
    v_np /= np.linalg.norm(v_np, axis=1, keepdims=True).clip(min=1e-9)
    np.save(d / "vecteurs.npy.tmp.npy", v_np)
    (d / "cartes.jsonl.tmp").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in toutes))
    (d / "vecteurs.npy.tmp.npy").replace(d / "vecteurs.npy")
    (d / "cartes.jsonl.tmp").replace(d / "cartes.jsonl")
    reg = json.loads(S.REGISTRE.read_text())
    reg[nom]["pack_candidat"] = fpack.name
    S.REGISTRE.write_text(json.dumps(reg, ensure_ascii=False, indent=1))
    print(f"{fpack.name} : {taille} caractères, {len(choisies)} cartes dans le pack, {len(toutes)} dans la base",
          flush=True)
    return fpack


def activer(nom: str, fichier: str | None = None) -> None:
    reg = json.loads(S.REGISTRE.read_text())
    f = fichier or reg[nom].get("pack_candidat")
    assert f and (S.RACINE / nom / f).exists(), f"pack introuvable : {f}"
    reg[nom]["pack"], reg[nom]["actif"] = f, True
    S.REGISTRE.write_text(json.dumps(reg, ensure_ascii=False, indent=1))
    print(f"Spécialiste {nom} : {f} servi aux conversations.")


def etat(nom: str) -> None:
    d = _dossier(nom)
    reg = S.registre().get(nom, {})
    brut = d / "cartes-brutes.jsonl"
    lignes = [json.loads(l) for l in brut.read_text().splitlines() if l.strip()] if brut.exists() else []
    srcs = json.loads((d / "sources.json").read_text())
    print(json.dumps({"registre": reg, "sources": len(srcs), "morceaux_faits": len(lignes),
                      "cartes": sum(len(l["cartes"]) for l in lignes),
                      "duree_min": round(sum(l.get("duree_s", 0) for l in lignes) / 60)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    action, nom = sys.argv[1], sys.argv[2]
    complet = True
    if action in ("cartes", "tout"):
        n, complet = cartes(nom)
    if action == "pack" or (action == "tout" and complet):
        f = pack(nom)
        if action == "tout":
            _ntfy(f"🧠 Spécialiste {nom} : Qwen a fabriqué {f.name} (candidat, pas encore servi). "
                  f"Prochaine étape : mesure au banc Garmin.")
    if action == "activer":
        activer(nom, sys.argv[3] if len(sys.argv) > 3 else None)
    if action == "etat":
        etat(nom)
