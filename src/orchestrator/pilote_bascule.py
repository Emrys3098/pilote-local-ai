"""Proposer Pilote quand une conversation devient un vrai projet, et basculer dessus à la demande.

Pourquoi (07/11/2026) : VoltCalc mené en conversation normale → 210k jetons, compactages qui ne
vident presque rien, chaque action de Qwen à 2 min. Pilote (~/scripts/pilote) mène le même travail
une étape à la fois dans un contexte neuf : quelques secondes par action.

- detecter() (appelé par gardien.on_call) marque la conversation « proposer Pilote » quand Qwen crée
  un projet ou quand le travail grossit ; l'onglet affiche alors la fenêtre (GARDIEN_JS).
- decider() enregistre Non (bouton 🧭 pour changer d'avis plus tard) ou lance basculer() :
  arrêt du travail en cours, objectif rédigé par Qwen à partir de la conversation, projet Pilote
  créé (copie du dossier de travail), nouvelle conversation de suivi où Qwen présente le projet.
Réservé à l'administrateur : les commandes de Pilote tournent sur la machine sans bac à sable.
"""
import importlib.util
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from pathlib import Path

import requests

log = logging.getLogger("gardien")

HALOGEN_URL = "http://127.0.0.1:8731/v1/chat/completions"
HALOGEN_MODEL = "halogen-qwen3.8-flash-next"
WORKSPACE = Path.home() / "workspace"
PILOTE_DIR = Path.home() / "scripts/pilote"
SEUIL_ETAPES = 25          # appels d'outils dans la conversation…
SEUIL_ECRITURES = 4        # …dont au moins autant d'écritures de fichiers
MARQUE_BASCULE = "[[PILOTE_BASCULE]]"   # renvoyée par l'outil pilote_basculer (pilote_mcp.py)
CREATION_RE = re.compile(r"(nouveau_projet|creer_projet|create_project|init_projet|projet_creer)", re.I)
ECRITURE_RE = re.compile(r"(write_file|edit_file|ecrire|remplacer|create_directory|move_file|code_ecrire)", re.I)
COPIE_IGNORE = shutil.ignore_patterns(".git", "bin", "captures", "node_modules", ".venv", "__pycache__", "target", "dist", "build")

DESCRIPTION = (
    "Pilote mène les gros projets en autonomie, une étape à la fois. Chaque étape repart d'un contexte "
    "neuf avec seulement le plan et une note de passation, donc la conversation ne grossit plus et il "
    "n'y a plus de compactage. Une étape n'est validée que si ses tests passent (et, pour une montre "
    "Garmin, si l'écran est vérifié dans le simulateur). Elle est alors enregistrée dans git ; une étape "
    "ratée est annulée puis retentée. Pilote travaille en arrière-plan, reprend seul après un "
    "redémarrage, et tu suis l'avancement dans une nouvelle conversation."
)


def _common():
    """Module common.py de Pilote, chargé sous un nom unique (pas de collision avec d'autres « common »)."""
    spec = importlib.util.spec_from_file_location("pilote_common", PILOTE_DIR / "common.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ───────────────────────── détection ─────────────────────────

def detecter(c: dict, messages: list, est_admin: bool) -> None:
    """Met à jour c["pilote"] d'après les appels d'outils de la conversation (sous le verrou du gardien)."""
    if not est_admin:
        return
    p = c.setdefault("pilote", {})
    noms = [((tc.get("function") or {}).get("name") or "") for m in messages if m.get("role") == "assistant"
            for tc in (m.get("tool_calls") or [])]
    p["etapes"] = len(noms)
    # Qwen a décidé LUI-MÊME de basculer (outil pilote_basculer, 09/11) : on ne regarde que ce tour-ci
    debut = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    tour = [m for m in messages[debut + 1:] if m.get("role") == "tool"]
    _reglages_quand(p, tour)          # 02/12/2026 : pilote_quand / quand= des autres outils
    _projets_lies(p, tour)
    # 02/12/2026 (SECMUN) : une conversation DÉJÀ basculée (« pret ») ignorait en silence tout nouvel appel
    # → Qwen annonçait « confié au Pilote » deux fois sans que rien ne soit lancé. Chaque appel (identifié) compte.
    vus = p.setdefault("bascules_vues", [])
    nouveaux = [_ident(m) for m in tour if MARQUE_BASCULE in str(m.get("content")) and _ident(m) not in vus]
    if nouveaux and p.get("bascule") not in ("arret", "redaction", "creation"):
        vus.extend(nouveaux)
        del vus[:-50]
        dernier = next(str(m.get("content")) for m in reversed(tour) if MARQUE_BASCULE in str(m.get("content")))
        q = re.search(r"\[\[QUAND (libre|creneau|heure)(?: ([0-9:T-]+))?\]\]", dernier)
        p.update(decision="oui", propose=True, bascule="arret", erreur=None, par_qwen=True, pret_vu=False,
                 bascule_quand=(q.group(1), q.group(2) or "") if q else None,
                 raison="Qwen a confié le travail au Pilote.", quand=time.time())
        return
    if nouveaux:
        vus.extend(nouveaux)   # bascule déjà en cours : rien à relancer
    if any(n.lower().startswith(("tool_pilote_", "pilote_")) for n in noms):
        p.setdefault("decision", "deja")      # Qwen se sert déjà de Pilote dans ce chat
        return
    if p.get("propose"):
        return
    ecritures = sum(bool(ECRITURE_RE.search(n)) for n in noms)
    if any(CREATION_RE.search(n) for n in noms):
        p.update(propose=True, raison="Qwen vient de créer un projet.", quand=time.time())
    elif len(noms) >= SEUIL_ETAPES and ecritures >= SEUIL_ECRITURES:
        p.update(propose=True, raison=f"Ce travail est déjà long ({len(noms)} actions).", quand=time.time())


def _ident(m: dict) -> str:
    """Identifiant stable d'un résultat d'outil (tool_call_id, sinon empreinte du contenu)."""
    return str(m.get("tool_call_id") or "") or "h" + str(abs(hash(str(m.get("content"))[:2000])))


MARQUE_QUAND = re.compile(r"\[\[PILOTE_QUAND nom=([a-z0-9_-]+) mode=(libre|creneau|heure)(?: heure=([0-9:T-]+))?\]\]")
MODE_TXT = {"libre": "tout de suite, à toute heure", "creneau": "dans le créneau de travail", "heure": "à l'heure demandée"}


def _travaux():
    spec = importlib.util.spec_from_file_location("travaux_pilote", Path.home() / "scripts/travaux/travaux.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _reglages_quand(p: dict, tour: list[dict]) -> None:
    """02/12/2026 : Qwen règle lui-même « Quand ? » d'un projet Pilote (écran 🕘 Travaux) quand l'admin le demande.
    detecter() n'est appelé QUE pour une conversation d'administrateur : un autre compte ne peut pas forcer le créneau."""
    vus = p.setdefault("quand_vus", [])
    for m in tour:
        for nom, mode, heure in MARQUE_QUAND.findall(str(m.get("content"))):
            cle = f"{_ident(m)}:{nom}"
            if cle in vus:
                continue
            vus.append(cle)
            del vus[:-100]
            appliquer_quand(nom, mode, heure)


def appliquer_quand(nom: str, mode: str, heure: str = "") -> None:
    try:
        _travaux().definir_regle(f"pilote:{nom}", mode, heure or None)
        log.info("Pilote %s : « Quand ? » réglé par Qwen sur %s %s", nom, mode, heure)
    except Exception:  # noqa: BLE001
        log.exception("Réglage « Quand ? » impossible pour %s", nom)


def _projets_lies(p: dict, tour: list[dict]) -> None:
    """Projets créés depuis cette conversation (pilote_nouveau_projet / nouveau_film) : rappelés à Qwen ensuite."""
    lies = p.setdefault("projets_lies", [])
    for m in tour:
        for nom in re.findall(r"\[\[PILOTE_CREE nom=([a-z0-9_-]+)\]\]", str(m.get("content"))):
            if nom not in lies:
                lies.append(nom)


def note_conversation(c: dict) -> str | None:
    """Rappel à Qwen (conversation d'administrateur) : quels projets Pilote viennent de CETTE conversation, leur état,
    et comment les corriger en cours de route depuis ici."""
    p = c.get("pilote") or {}
    noms = list(dict.fromkeys(([p["projet"]] if p.get("projet") else []) + list(p.get("projets_lies") or [])))
    if not noms:
        return None
    cm = _common()
    lignes = []
    for n in noms[-4:]:
        st = cm.load_status(n)
        if not st:
            continue
        etat_txt = cm.STATUS_LABELS.get(st.get("statut"), st.get("statut"))
        if st.get("creneau_attente"):
            etat_txt += f", EN ATTENTE ({st.get('creneau_raison', 'créneau')})"
        lignes.append(f"« {n} » : {etat_txt}")
    if not lignes:
        return None
    return ("[Note système — Pilote] Cette conversation a confié au Pilote : " + " ; ".join(lignes) + ". "
            "Si l'utilisateur demande ici une amélioration, une correction ou un changement de ce travail, NE le refais PAS "
            "toi-même dans cette conversation : transmets-le au Pilote avec pilote_consigne(nom, consigne) — tout_de_suite=true "
            "s'il veut que l'étape en cours s'arrête pour en tenir compte immédiatement, reprendre=true si le projet est "
            "terminé/arrêté. Pour le faire démarrer sans attendre le créneau : pilote_quand(nom, 'tout_de_suite'). "
            "N'annonce jamais « c'est lancé » sans l'avoir vérifié avec pilote_etat.")


def _notifier(titre: str, texte: str) -> None:
    try:
        subprocess.run(["bash", str(Path(__file__).with_name("notif_admin.sh")), titre, texte[:600]], timeout=60)
    except Exception:  # noqa: BLE001
        log.exception("Notification de bascule impossible")


def etat(c: dict, est_admin: bool) -> dict:
    if not est_admin:
        return {}
    p = c.get("pilote") or {}
    return {"pilote": {"propose": bool(p.get("propose")), "decision": p.get("decision"), "raison": p.get("raison", ""),
                       "bascule": p.get("bascule"), "projet": p.get("projet"), "chat": p.get("chat"),
                       "erreur": p.get("erreur"), "pret_vu": bool(p.get("pret_vu")), "bouton": p.get("decision") in (None, "non") and p.get("etapes", 0) > 0,
                       "description": DESCRIPTION}}


# ───────────────────────── bascule ─────────────────────────

def _branche(chat_id: str, db) -> tuple[str, list[dict]]:
    """Messages de la branche affichée, du premier au dernier. Depuis la 0.13.5, l'historique vit dans la table
    chat_message (id = « <conversation>-<message> ») et non plus dans chat.chat["history"]."""
    def val(v):
        if isinstance(v, str) and v[:1] in '"[{':
            try:
                return json.loads(v)
            except ValueError:
                return v
        return v
    with db() as conn:
        row = conn.execute("SELECT current_message_id, title FROM chat WHERE id=?", (chat_id,)).fetchone()
        lignes = conn.execute("SELECT id, role, parent_id, content, context_summary FROM chat_message WHERE chat_id=?",
                              (chat_id,)).fetchall()
    if not row:
        raise ValueError("conversation introuvable")
    n = len(chat_id) + 1
    msgs, cur = {}, row[0]
    for mid, role, parent, contenu, resume in lignes:
        resume = val(resume)
        if isinstance(resume, dict):
            resume = resume.get("content") or resume.get("summary") or json.dumps(resume, ensure_ascii=False)
        msgs[mid[n:]] = {"id": mid[n:], "role": role, "parentId": parent, "content": val(contenu) or "",
                         "contextSummary": resume}
    out = []
    while cur and cur in msgs:
        out.append(msgs[cur])
        cur = msgs[cur].get("parentId")
    return row[1] or "Projet", list(reversed(out))


def _texte(v) -> str:
    if isinstance(v, list):
        return " ".join(b.get("text", "") for b in v if isinstance(b, dict))
    return str(v or "")


def _transcription(msgs: list[dict], limite: int = 60_000) -> str:
    """Début (la demande) + dernier résumé de compactage + fin (l'état récent), chaque message raccourci."""
    resume = next((m.get("contextSummary") for m in reversed(msgs) if m.get("contextSummary")), "")
    def court(m, n):
        t = re.sub(r"<details.*?</details>", " ", _texte(m.get("content")), flags=re.S)
        t = re.sub(r"\s+", " ", t).strip()
        return f"[{m.get('role')}] " + (t if len(t) <= n else t[: n * 2 // 3] + " […] " + t[-n // 3:])
    tete = [court(m, 6000) for m in msgs[:3] if m.get("role") == "user"]
    queue, taille = [], 0
    for m in reversed(msgs[3:]):
        s = court(m, 2500 if m.get("role") == "user" else 1500)
        if taille + len(s) > limite // 2:
            break
        queue.append(s)
        taille += len(s)
    return "\n\n".join(tete + ([f"[résumé du compactage]\n{resume}"] if resume else []) + ["…"] + list(reversed(queue)))[:limite]


CONSIGNE = """Cette conversation devient un projet long confié au PILOTE (une étape par contexte neuf).
Rédige à partir de la conversation ci-dessus un objet JSON, et RIEN d'autre :
{"nom": "identifiant court en minuscules, chiffres et tirets",
 "dossier": "chemin ABSOLU du dossier de travail du projet s'il existe déjà sur le disque (sinon \\"\\")",
 "profil": "mini | petit | projet | moyen | gros | tres_gros | enorme | gigantesque | automatique",
 "objectif": "OBJECTIF.md complet en Markdown : ce que veut l'utilisateur (cahier des charges, contraintes, appareil ou plate-forme cible), l'ÉTAT RÉEL de départ (ce qui est fait ET prouvé, ce qui échoue, avec les messages d'erreur exacts), les fichiers clés, et les critères de réussite vérifiables"}
Le profil se choisit d'après le travail QUI RESTE à faire. N'invente rien : si un point n'est pas prouvé dans la conversation, écris-le comme « à vérifier »."""


def _rediger(titre: str, transcription: str) -> dict:
    r = requests.post(HALOGEN_URL, json={"model": HALOGEN_MODEL, "max_tokens": 8000, "reasoning": {"effort": "medium"},
                                         "messages": [{"role": "user", "content": f"# Conversation « {titre} »\n\n{transcription}\n\n{CONSIGNE}"}]},
                      timeout=1800)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"] or ""
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise ValueError("Qwen n'a pas rendu de JSON : " + txt[:300])
    return json.loads(m.group(0))


def _nom_libre(cm, nom: str) -> str:
    base = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9_-]+", "-", base).strip("-")[:40] or "projet"
    n, i = base, 2
    while (cm.project_dir(n) / cm.PILOT_DIR / "status.json").exists() or (cm.project_dir(n).exists() and any(cm.project_dir(n).iterdir())):
        n, i = f"{base}-{i}", i + 1
    return n


def _creer_projet(info: dict) -> tuple[str, Path]:
    cm = _common()
    source = Path(info.get("dossier") or "").expanduser()
    # Dossier déjà géré par Pilote : on le relance. 02/12/2026 : avec la NOUVELLE demande en consigne (avant, un projet
    # terminé était relancé sur son ancien plan, la nouvelle demande — ex. une refonte — était perdue).
    if source.is_dir() and (source / cm.PILOT_DIR / "status.json").exists() and source.parent == cm.PROJECTS_ROOT:
        n = source.name
        quand_txt = time.strftime("%d/%m/%Y %H:%M")
        obj = cm.pilot_path(n, "OBJECTIF.md")
        cm.write_text(obj, cm.read_text(obj).rstrip() + f"\n\n## Nouvelle demande confiée depuis la conversation ({quand_txt})\n"
                      + (info.get("objectif") or "").strip() + "\n")
        cm.append_journal(n, f"📝 Nouvelle demande confiée depuis la conversation ({quand_txt}) → re-planification.")
        st = cm.load_status(n)
        st["statut"] = "en_cours" if cm.read_text(cm.pilot_path(n, "PLAN.md")) else "planification"
        st.update(etape=None, essais=0, replanifier=True,
                  replan_raison=f"nouvelle demande de l'utilisateur du {quand_txt} (voir la fin d'OBJECTIF.md)")
        cm.save_status(n, st)
        return n, source
    nom = _nom_libre(cm, info.get("nom") or "projet")
    d = cm.project_dir(nom)
    if source.is_dir() and str(source.resolve()).startswith(str(WORKSPACE.resolve()) + "/"):
        shutil.copytree(source, d, ignore=COPIE_IGNORE, dirs_exist_ok=True)
    try:
        profil = cm.normalize_profile(info.get("profil") or "automatique")
    except ValueError:
        profil = cm.AUTO
    origine = f"\n\n---\nDossier d'origine (copié ici, l'original n'est plus modifié) : {source}\n" if source.is_dir() else ""
    cm.create_project(nom, (info.get("objectif") or "").strip() + origine, profil)
    if (d / "manifest.xml").exists():
        st = cm.load_status(nom)
        st["garmin"] = True
        cm.save_status(nom, st)
        gi = d / ".gitignore"
        gi.write_text(gi.read_text() + "bin/\ncaptures/\n")
        cm.git(nom, "add", "-A")
        cm.git(nom, "commit", "-q", "-m", "Ignorer bin/ et captures/ (Garmin)")
    return nom, d


def _nouvelle_conversation(g, uid: str, nom: str, d: Path, ancien_titre: str) -> str | None:
    tok = g._token(uid)
    if not tok:
        return None
    texte = (f"🧭 Le projet « {ancien_titre} » vient d'être confié au **Pilote** : projet `{nom}`, dossier `{d}`.\n"
             f"Il avance seul en arrière-plan, une étape à la fois dans un contexte neuf. Appelle "
             f"`pilote_etat(\"{nom}\")` et présente-moi en quelques lignes où il en est (plan, étape en cours). "
             f"Ensuite, quand je te le demande, donne-moi l'avancement avec le même outil. Ne modifie pas "
             f"toi-même les fichiers du projet : c'est le Pilote qui travaille dessus.")
    now = int(time.time())
    um = {"id": str(uuid.uuid4()), "parentId": None, "childrenIds": [], "role": "user", "content": texte,
          "timestamp": now, "models": ["local-auto"]}
    chat = {"title": f"🧭 Pilote — {nom}", "models": ["local-auto"], "history": {"messages": {um["id"]: um}, "currentId": um["id"]},
            "messages": [um], "timestamp": now * 1000}
    H = {"Authorization": f"Bearer {tok}"}
    r = requests.post(f"{g.OWUI_URL}/api/v1/chats/new", json={"chat": chat}, headers=H, timeout=30)
    r.raise_for_status()
    cid = r.json()["id"]
    body = {"model": "local-auto", "stream": True, "messages": [{"role": "user", "content": texte}], "chat_id": cid,
            "id": str(uuid.uuid4()), "parent_id": um["id"], "user_message": um, "session_id": f"gardien:{cid}",
            "background_tasks": {}, "tool_ids": g._default_tool_ids(), "features": {}, "params": {}}
    requests.post(f"{g.OWUI_URL}/api/chat/completions", json=body, headers=H, timeout=60)
    return cid


def basculer(g, chat_id: str, uid: str) -> None:
    """Thread : tout le travail de bascule (peut prendre quelques minutes, Qwen rédige l'objectif)."""
    def maj(**kw):
        with g._lock:
            g._chat(chat_id).setdefault("pilote", {}).update(**kw)
        g._save()
    try:
        tok = g._token(uid)
        if tok and g._active_tasks(chat_id, uid):
            maj(bascule="arret")
            g._stop_tasks(chat_id, tok)
        g.on_stop(chat_id)
        maj(bascule="redaction")
        titre, msgs = _branche(chat_id, g._db)
        info = _rediger(titre, _transcription(msgs))
        maj(bascule="creation")
        nom, d = _creer_projet(info)
        cid = _nouvelle_conversation(g, uid, nom, d, titre)
        if cid:   # le Pilote écrira son avancement dans cette conversation à chaque étape
            sf = d / ".pilote" / "status.json"
            st = json.loads(sf.read_text())
            st.update(suivi_chat=cid, suivi_uid=uid)
            sf.write_text(json.dumps(st, ensure_ascii=False, indent=2))
        with g._lock:
            q = (g._chat(chat_id).get("pilote") or {}).get("bascule_quand")
        if q:
            appliquer_quand(nom, q[0], q[1])
        maj(bascule="pret", projet=nom, chat=cid, erreur=None)
        log.info("Conversation %s basculée sur Pilote : projet %s (%s), suivi %s", chat_id, nom, d, cid)
        try:
            ok, raison = _travaux().peut_commencer(1800, cle=f"pilote:{nom}")
        except Exception:  # noqa: BLE001
            ok, raison = True, ""
        _notifier("🧭 Confié au Pilote", f"« {titre} » → projet {nom}. "
                  + ("Il démarre maintenant." if ok else f"Il ATTEND : {raison} (écran 🕘 Travaux pour le lancer tout de suite)."))
    except Exception as e:  # noqa: BLE001
        log.exception("Bascule Pilote impossible pour %s", chat_id)
        maj(bascule="erreur", erreur=f"{type(e).__name__} : {e}"[:400], decision=None)
        _notifier("⚠️ Bascule Pilote ratée", f"Qwen a voulu confier « {chat_id[:8]} » au Pilote, mais : {type(e).__name__} : {e}"[:500])


def decider(g, chat_id: str, viewer: dict, decision: str) -> dict:
    if (viewer or {}).get("role") != "admin":
        return {"ok": False, "erreur": "Réservé à l'administrateur."}
    with g._lock:
        c = g._state["chats"].get(chat_id)
        if not c:
            return {"ok": False, "erreur": "Conversation inconnue du gardien."}
        p = c.setdefault("pilote", {})
        if decision == "vu":      # 02/12/2026 : fenêtre « projet confié au Pilote » vue → ne plus la remontrer
            p["pret_vu"] = True
        elif decision == "non":
            p.update(decision="non", propose=True)
        elif decision == "oui":
            if p.get("bascule") in ("arret", "redaction", "creation"):
                return {"ok": True, "deja": True}
            p.update(decision="oui", propose=True, bascule="arret", erreur=None, pret_vu=False)
            uid = c.get("uid") or viewer.get("id")
            threading.Thread(target=basculer, args=(g, chat_id, uid), daemon=True, name=f"pilote-{chat_id[:8]}").start()
        else:
            return {"ok": False, "erreur": "décision inconnue"}
    g._save()
    return {"ok": True}
