"""👥 Activité de l'IA (17/11/2026) — qui utilise l'IA en ce moment, pour quel projet, à quelle étape, et ce qui attend.

Réservé à l'administrateur (pastille permanente + panneau dans Open WebUI, voir occupation_ui.js).
Rien n'est inventé : chaque ligne vient d'une source réelle, lue en lecture seule.
  - Chat : requêtes en cours dans l'orchestrateur (compte vérifié par le jeton d'Open WebUI) + tours d'outils
    suivis par le gardien (gardien.json, actifs si dernier appel < 15 min, comme gardien._tour_en_cours).
  - Pilote : ~/workspace/projets/*/.pilote/status.json + PLAN.md ; projet en train de tourner = témoin
    ~/scripts/pilote/qwen_actif.json, sinon celui que la boucle du runner choisit (le plus ancien « mis_a_jour »).
    Auteur : pilote_proprietaires.json (noté par l'orchestrateur quand un chat appelle pilote_nouveau_projet/film),
    sinon le compte du chat de suivi, sinon « Pilote (sans auteur connu) ».
  - Entraînements : ~/scripts/entrainement/etat.json + file.json (ordonnanceur).
  - Création : ~/scripts/creation_mcp/pause_ia.json (Qwen en pause pendant une vidéo/retouche) + file ComfyUI.
  - Design : ~/scripts/design_mcp/actif.json.
  - Halogen : /metrics (requêtes en cours) — attrape ce qui ne passe par aucune des sources ci-dessus (Claude local…).
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import requests

import creation_acces

HOME = Path.home()
GARDIEN = Path(__file__).with_name("gardien.json")
PROPRIETAIRES = Path(__file__).with_name("pilote_proprietaires.json")
PROJETS = HOME / "workspace/projets"
QWEN_ACTIF = HOME / "scripts/pilote/qwen_actif.json"
ORDO_ETAT = HOME / "scripts/entrainement/etat.json"
ORDO_FILE = HOME / "scripts/entrainement/file.json"
PAUSE_IA = HOME / "scripts/creation_mcp/pause_ia.json"
DESIGN = HOME / "scripts/design_mcp/actif.json"
HALOGEN_METRICS = "http://127.0.0.1:8731/metrics"
COMFY_QUEUE = "http://127.0.0.1:8188/queue"

TOUR_FRAIS_S = 900          # même seuil que gardien._tour_en_cours
TEMOIN_FRAIS_S = 40 * 60    # même seuil que le worker de rendu pour qwen_actif.json
ACTIFS_PILOTE = ("planification", "en_cours")
STEP_RE = re.compile(r"^\s*- \[( |x|!)\] (E\d+)\b\s*[—:-]?\s*(.*)$", re.MULTILINE)
ETATS_GARDIEN_ATTENTE = {"relance_prevue": "relance prévue", "attente_machine": "attend la machine"}

# Requêtes de chat en cours, tenues par le middleware de l'orchestrateur : clé → {uid, nom, chat_id, debut}
_requetes: dict[int, dict] = {}
_verrou = threading.Lock()
_proprio_verrou = threading.Lock()


# ── Requêtes en cours (appelé par l'orchestrateur) ──
def debut_requete(cle: int, user: dict | None, chat_id: str | None) -> None:
    with _verrou:
        _requetes[cle] = {"uid": (user or {}).get("id"), "nom": (user or {}).get("name"), "chat_id": chat_id,
                          "debut": time.time()}


def fin_requete(cle: int) -> None:
    with _verrou:
        _requetes.pop(cle, None)


# ── Auteurs des projets Pilote ──
def noter_auteurs_pilote(messages: list, uid: str | None) -> None:
    """Un chat qui a appelé pilote_nouveau_projet / pilote_nouveau_film : le projet est à ce compte (premier noté gagne)."""
    if not uid or not messages:
        return
    noms = []
    for m in messages[-60:]:
        for tc in m.get("tool_calls") or []:
            fn = (tc.get("function") or {})
            if not re.search(r"pilote_nouveau_(projet|film)$", fn.get("name") or ""):
                continue
            try:
                args = fn.get("arguments")
                args = json.loads(args) if isinstance(args, str) else (args or {})
            except (ValueError, TypeError):
                continue
            if isinstance(args.get("nom"), str) and args["nom"].strip():
                noms.append(args["nom"].strip())
    if not noms:
        return
    with _proprio_verrou:
        reg = _lire(PROPRIETAIRES, {})
        neufs = {n: {"uid": uid, "t": round(time.time())} for n in noms if n not in reg}
        if neufs:
            reg.update(neufs)
            tmp = PROPRIETAIRES.with_suffix(".tmp")
            tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1))
            tmp.replace(PROPRIETAIRES)


# ── Outils ──
def _lire(f: Path, defaut):
    try:
        return json.loads(f.read_text() or "null") or defaut
    except (OSError, ValueError):
        return defaut


def _nom(uid: str | None) -> str:
    if not uid:
        return ""
    c = creation_acces.compte(uid)
    return (c or {}).get("name") or uid[:8]


def _outil_lisible(step: dict) -> str:
    n = (step or {}).get("name") or ""
    n = re.sub(r"^tool_|_(post|pre)$", "", n)
    if n == "call_tool":
        d = (step or {}).get("detail") or ""
        m = re.search(r'"(?:tool_name|name|tool|outil)"\s*:\s*"([^"]+)"', d)
        return f"outil {m.group(1)}" if m else "outil"
    return n.replace("_", " ") if n else ""


def _halogen() -> dict:
    try:
        t = requests.get(HALOGEN_METRICS, timeout=2).text
    except requests.RequestException:
        return {"joignable": False, "en_cours": 0, "differees": 0}
    val = lambda k: int(float(m.group(1))) if (m := re.search(rf"^llamacpp:{k}\s+([\d.]+)", t, re.M)) else 0  # noqa: E731
    return {"joignable": True, "en_cours": val("requests_processing"), "differees": val("requests_deferred")}


def _clients_directs() -> list[str]:
    """Programmes connectés à Halogen hors orchestrateur et Pilote (ss, sans droits root : nos propres processus)."""
    import os
    import subprocess
    try:
        out = subprocess.run(["ss", "-tnpH", "state", "established", "( dport = :8731 )"], capture_output=True,
                             text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    noms = []
    for pid in dict.fromkeys(re.findall(r"pid=(\d+)", out)):
        if int(pid) == os.getpid():
            continue
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="ignore").split("\0")
            cwd = os.readlink(f"/proc/{pid}/cwd")
            env = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="ignore")
        except OSError:
            continue
        if any("pilote/runner.py" in a for a in args):
            continue
        if ".claude-local" in env or any(a.endswith("claude-local") for a in args):
            noms.append("Claude local")
            continue
        script = next((Path(a).name for a in args[1:] if a.endswith((".py", ".js", ".sh", ".mjs"))), Path(args[0]).name)
        opts = " ".join(a for a in args[2:5] if a.startswith("-"))
        noms.append(f"{Path(cwd).name} : {script} {opts}".strip())
    return list(dict.fromkeys(noms))


# ── Sources ──
def _chats(bascule) -> tuple[list, list, set]:
    """(en cours, en attente, chat_ids vus). Fusion des requêtes en cours et des tours d'outils du gardien."""
    now = time.time()
    with _verrou:
        reqs = list(_requetes.values())
    gardien = _lire(GARDIEN, {}).get("chats", {})
    par_chat: dict[str, dict] = {}
    sans_chat = []
    for r in reqs:
        if r["chat_id"]:
            e = par_chat.setdefault(r["chat_id"], {"uid": r["uid"], "debut": r["debut"], "reponse": True})
            e["debut"] = min(e["debut"], r["debut"])
        else:
            sans_chat.append(r)
    for cid, c in gardien.items():
        if c.get("state") == "travaille" and now - c.get("last_call", 0) < TOUR_FRAIS_S:
            e = par_chat.setdefault(cid, {"uid": c.get("uid"), "debut": c.get("turn_start") or c.get("since") or now,
                                          "reponse": False})
            e["uid"] = e["uid"] or c.get("uid")
            e["debut"] = min(e["debut"], c.get("turn_start") or e["debut"])
    en_cours, attente = [], []
    for cid, e in par_chat.items():
        g = gardien.get(cid, {})
        steps = g.get("steps") or []
        etape = _outil_lisible(steps[-1]) if steps else ""
        n_outils = g.get("steps_total") or len(steps)
        if e["reponse"]:
            etape = ("Qwen écrit sa réponse" if not etape else f"Qwen écrit (dernier outil : {etape})")
        else:
            etape = f"entre deux outils (dernier : {etape})" if etape else "tour d'outils en cours"
        modele = "Qwen"
        if bascule is not None and getattr(bascule, "chat_id", None) == cid:
            modele = {"deepseek": "DeepSeek-R1", "gpt-oss": "GPT-OSS 120b"}.get(getattr(bascule, "vers", ""), getattr(bascule, "vers", ""))
            etape = f"réflexion profonde ({modele})"
        en_cours.append({"type": "chat", "icone": "💬", "qui": _nom(e["uid"]) or "compte non identifié",
                         "projet": creation_acces.titre_conversation(cid) or "conversation sans titre",
                         "etape": etape, "detail": f"{n_outils} action(s) d'outil dans ce tour" if n_outils else "",
                         "modele": modele, "depuis": e["debut"], "chat_id": cid})
    for r in sans_chat:
        en_cours.append({"type": "chat", "icone": "💬", "qui": r["nom"] or "compte non identifié",
                         "projet": "requête directe (sans conversation)", "etape": "Qwen répond", "detail": "",
                         "modele": "Qwen", "depuis": r["debut"]})
    for cid, c in gardien.items():
        if c.get("state") in ETATS_GARDIEN_ATTENTE and cid not in par_chat and now - (c.get("since") or 0) < 6 * 3600:
            attente.append({"type": "chat", "icone": "💬", "qui": _nom(c.get("uid")) or "compte non identifié",
                            "projet": creation_acces.titre_conversation(cid) or "conversation sans titre",
                            "raison": ETATS_GARDIEN_ATTENTE[c["state"]], "depuis": c.get("since")})
    return en_cours, attente, set(par_chat)


def _pilote() -> tuple[list, list, list]:
    """(en cours, en attente, en pause)."""
    proprio = _lire(PROPRIETAIRES, {})
    temoin = _lire(QWEN_ACTIF, {})
    temoin_projet = temoin.get("projet") if time.time() - (temoin.get("t") or 0) < TEMOIN_FRAIS_S else None
    actifs, pauses = [], []
    for f in sorted(PROJETS.glob("*/.pilote/status.json")):
        st = _lire(f, {})
        nom = f.parent.parent.name
        statut = st.get("statut")
        if statut not in ACTIFS_PILOTE and statut != "pause":
            continue
        try:
            plan = (f.parent / "PLAN.md").read_text()
        except OSError:
            plan = ""
        etapes = [(m.group(1), m.group(2), m.group(3).strip()) for m in STEP_RE.finditer(plan)]
        faites = sum(1 for s, _, _ in etapes if s == "x")
        bloquees = sum(1 for s, _, _ in etapes if s == "!")
        sid = st.get("etape")
        titre = next((t for _, i, t in etapes if i == sid), "")
        if statut == "planification":
            etape = "écrit le plan du projet"
        elif sid:
            etape = f"{sid} — {titre}".strip(" —") if titre else sid
        else:
            prochaine = next(((i, t) for s, i, t in etapes if s == " "), None)
            etape = f"prochaine : {prochaine[0]} — {prochaine[1]}" if prochaine else "—"
        p = proprio.get(nom) or {}
        qui = _nom(p.get("uid")) or _nom(st.get("suivi_uid")) or "Pilote (auteur non noté)"
        ligne = {"type": "film" if st.get("animation") else "pilote", "icone": "🎬" if st.get("animation") else "🧭",
                 "qui": qui, "projet": nom, "etape": etape,
                 "progression": {"faites": faites, "total": len(etapes), "bloquees": bloquees} if etapes else None,
                 "detail": (f"essai n° {st.get('essais', 0) + 1}" if st.get("essais") else "")
                 + (f" · profil {st['profil']}" if st.get("profil") else ""),
                 "depuis": None, "mis_a_jour": st.get("mis_a_jour", "")}
        if statut == "pause":
            va = st.get("validation_en_attente") or {}
            ligne["raison"] = (f"attend ta validation : {va.get('sujet') or va.get('cible') or va.get('sid')}"
                               if va else "mis en pause")
            pauses.append(ligne)
        else:
            actifs.append(ligne)
    if not actifs:
        return [], [], pauses
    courant = next((a for a in actifs if a["projet"] == temoin_projet), None) or min(actifs, key=lambda a: a["mis_a_jour"])
    courant["etape_live"] = bool(temoin_projet == courant["projet"])
    if temoin_projet == courant["projet"]:
        courant["depuis"] = temoin.get("t")
        courant["detail"] = ("Qwen génère" if temoin.get("quoi") == "qwen" else f"{temoin.get('quoi')} en cours") + (
            f" · {courant['detail']}" if courant["detail"] else "")
    attente = []
    for a in actifs:
        if a is not courant:
            a["raison"] = "dans la file de Pilote (étapes en alternance)"
            attente.append(a)
    return [courant], attente, pauses


def _entrainements() -> tuple[list, list]:
    etat = _lire(ORDO_ETAT, {})
    file = _lire(ORDO_FILE, [])
    en_cours, attente = [], []
    for j in file:
        if not isinstance(j, dict):
            continue
        base = {"type": "entrainement", "icone": "🏋️", "qui": "Entraînement de Qwen", "projet": j.get("id", "?")}
        if j.get("statut") == "en_cours":
            en_cours.append(base | {"etape": "en cours", "detail": f"lancé le {j.get('debut', '?')}", "depuis": None})
        elif j.get("statut") == "gele":
            attente.append(base | {"raison": "gelé : " + " ; ".join(etat.get("raisons") or ["pause"])})
        elif j.get("statut") == "en_attente":
            attente.append(base | {"raison": "en file" + (
                f" (pas autorisé maintenant : {' ; '.join(etat.get('raisons') or [])})" if not etat.get("autorise") else "")})
    return en_cours, attente


def _creation() -> tuple[list, list]:
    en_cours, attente = [], []
    p = _lire(PAUSE_IA, {})
    if p:
        uid = creation_acces.proprietaire(p.get("job", "")) if p.get("job") else None
        quoi = {"video": "vidéo", "image": "image"}.get(p.get("type"), p.get("type") or "création")
        etape = {"redemarrage_qwen": "Qwen redémarre", "attente_fin_reponse": "attend la fin d'une réponse"}.get(
            p.get("etape"), "génération en cours (Qwen en pause)")
        en_cours.append({"type": "creation", "icone": "🎨", "qui": _nom(uid) or "compte non noté",
                         "projet": f"{quoi} « {p.get('titre', '')} »".strip(), "etape": etape,
                         "detail": (p.get("modele") or "") + (
                             f" · fin estimée {time.strftime('%H:%M', time.localtime(p['fin_estimee']))}"
                             if p.get("fin_estimee") else ""),
                         "depuis": p.get("debut"), "bloque_qwen": True})
    try:
        q = requests.get(COMFY_QUEUE, timeout=2).json()
        run, pend = len(q.get("queue_running") or []), len(q.get("queue_pending") or [])
    except (requests.RequestException, ValueError):
        run = pend = 0
    if run and not p:
        en_cours.append({"type": "creation", "icone": "🎨", "qui": "Création (ComfyUI)", "projet": "génération d'image/vidéo",
                         "etape": f"{run} travail en cours", "detail": "", "depuis": None})
    if pend:
        attente.append({"type": "creation", "icone": "🎨", "qui": "Création (ComfyUI)", "projet": "générations en file",
                        "raison": f"{pend} en attente dans ComfyUI"})
    d = _lire(DESIGN, {})
    if d.get("en_cours") and time.time() - (d.get("maj") or 0) < 3 * 3600:
        en_cours.append({"type": "design", "icone": "📐", "qui": "Outil Design", "projet": f"{d['en_cours']} design(s)",
                         "etape": "en cours", "detail": "", "depuis": d.get("maj")})
    return en_cours, attente


def etat(bascule=None) -> dict:
    """Vue complète pour l'administrateur. `bascule` = vitesse.bascule_courante (réflexion profonde en cours)."""
    chats_c, chats_a, _ = _chats(bascule)
    pil_c, pil_a, pil_p = _pilote()
    ent_c, ent_a = _entrainements()
    cre_c, cre_a = _creation()
    hal = _halogen()
    en_cours = chats_c + pil_c + cre_c + ent_c
    if bascule is not None and not any(c.get("chat_id") == getattr(bascule, "chat_id", None) for c in chats_c):
        vers = {"deepseek": "DeepSeek-R1", "gpt-oss": "GPT-OSS 120b"}.get(getattr(bascule, "vers", ""), getattr(bascule, "vers", ""))
        en_cours.append({"type": "bascule", "icone": "🧠", "qui": getattr(bascule, "compte", None) or "—",
                         "projet": f"réflexion profonde ({getattr(bascule, 'origine', '')})", "etape": vers,
                         "detail": "Qwen arrêté pendant ce temps", "depuis": getattr(bascule, "t_debut", None)})
    # Halogen travaille pour quelqu'un qu'aucune source ne connaît (Claude local, banc lancé à la main…)
    attribues = sum(1 for c in chats_c if c["etape"].startswith("Qwen écrit")) + sum(
        1 for c in pil_c if c.get("etape_live")) + len(ent_c)
    if hal["en_cours"] > attribues:
        clients = _clients_directs()
        en_cours.append({"type": "direct", "icone": "🔌", "qui": "Usage direct de Qwen",
                         "projet": " · ".join(clients) if clients else "hors Open WebUI / Pilote (Claude local, banc, script…)",
                         "etape": f"{hal['en_cours'] - attribues} requête(s) traitée(s) par Halogen", "detail": "",
                         "depuis": None})
    for c in en_cours:
        c.pop("chat_id", None)
        c.pop("mis_a_jour", None)
    attente = chats_a + pil_a + cre_a + ent_a
    for a in attente + pil_p:
        a.pop("mis_a_jour", None)
    qwen_bloque = any(c.get("bloque_qwen") for c in en_cours) or bascule is not None
    if not en_cours:
        verdict, resume = "libre", "L'IA est libre"
    elif qwen_bloque:
        verdict, resume = "bloquee", "Qwen est indisponible (création ou réflexion profonde en cours)"
    else:
        qui = sorted({c["qui"] for c in en_cours})
        verdict, resume = "occupee", "IA occupée : " + ", ".join(qui)
    return {"verdict": verdict, "resume": resume, "en_cours": en_cours, "en_attente": attente, "en_pause": pil_p,
            "halogen": hal, "maj": time.time()}
