"""Gardien des travaux : un travail lancé ne doit jamais rester interrompu.

Toutes les 15 s, pour chaque conversation active (vue passer par l'orchestrateur ou restée « en
cours » dans la base), on lit son dernier message dans la base d'Open WebUI (lecture seule) et :
- tour planté (Open WebUI/orchestrateur redémarré, coupure) ou terminé sur une erreur
  (dépassement, service HS…) → on renvoie nous-mêmes « Reprends » dans la conversation, côté
  serveur, sans navigateur (au plus 3 fois de suite, avec délais croissants) ;
- Qwen a fini en signalant une machine injoignable ([[ATTENTE_MACHINE:hôte]], ou un timeout SSH
  détecté) → on attend qu'elle réponde à nouveau, puis on relance ;
- réponse à une question (téléphone, délai écoulé) jamais livrée faute d'onglet ouvert → on la livre ;
- fin d'un long travail → notification ntfy « Qwen a terminé » avec une page pour lui répondre ;
- appareil de l'utilisateur déconnecté pendant le travail → notification « Qwen continue côté serveur ».
Un Stop volontaire (sortie marquée « incomplete » hors redémarrage d'Open WebUI) n'est jamais relancé.

Pour poster dans une conversation sans navigateur, on signe un jeton de session Open WebUI d'1 h
pour l'utilisateur concerné avec la clé interne d'Open WebUI (autorisé par le propriétaire le
2026-10-27), exactement comme Open WebUI le fait pour ses propres sous-agents.
"""
import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import requests

import askuser_relay
import pilote_bascule

log = logging.getLogger("gardien")

OWUI_URL = "http://127.0.0.1:3000"
WEBUI_DB = "/home/user/data/open-webui/webui.db"
SECRET_KEY_FILE = Path("/home/user/data/open-webui/.webui_secret_key")
STATE_FILE = Path(__file__).with_name("gardien.json")
TICK_S = 15
TRACK_FOR_S = 48 * 3600
STALL_S = 90                      # tour « en cours » sans tâche Open WebUI depuis ce délai → planté
ERROR_BACKOFF_S = [30, 120, 600]  # relances consécutives après erreur, puis on abandonne et on prévient
LONG_TURN_S = 120                 # durée à partir de laquelle la fin d'un travail est notifiée
DEVICE_LOST_S = 75                # plus de signe de vie de l'onglet depuis ce délai pendant un travail
UNDELIVERED_ANSWER_S = 20         # réponse à une question non récupérée par un onglet → on la livre
MACHINE_WAIT_MAX_S = 72 * 3600
REPLY_TOKEN_TTL_S = 7 * 24 * 3600
RESUME_PREFIX = "🔁 Reprise automatique"
# Interprète des créations : quand Qwen a lancé une génération qui n'est pas finie à la fin de son tour (il est souvent
# mis en pause pour elle), on le relance nous-mêmes à la fin, avec la demande et son plan à relire, jusqu'au résultat.
SUITE_PREFIX = "🎨 Suite automatique"
# L'utilisateur a lui-même demandé à Qwen de choisir / finaliser un croquis (« finalise le meilleur », « choisis pour moi »)
CHOIX_CROQUIS_RE = re.compile(r"finalis|choisis|choisir pour moi|le meilleur|la meilleure|garde le|garde la|"
                              r"tu choisis|à toi de choisir|sans me demander|croquis\s*(n°|no|numéro)?\s*\d", re.I)
# Qwen termine son tour sur une ANNONCE (« Je construis maintenant tout le projet. ») sans rien faire — vu le 06/11 :
# 8 min / 29 000 tokens de réflexion, puis cette phrase et aucun appel d'outil. On le relance pour qu'il agisse.
ANNONCE_RE = re.compile(
    r"\b(?:j['’](?:écris|attaque|enchaîne|implémente|installe|y\s+vais)|je\s+(?:m['’]y\s+mets|m['’]en\s+occupe|me\s+lance|lance|construis|commence|démarre|attaque|écris|code|crée|rédige|"
    r"génère|compile|installe|implémente|prépare|développe|enchaîne|passe\s+(?:à|au|aux)\s|vais\s+(?:maintenant\s+)?"
    r"(?:écrire|construire|créer|lancer|coder|générer|compiler|installer|implémenter|développer|préparer|m['’]y\s+mettre|"
    r"commencer|faire|rédiger))|let\s+me\s+(?:write|build|start|create|do)|i'?ll\s+(?:now\s+)?(?:write|build|start|create)|"
    r"writing\s+now|c['’]est\s+parti|on\s+y\s+va)\b", re.IGNORECASE)
# … sauf s'il attend clairement l'utilisateur
ANNONCE_ATTENTE_RE = re.compile(r"\?|\bsi\s+tu\b|\bquand\s+tu\b|\bdès\s+que\s+tu\b|\btu\s+veux\b|\bveux-tu\b|confirm|"
                                r"\bton\s+(?:accord|feu\s+vert)\b|\bà\s+ton\s+signal\b|\bdis-moi\b", re.IGNORECASE)
# annonces sans ambiguïté, cherchées aussi dans les dernières lignes (pas seulement la toute dernière)
ANNONCE_FORTE_RE = re.compile(
    r"ce\s+que\s+je\s+fais\s+maintenant|je\s+(?:bascule|passe)\s+(?:donc\s+)?(?:sur|par)\b|j['’]activerai\b|"
    r"je\s+te\s+(?:donne|envoie|montre)\s+le\s+(?:lien|résultat)\s+dès\s+que|je\s+lance\s+maintenant|"
    r"je\s+(?:monte|remixe|mixe|exporte|rends)\s+(?:maintenant|la|le|les|dans)\b", re.IGNORECASE)
MAX_ANNONCES = 2
MOBILE_PREFIX = "📱"   # consignes envoyées depuis l'atelier du téléphone (comptent comme écrites par l'utilisateur)
MAX_SUITES = 12
CREATION_DIR = Path("/home/user/scripts/creation_mcp")
VOIR_RE = re.compile(r"/creation/voir/(\d{8}-\d{6}-[0-9a-f]{6})")
PLAN_RE = re.compile(r"plan_creation_id:([0-9a-f]{8})")
PREFS_FILE = Path(__file__).with_name("notif_creation.json")
STATUTS = {"a_faire": "⬜", "en_cours": "🔄", "fait": "✅", "a_refaire": "↩️", "abandonne": "✖️"}
# Seul sur la dernière ligne, avec un vrai nom d'hôte : Qwen peut citer le marqueur en expliquant.
WAIT_MARKER_RE = re.compile(r"^\s*`?\[\[ATTENTE_MACHINE:([A-Za-z0-9][A-Za-z0-9.\-_]*[A-Za-z0-9])\]\]`?\s*$")
SSH_DOWN_RE = re.compile(r"ssh: connect to host ([\w.\-]+) port \d+: (?:Connection timed out|Operation timed out|No route to host|Network is unreachable|Connection refused)")
UNREACHABLE_WORDS_RE = re.compile(r"injoignable|inaccessible|ne répond plus|unreachable|hors ligne", re.IGNORECASE)
ORCH_ERROR_RE = re.compile(r"\*\*Problème( technique)?[ :]", re.IGNORECASE)
SKILLS_RE = re.compile(r"!!skills:[a-z0-9,\-]+", re.IGNORECASE)

MACHINE_WAIT_INSTRUCTION = (
    "Travail en autonomie — machine distante injoignable : si une machine sur laquelle tu travailles "
    "(ex. le MacBook via les outils mac_*) ne répond plus alors qu'il reste du travail, ne t'arrête pas "
    "pour demander quoi faire. Avance d'abord tout ce qui est faisable côté serveur (copie de travail dans "
    "~/workspace, tests locaux), puis termine ta réponse par un court point d'étape suivi, seul sur la "
    "dernière ligne, de `[[ATTENTE_MACHINE:<ip ou nom de la machine>]]`. Le gardien de l'orchestrateur "
    "surveille alors la machine et te relancera automatiquement dès qu'elle répond. Les messages "
    "commençant par « 🔁 Reprise automatique » viennent de ce gardien, pas de l'utilisateur : reprends "
    "exactement où tu t'étais arrêté, sans refaire ce qui est déjà vérifié ; si tout est terminé, fais "
    "simplement le bilan final."
)

_lock = threading.RLock()
_state: dict = {"chats": {}, "reply_tokens": {}}
_owui = {"up": True, "restarted_at": 0.0}


# ---- état persistant ----------------------------------------------------------------------------

def _load() -> None:
    global _state
    try:
        _state = json.loads(STATE_FILE.read_text())
        _state.setdefault("chats", {})
        _state.setdefault("reply_tokens", {})
    except (OSError, ValueError):
        pass


def _save() -> None:
    with _lock:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state, ensure_ascii=False, indent=1))
        tmp.replace(STATE_FILE)


def _chat(chat_id: str) -> dict:
    return _state["chats"].setdefault(chat_id, {"state": "inconnu", "since": time.time(), "errors": 0})


def _set(c: dict, state: str, label: str = "", **fields) -> None:
    if c.get("state") != state or c.get("label") != label:
        c["since"] = time.time()
    c.update(state=state, label=label, **fields)


# ---- points d'entrée appelés par l'orchestrateur -------------------------------------------------

def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return str(content or "")


def _short(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _args_hint(raw) -> str:
    """Le paramètre le plus parlant d'un appel d'outil (chemin, commande, requête…), pour le suivi."""
    try:
        args = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        return _short(str(raw), 90)
    if not isinstance(args, dict):
        return _short(str(args), 90)
    for key in ("chemin", "path", "commande", "command", "cmd", "requete", "query", "url", "nom", "name", "outil", "file"):
        if args.get(key):
            return _short(str(args[key]), 90)
    for v in args.values():
        if isinstance(v, str) and v.strip():
            return _short(v, 90)
    return ""


def _turn_steps(messages: list) -> list[dict]:
    """Étapes du tour en cours : chaque appel d'outil depuis le dernier message de l'utilisateur, avec la
    phrase que Qwen a écrite juste avant (ce qu'il annonce faire) et si l'outil a renvoyé une erreur."""
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    steps, by_id = [], {}
    for m in messages[last_user + 1:]:
        if m.get("role") == "assistant":
            note = _short(_text(m.get("content")), 220)
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                st = {"name": fn.get("name", "?"), "detail": _args_hint(fn.get("arguments")), "note": note, "err": None}
                note = ""
                steps.append(st)
                by_id[call.get("id")] = st
        elif m.get("role") == "tool":
            st = by_id.get(m.get("tool_call_id"))
            if st is not None:
                out = _text(m.get("content")).lstrip()
                st["err"] = bool(re.match(r"(?i)(erreur|error|traceback|refus)", out)) or bool(re.search(r"code de sortie : [1-9]", out[:200]))
    return steps


_admins: dict[str, tuple[float, bool]] = {}


def _est_admin(uid: str | None) -> bool:
    hit = _admins.get(uid or "")
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        with _db() as conn:
            row = conn.execute("SELECT role FROM user WHERE id=?", (uid,)).fetchone()
        ok = bool(row and row[0] == "admin")
    except Exception:  # noqa: BLE001
        ok = False
    _admins[uid or ""] = (time.time(), ok)
    return ok


def on_call(chat_id: str | None, uid: str | None, messages: list | None = None) -> None:
    """Chaque requête de chat qui passe par l'orchestrateur : la conversation est vivante."""
    if not chat_id or not uid or chat_id.startswith(("local:", "channel:")):
        return
    with _lock:
        c = _chat(chat_id)
        now = time.time()
        if c.get("state") not in ("travaille",):
            c["turn_start"] = now
            c["device_lost_notified"] = False
            _set(c, "travaille", "Qwen travaille")
        c.update(uid=uid, last_call=now)
        if messages:
            dernier = next((m for m in reversed(messages) if m.get("role") == "user"), None)
            if dernier and not _text(dernier.get("content")).lstrip().startswith((RESUME_PREFIX, SUITE_PREFIX)):
                c["suites"] = 0
                c["annonces"] = 0
                c["fantomes"] = 0
                c["reprises_outil"] = 0
        if messages is not None:
            steps = _turn_steps(messages)
            old = c.get("steps") or []
            for i, st in enumerate(steps):  # heure à laquelle chaque étape a été vue pour la première fois
                st["t"] = old[i]["t"] if i < len(old) and old[i].get("name") == st["name"] else now
            c["steps"] = steps[-200:]
            c["steps_total"] = len(steps)
            try:
                avant = (c.get("pilote") or {}).get("bascule")
                pilote_bascule.detecter(c, messages, _est_admin(uid))
                p = c.get("pilote") or {}
                if p.get("par_qwen") and p.get("bascule") == "arret" and avant != "arret":
                    log.info("Qwen confie %s au Pilote (outil pilote_basculer)", chat_id)
                    # léger délai : laisse partir la requête en cours avant d'arrêter le tour
                    threading.Timer(3, pilote_bascule.basculer, args=(sys.modules[__name__], chat_id, uid)).start()
            except Exception:  # noqa: BLE001
                log.exception("Détection Pilote impossible")


NOTES_PILOTE = Path.home() / "scripts/pilote/notes_suivi.json"
_notes_cache = [0.0, {}]


def _note_pilote(chat_id: str) -> float:
    """Heure de la dernière note écrite par le Pilote dans cette conversation (0 si aucune)."""
    try:
        mt = NOTES_PILOTE.stat().st_mtime
        if mt != _notes_cache[0]:
            _notes_cache[:] = [mt, json.loads(NOTES_PILOTE.read_text())]
    except (OSError, ValueError):
        return 0.0
    return float(_notes_cache[1].get(chat_id, 0.0))


def on_ping(chat_id: str, viewer: dict | None = None) -> dict:
    """L'onglet ouvert sur cette conversation donne signe de vie (et récupère l'état à afficher)."""
    note = _note_pilote(chat_id)
    with _lock:
        c = _state["chats"].get(chat_id)
        if not c:
            return {"state": "inconnu", "pilote_note": note}
        c["last_ping"] = time.time()
        return {"pilote_note": note, "state": c.get("state"), "label": c.get("label", ""), "since": c.get("since"),
                "now": time.time(), "posted_at": c.get("posted_at", 0), "turn_start": c.get("turn_start"),
                "steps_total": c.get("steps_total", 0)} | pilote_bascule.etat(
                    c, bool(viewer and viewer.get("role") == "admin")) | (
                    {"steps": (c.get("steps") or [])[-80:]}
                    if viewer and (viewer.get("id") == c.get("uid") or viewer.get("role") == "admin") else {})


def note_pilote_conversation(chat_id: str | None, uid: str | None) -> str | None:
    """02/12/2026 : rappel à Qwen des projets Pilote confiés DEPUIS cette conversation (administrateur seulement)."""
    if not chat_id or not _est_admin(uid):
        return None
    with _lock:
        c = json.loads(json.dumps(_state["chats"].get(chat_id) or {}))
    try:
        return pilote_bascule.note_conversation(c)
    except Exception:  # noqa: BLE001
        log.exception("Note Pilote impossible")
        return None


def on_stop(chat_id: str) -> None:
    """Le bouton Stop a été cliqué dans un onglet : ce tour ne doit pas être relancé."""
    with _lock:
        c = _state["chats"].get(chat_id)
        if c:
            c["user_stop_at"] = time.time()
            _set(c, "arrêté", "Arrêté par toi")
    _save()


# ---- Open WebUI : base (lecture seule) et API ---------------------------------------------------

def _db():
    return sqlite3.connect(f"file:{WEBUI_DB}?mode=ro", uri=True, timeout=10)


def _json(v):
    if isinstance(v, (bytes, str)):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _leaf(chat_id: str) -> dict | None:
    with _db() as conn:
        row = conn.execute("SELECT current_message_id, user_id, title, archived FROM chat WHERE id=?", (chat_id,)).fetchone()
        if not row or not row[0] or row[3]:
            return None
        m = conn.execute("SELECT id, role, done, error, content, output, model_id, parent_id, created_at, updated_at "
                         "FROM chat_message WHERE id=?", (f"{chat_id}-{row[0]}",)).fetchone()
    if not m:
        return None
    content = _json(m[4])
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return {"id": row[0], "role": m[1], "done": bool(m[2]), "error": _json(m[3]), "content": content or "",
            "output": _json(m[5]) or [], "model": m[6], "parent_id": m[7], "created_at": m[8] or 0,
            "updated_at": m[9] or 0, "uid": row[1], "title": row[2] or "Conversation"}


def _ts(v: float) -> float:
    """Open WebUI stocke selon les tables des secondes ou des nanosecondes."""
    return v / 1e9 if v > 1e12 else v


def _message(chat_id: str, msg_id: str) -> dict | None:
    # Dans chat_message, l'identifiant est « <conversation>-<message> ».
    with _db() as conn:
        m = conn.execute("SELECT role, content, parent_id, created_at FROM chat_message WHERE id=?",
                         (f"{chat_id}-{msg_id}",)).fetchone()
    if not m:
        return None
    content = _json(m[1])
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return {"role": m[0], "content": content or "", "parent_id": m[2], "created_at": m[3] or 0}


def _stalled_candidates() -> list[tuple[str, str]]:
    """Tours restés « en cours » dans la base (ex. tout a redémarré pendant un travail)."""
    since = int(time.time() - 6 * 3600)
    with _db() as conn:
        rows = conn.execute(
            "SELECT m.chat_id, m.user_id FROM chat_message m JOIN chat c ON c.id=m.chat_id "
            "WHERE m.role='assistant' AND m.done=0 AND m.id = c.id || '-' || c.current_message_id AND m.updated_at>? "
            "AND COALESCE(c.archived,0)=0", (since,)).fetchall()
    return [(r[0], r[1]) for r in rows if r[1]]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(uid: str) -> str | None:
    try:
        secret = SECRET_KEY_FILE.read_text().strip()
    except OSError:
        log.error("Clé Open WebUI introuvable (%s) — relance impossible", SECRET_KEY_FILE)
        return None
    with _db() as conn:
        row = conn.execute("SELECT session_stamp, active FROM auth WHERE id=?", (uid,)).fetchone()
    if not row or not row[1]:
        return None
    now = int(time.time())
    payload = {"id": uid, "session_stamp": row[0], "exp": now + 3600, "jti": str(uuid.uuid4()), "iat": now}
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(payload).encode())
    sig = _b64(hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def _json_ok(r, cle: str) -> bool:
    """Vrai si la réponse est bien du JSON contenant `cle` (une route inconnue d'OWUI peut renvoyer la page web)."""
    try:
        return r.ok and cle in r.json()
    except (ValueError, TypeError):
        return False


def _active_tasks(chat_id: str, uid: str) -> list | None:
    tok = _token(uid)
    if not tok:
        return None
    try:
        H = {"Authorization": f"Bearer {tok}"}
        # Open WebUI ≥ 0.14 : « runs » ; avant : « tasks » (gardé pour un retour arrière).
        r = requests.get(f"{OWUI_URL}/api/v1/chats/{chat_id}/runs", headers=H, timeout=10)
        if not _json_ok(r, "run_ids"):
            r = requests.get(f"{OWUI_URL}/api/tasks/chat/{chat_id}", headers=H, timeout=10)
        r.raise_for_status()
        d = r.json()
        return d.get("run_ids") or d.get("task_ids") or []
    except Exception as e:  # noqa: BLE001
        log.debug("Tâches de %s illisibles : %s", chat_id, e)
        return None


def _default_tool_ids() -> list:
    try:
        with _db() as conn:
            row = conn.execute("SELECT value FROM config WHERE key='models.default_metadata'").fetchone()
        return (_json(row[0]) or {}).get("toolIds") or [] if row else []
    except Exception:  # noqa: BLE001
        return []


def _last_skills_marker(chat_id: str, leaf: dict) -> str | None:
    msg_id, hops = leaf.get("parent_id"), 0
    while msg_id and hops < 60:
        m = _message(chat_id, msg_id)
        if not m:
            return None
        if m["role"] == "user":
            found = SKILLS_RE.search(m["content"])
            return found.group(0) if found else None
        msg_id, hops = m["parent_id"], hops + 1
    return None


def _stop_tasks(chat_id: str, tok: str) -> None:
    try:
        H = {"Authorization": f"Bearer {tok}"}
        r = requests.post(f"{OWUI_URL}/api/v1/chats/{chat_id}/runs/cancel", headers=H, timeout=20)
        if not _json_ok(r, "status"):   # Open WebUI < 0.14
            requests.post(f"{OWUI_URL}/api/tasks/chat/{chat_id}/stop", headers=H, timeout=20)
    except Exception as e:  # noqa: BLE001
        log.warning("Arrêt des tâches de %s impossible : %s", chat_id, e)


def post_message(chat_id: str, uid: str, text: str, remplacer: bool = False) -> bool:
    """Ajoute un message utilisateur à la conversation et lance la réponse côté serveur (même
    chemin que les sous-agents d'Open WebUI) : aucun navigateur n'est nécessaire, et un onglet
    ouvert sur la conversation la voit arriver en direct.
    UNE SEULE tâche par conversation : si Qwen travaille déjà dedans, on ne poste rien (ou, avec
    remplacer=True, on arrête d'abord le travail en cours). Incident du 07/11 : relance auto du gardien
    + message de l'admin à 20 s d'écart → deux boucles d'outils en parallèle dans le même chat, qui
    modifiaient les mêmes fichiers et vidaient tour à tour le cache de Halogen (210k jetons recalculés)."""
    leaf = _leaf(chat_id)
    tok = _token(uid)
    if not leaf or not tok:
        log.warning("Impossible de poster dans %s (conversation ou jeton indisponible)", chat_id)
        return False
    actives = _active_tasks(chat_id, uid)
    if actives:
        if not remplacer:
            log.warning("Message NON posté dans %s : Qwen y travaille déjà (%d tâche(s))", chat_id, len(actives))
            return False
        _stop_tasks(chat_id, tok)
        for _ in range(20):
            if not _active_tasks(chat_id, uid):
                break
            time.sleep(1)
        leaf = _leaf(chat_id) or leaf
    marker = _last_skills_marker(chat_id, leaf) if leaf["role"] == "assistant" else None
    if marker and marker.lower() not in text.lower():
        text = f"{text}\n\n{marker}"
    model = leaf.get("model") or "local-auto"
    user_msg_id, asst_id = str(uuid.uuid4()), str(uuid.uuid4())
    body = {
        "model": model, "stream": True,
        "messages": [{"role": "user", "content": text}],
        "chat_id": chat_id, "id": asst_id, "parent_id": leaf["id"],
        "user_message": {"id": user_msg_id, "parentId": leaf["id"], "role": "user", "content": text,
                         "models": [model], "timestamp": int(time.time())},
        "session_id": f"gardien:{chat_id}", "background_tasks": {},
        "tool_ids": _default_tool_ids(), "features": {}, "params": {},
    }
    try:
        r = requests.post(f"{OWUI_URL}/api/chat/completions", json=body,
                          headers={"Authorization": f"Bearer {tok}"}, timeout=60)
        if r.status_code >= 400:
            log.error("Relance de %s refusée par Open WebUI : %s %s", chat_id, r.status_code, r.text[:300])
            return False
    except Exception as e:  # noqa: BLE001
        log.error("Relance de %s impossible : %s", chat_id, e)
        return False
    with _lock:
        c = _chat(chat_id)
        c.update(uid=uid, posted_at=time.time(), last_call=time.time(), turn_start=time.time(),
                 device_lost_notified=False, handled_leaf=None)
        _set(c, "travaille", "Qwen travaille (relancé côté serveur)")
    _save()
    log.info("Message posté côté serveur dans %s : %s", chat_id, text[:120].replace("\n", " "))
    return True


# ---- redémarrage d'Open WebUI différé (activation d'outils) ---------------------------------------
# Activer/désactiver un outil impose de redémarrer Open WebUI, ce qui COUPE tout tour en cours, pour tout le monde
# (09/11 : Blender activé à 23:56 → montage de Qwen interrompu). On attend donc qu'aucun tour ne tourne, puis le
# gardien relance lui-même les conversations qui attendaient l'outil (état « attente_outil »).
_redem = {"demande": 0.0, "fait": 0.0, "thread": None}
OUTIL_ACTIVE_RE = re.compile(r"(?<!des)activer_outil", re.I)


def redemarrage_en_attente() -> bool:
    return _redem["demande"] > _redem["fait"]


def _tour_en_cours() -> bool:
    now = time.time()
    with _lock:
        return any(c.get("state") == "travaille" and now - c.get("last_call", 0) < 900 for c in _state["chats"].values())


def planifier_redemarrage_owui(requetes_en_cours, commande: list[str]) -> None:
    """requetes_en_cours() : nombre de requêtes de chat en cours dans l'orchestrateur (tous comptes)."""
    with _lock:
        _redem["demande"] = time.time()
        if _redem["thread"] and _redem["thread"].is_alive():
            return
        t = _redem["thread"] = threading.Thread(target=_redemarrer_quand_libre, args=(requetes_en_cours, commande),
                                                daemon=True, name="owui-redemarrage")
    t.start()


def _redemarrer_quand_libre(requetes_en_cours, commande: list[str]) -> None:
    while redemarrage_en_attente():
        calme, attente = 0, time.time()
        while calme < 3:   # 3 relevés de suite (6 s) sans requête ni tour en cours
            occupe = requetes_en_cours() > 0 or _tour_en_cours()
            calme = 0 if occupe else calme + 1
            time.sleep(2)
        t0 = time.time()
        log.info("Redémarrage d'Open WebUI (outils modifiés), attendu %d s qu'aucun tour ne tourne", t0 - attente)
        try:
            subprocess.run(commande, timeout=120)
        except Exception:  # noqa: BLE001
            log.exception("Redémarrage d'Open WebUI impossible")
        _redem["fait"] = t0


def _outil_active_ce_tour(leaf: dict) -> bool:
    return any(isinstance(o, dict) and o.get("type") == "function_call" and OUTIL_ACTIVE_RE.search(o.get("name") or "")
               for o in leaf.get("output") or [])


def _resume(chat_id: str, uid: str, why: str) -> bool:
    return post_message(chat_id, uid, f"{RESUME_PREFIX} — {why}\nReprends le travail exactement là où il "
                        "s'est arrêté, sans refaire ce qui est déjà vérifié. Si tout est déjà terminé, fais le bilan.")


# ---- notifications ------------------------------------------------------------------------------

def _excerpt(text: str, n: int = 280) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"[#*`|>_]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:n] + ("…" if len(text) > n else "")


def _reply_url(chat_id: str, uid: str) -> str | None:
    base = askuser_relay._page_url("x")
    if not base:
        return None
    tok = secrets.token_urlsafe(18)
    with _lock:
        _state["reply_tokens"][tok] = {"chat_id": chat_id, "uid": uid, "created": time.time()}
    return base.rsplit("/askuser/", 1)[0] + f"/gardien/r/{tok}"


def _notify(uid: str, title: str, body: str, chat_id: str | None = None, reply: bool = False, priority: int = 3,
            attach: str | None = None, extra_actions: list | None = None, click: str | None = None) -> None:
    actions = None
    if reply and chat_id:
        rep = _reply_url(chat_id, uid)
        if rep:
            click = click or rep
            actions = [{"action": "view", "label": "💬 Lui répondre", "url": rep, "clear": True}]
    if extra_actions:
        actions = (actions or []) + extra_actions
    try:
        askuser_relay._notify(uid, title, body, actions[:3] if actions else None, priority, click=click, attach=attach)
    except Exception:  # noqa: BLE001
        log.exception("Notification impossible")


# ---- interprète des créations -------------------------------------------------------------------

def _job(jid: str) -> dict | None:
    try:
        return json.loads((CREATION_DIR / "jobs" / f"{jid}.json").read_text())
    except (OSError, ValueError):
        return None


def _marquer_job(jid: str, chat_id: str, uid: str) -> None:
    import creation_acces
    creation_acces.attribuer(jid, uid, chat_id)
    f = CREATION_DIR / "jobs" / f"{jid}.json"
    try:
        j = json.loads(f.read_text())
        if j.get("chat") != chat_id:
            j.update(chat=chat_id, uid=uid)
            f.write_text(json.dumps(j, ensure_ascii=False, indent=1))
    except (OSError, ValueError):
        pass


def _creations_du_tour(leaf: dict) -> tuple[list[str], str | None]:
    """Créations citées dans le tour (texte de Qwen + résultats d'outils) et identifiant du dernier plan."""
    brut = leaf["content"] + json.dumps(leaf.get("output") or [], ensure_ascii=False)
    ids = list(dict.fromkeys(VOIR_RE.findall(brut)))
    plans = PLAN_RE.findall(brut)
    return ids, (plans[-1] if plans else None)


def creations_du_chat(chat_id: str) -> list[str]:
    """Toutes les créations citées dans la conversation (texte et sorties d'outils), de la plus ancienne à la plus récente."""
    with _db() as conn:
        rows = conn.execute("SELECT content, output FROM chat_message WHERE chat_id=? ORDER BY created_at", (chat_id,)).fetchall()
    ids = []
    for content, output in rows:
        ids += VOIR_RE.findall(f"{content or ''} {output or ''}")
    return list(dict.fromkeys(ids))


def _qwen_pret() -> bool:
    try:
        return requests.get("http://127.0.0.1:8731/health", timeout=5).ok
    except requests.RequestException:
        return False


def _base_publique() -> str | None:
    u = askuser_relay._page_url("x")
    return u.rsplit("/askuser/", 1)[0] if u else None


def _prefs(uid: str) -> dict:
    try:
        tout = json.loads(PREFS_FILE.read_text())
    except (OSError, ValueError):
        tout = {}
    p = tout.get(uid)
    if not p:
        p = tout[uid] = {"images": True, "suite_auto": True, "jeton": secrets.token_urlsafe(16)}
        PREFS_FILE.write_text(json.dumps(tout, ensure_ascii=False, indent=1))
    return p


def prefs_par_jeton(jeton: str) -> tuple[str, dict] | tuple[None, None]:
    try:
        tout = json.loads(PREFS_FILE.read_text())
    except (OSError, ValueError):
        return None, None
    for uid, p in tout.items():
        if jeton and secrets.compare_digest(p.get("jeton", ""), jeton):
            return uid, p
    return None, None


def regler_prefs(jeton: str, cle: str, valeur: bool) -> dict | None:
    uid, p = prefs_par_jeton(jeton)
    if not uid or cle not in ("images", "suite_auto"):
        return None
    tout = json.loads(PREFS_FILE.read_text())
    tout[uid][cle] = valeur
    PREFS_FILE.write_text(json.dumps(tout, ensure_ascii=False, indent=1))
    return tout[uid]


def _image_de(j: dict) -> str | None:
    base = _base_publique()
    for i, f in enumerate(j.get("fichiers", [])):
        if base and Path(f).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            import creation_acces   # lien signé pour l'auteur, valable 2 h : le téléphone l'ouvre sans session Open WebUI
            uid = creation_acces.proprietaire(j["id"])
            return base + creation_acces.url_fichier(j["id"], i, uid) if uid else None
    return None


def _media_de(j: dict | None) -> str | None:
    """« video » ou « audio » si la création n'a pas d'image mais un son ou une vidéo (ntfy n'en montre pas
    l'aperçu : le bouton de la notification ouvre alors le lecteur de la page mobile)."""
    fichiers = [Path(f).suffix.lower() for f in (j or {}).get("fichiers", [])]
    if any(x in (".png", ".jpg", ".jpeg", ".webp") for x in fichiers):
        return None
    if any(x in (".mp4", ".webm", ".mov") for x in fichiers):
        return "video"
    if any(x in (".wav", ".mp3", ".flac", ".ogg") for x in fichiers):
        return "audio"
    return None


LIBELLE_MEDIA = {"video": "🎬 Regarder", "audio": "🔊 Écouter"}


def _derniere_image(ids: list[str]) -> str | None:
    for jid in reversed(ids):
        j = _job(jid)
        if j and j.get("etat") == "termine" and j.get("modele") not in ("Grille de repérage",):
            img = _image_de(j)
            if img:
                return img
    return None


def _notifier_creations(uid: str, chat_id: str, leaf: dict, jobs: list, c: dict) -> None:
    p = _prefs(uid)
    if not p["images"]:
        return
    base = _base_publique()
    for j in jobs:
        img = _image_de(j) if j.get("etat") == "termine" else None
        duree = round((j.get("fin") or 0) - (j.get("debut") or 0))
        corps = (f"« {leaf['title']} » — {j.get('modele', '')}" + (f", {duree // 60} min {duree % 60:02d}" if duree > 0 else "")
                 + (f"\n{len(j.get('fichiers', []))} variantes" if len(j.get("fichiers", [])) > 1 and j.get("type") != "design" else "")
                 + (f"\nÉchec : {j.get('erreur', '')[:160]}" if j.get("etat") == "erreur" else "")
                 + f"\nQwen vérifie et continue tout seul (étape automatique {c.get('suites', 0) + 1}/{MAX_SUITES}).")
        media = _media_de(j) if j.get("etat") == "termine" else None
        titre = ("🎨 Design prêt" if j.get("type") == "design" else {"video": "🎬 Vidéo prête", "audio": "🔊 Son prêt"}.get(media, "🖼️ Étape terminée")) \
            if j.get("etat") == "termine" else "⚠️ Création en échec"
        _notify(uid, titre, corps + ("\nTouche la notification pour la lire." if media else ""), attach=img,
                extra_actions=_boutons_mobile(p["jeton"], chat_id, j["id"]), priority=3, click=_lien_mobile(p["jeton"], chat_id, j["id"]))


def _lien_mobile(jeton: str, chat_id: str, jid: str | None) -> str | None:
    base = _base_publique()
    return f"{base}/creation/mobile/{jeton}?chat={chat_id}" + (f"&job={jid}" if jid else "") if base else None


def _boutons_mobile(jeton: str, chat_id: str, jid: str) -> list:
    base = _base_publique()
    if not base:
        return []
    def http(label, action):
        return {"action": "http", "label": label, "url": f"{base}/creation/mobile-api/{jeton}/action", "method": "POST",
                "headers": {"Content-Type": "application/json"}, "clear": True,
                "body": json.dumps({"chat": chat_id, "job": jid, "action": action})}
    voir = LIBELLE_MEDIA.get(_media_de(_job(jid.partition("#")[0])), "✏️ Retoucher")
    return [http("✅ Valider", "valider"), http("↩️ Refaire", "refaire"),
            {"action": "view", "label": voir, "url": _lien_mobile(jeton, chat_id, jid)}]


def chat_de(jeton: str, chat_id: str) -> tuple[str | None, dict | None]:
    """Le jeton (lien des notifications) donne accès aux seules conversations de son propriétaire."""
    uid, p = prefs_par_jeton(jeton)
    leaf = _leaf(chat_id) if uid and chat_id else None
    if not leaf or leaf["uid"] != uid:
        return None, None
    return uid, leaf


def etat_mobile(chat_id: str) -> dict:
    with _lock:
        c = dict(_state["chats"].get(chat_id) or {})
    return {"etat": c.get("state"), "libelle": c.get("label", ""), "pause": bool(c.get("pause_auto")),
            "en_attente": len(c.get("consignes_mobile", [])), "suites": c.get("suites", 0), "plan": _plan_texte(c.get("plan_id"))}


def consigne_mobile(chat_id: str, uid: str, texte: str) -> str:
    """Consigne du téléphone : postée tout de suite si Qwen est libre, sinon donnée à sa prochaine reprise."""
    leaf = _leaf(chat_id)
    with _lock:
        c = _chat(chat_id)
        en_cours = any((_job(j) or {}).get("etat") in ("en_attente", "en_cours") for j in c.get("creations", []))
        occupe = (leaf and not leaf["done"]) or c.get("state") in ("travaille", "relance_prevue") or (
            c.get("state") == "attente_creation" and en_cours)
        if occupe:
            c.setdefault("consignes_mobile", []).append(texte)
            _save()
            return "en_attente"
    if c.get("state") == "attente_creation":   # résultats déjà prêts (pause) : on les joint à la consigne
        with _lock:
            c["pause_auto"] = False
            c.setdefault("consignes_mobile", []).append(texte)
        c["suites"] = c.get("suites", 0) + 1
        post_message(chat_id, uid, _texte_suite(chat_id, leaf, [j for j in (_job(x) for x in c.get("creations", [])) if j], c))
        return "envoyee"
    return "envoyee" if post_message(chat_id, uid, f"{MOBILE_PREFIX} {texte}", remplacer=True) else "echec"


def pause_mobile(chat_id: str, active: bool) -> None:
    with _lock:
        c = _chat(chat_id)
        c["pause_auto"] = active
        if not active and c.get("label") == "En pause (depuis le téléphone)":
            c["label"] = "Reprend…"
    _save()


def _demande_origine(chat_id: str, leaf: dict) -> str:
    """Dernier message écrit par l'utilisateur lui-même (pas une relance automatique)."""
    mid, vus = leaf.get("parent_id"), 0
    while mid and vus < 200:
        m = _message(chat_id, mid)
        if not m:
            break
        if m["role"] == "user" and not m["content"].lstrip().startswith((RESUME_PREFIX, SUITE_PREFIX, MOBILE_PREFIX)):
            return SKILLS_RE.sub("", m["content"]).strip()
        mid, vus = m["parent_id"], vus + 1
    return ""


def _plan_texte(pid: str | None) -> str:
    try:
        pl = json.loads((CREATION_DIR / "plans" / f"{pid}.json").read_text())
    except (OSError, ValueError, TypeError):
        return ""
    l = [f"PLAN {pl['id']} — objectif : {pl['objectif']}", "Exigences :"]
    l += [f"  {STATUTS.get(e['statut'], '⬜')} E{i} {e['texte']}" + (f" — {e['note']}" if e.get("note") else "") for i, e in enumerate(pl["exigences"], 1)]
    l += ["Étapes :"] + [f"  {STATUTS.get(e['statut'], '⬜')} {i}. {e['texte']}" + (f" — {e['note']}" if e.get("note") else "") for i, e in enumerate(pl["etapes"], 1)]
    return "\n".join(l)


def _texte_suite(chat_id: str, leaf: dict, jobs: list, c: dict) -> str:
    l = [f"{SUITE_PREFIX} ({c.get('suites', 0)}/{MAX_SUITES}) — la création que tu as lancée est terminée. L'utilisateur n'est "
         "peut-être pas devant son écran : continue SANS lui demander de confirmation, jusqu'au résultat final."]
    for j in jobs:
        n = len(j.get("fichiers", []))
        if j.get("etat") == "termine":
            if j.get("type") == "design":
                caps = [f for f in j.get("fichiers", []) if f.endswith(".png")]
                l.append(f"• DESIGN {j['id']} ({j.get('modele', '')}) : prêt — http://localhost:9090/creation/voir/{j['id']} ; captures à regarder : "
                         + ", ".join(caps) + (f" ; erreurs console du rendu : {j['erreurs_rendu'][:5]}" if j.get("erreurs_rendu") else ""))
                continue
            l.append(f"• {j['id']} ({j.get('modele', '')}) : prête — http://localhost:9090/creation/voir/{j['id']}"
                     + (f" ; variantes « {j['id']}#1 » à « {j['id']}#{n} »" if n > 1 else ""))
        else:
            l.append(f"• {j['id']} : ÉCHEC — {j.get('erreur', '')[:300]}")
    demande = _demande_origine(chat_id, leaf)
    if demande:
        l += ["", "Demande d'origine de l'utilisateur (relis-la mot à mot) :", "« " + demande[:2500] + " »"]
    plan = _plan_texte(c.get("plan_id"))
    if plan:
        l += ["", plan]
    consignes = c.pop("consignes_mobile", [])
    if consignes:
        l += ["", "📱 CONSIGNES ENVOYÉES DEPUIS LE TÉLÉPHONE pendant la génération (prioritaires, à appliquer) :"] + [f"  – {x}" for x in consignes]
    l += ["", "Ce que tu fais maintenant, dans l'ordre :",
          "1. Regarde CHAQUE résultat avec la vision (describe_image), en posant des questions précises sur chaque exigence "
          "(pas « décris l'image » : « la main a-t-elle cinq doigts ? », « le haut du boîtier est-il visible ? »…).",
          "2. Relis la demande ci-dessus phrase par phrase et ton plan ; analyse le résultat sous plusieurs angles : ce qui "
          "est demandé, ce qui ne devait PAS changer, proportions, cohérence de lumière et de style, défauts visibles.",
          "3. Mets le plan à jour (plan_creation_maj) avec ce que tu as VU ; choisis la meilleure variante.",
          "4. S'il reste un écart : corrige-le par une retouche locale ciblée (retoucher_zone / harmoniser_atelier), en le "
          "disant en une phrase ; sinon passe à l'étape suivante du plan.",
          "5. Quand toutes les exigences sont vérifiées : verrouille ce qui est réussi, donne le lien final et un bilan "
          "honnête (ce qui est fait, ce qui ne l'est pas)."]
    planches = [j for j in jobs if j.get("croquis") and j.get("etat") == "termine"]
    if planches and consignes:
        l += ["", "⚠️ CROQUIS : applique UNIQUEMENT les consignes du téléphone ci-dessus. Ne finalise aucun croquis et "
              "n'en choisis aucun que l'utilisateur n'a pas désigné lui-même."]
    elif planches and not CHOIX_CROQUIS_RE.search(demande):
        # Les croquis servent à ce que la PERSONNE choisisse : ne jamais en finaliser un à sa place (incident du 06/11 :
        # Qwen a finalisé le n°1 pendant que l'utilisateur retouchait le n°4 → « mon chat a complètement changé »)
        l += ["", "⚠️ EXCEPTION CROQUIS — elle passe AVANT les étapes ci-dessus : " + ", ".join(j["id"] for j in planches)
              + " est une planche de CROQUIS. Regarde chaque croquis avec la vision, présente-les numérotés (1 phrase "
              "chacun, avec le lien) et ARRÊTE-TOI : c'est à l'utilisateur de choisir. N'appelle PAS finaliser_croquis, "
              "ne lance aucune retouche et ne choisis pas à sa place. Termine par : « Dis-moi le numéro à finaliser, ou "
              "ce que tu veux changer. »"]
    if any(j.get("type") == "design" for j in jobs):
        l.append("Pour un DESIGN : regarde les deux captures (bureau et téléphone) avec la vision, vérifie chaque écran, chaque "
                 "fonction et le style demandés, puis corrige avec design_retoucher(design, consigne) — pas retoucher_zone. "
                 "Erreurs console = à corriger en priorité. Lis aussi son DESIGN.md (design_charte) : contrastes ❌/⚠️ "
                 "mesurés et couleurs hors jetons sont des défauts du design à corriger par design_retoucher.")
    if not plan:
        l.append("(Pas de plan enregistré : si le travail compte plusieurs étapes, crée-le d'abord avec plan_creation.)")
    return "\n".join(l)


# ---- machine distante ---------------------------------------------------------------------------

def _reachable(host: str, port: int = 22) -> bool:
    try:
        with socket.create_connection((host, port), timeout=4):
            return True
    except OSError:
        return False


def _waiting_host(leaf: dict) -> str | None:
    lines = [l for l in _final_text(leaf).strip().splitlines() if l.strip()]
    m = WAIT_MARKER_RE.match(lines[-1]) if lines else None
    if m:
        return m.group(1)
    if not UNREACHABLE_WORDS_RE.search(leaf["content"][-1500:]):
        return None
    outputs = [o for o in leaf["output"] if isinstance(o, dict) and o.get("type") == "function_call_output"][-4:]
    for o in reversed(outputs):
        found = SSH_DOWN_RE.search(json.dumps(o.get("output"), ensure_ascii=False))
        if found:
            return found.group(1)
    return None


# ---- boucle -------------------------------------------------------------------------------------

def _owui_check() -> None:
    try:
        ok = requests.get(f"{OWUI_URL}/health", timeout=5).ok
    except Exception:  # noqa: BLE001
        ok = False
    if ok and not _owui["up"]:
        _owui["restarted_at"] = time.time()
        log.info("Open WebUI de nouveau disponible")
    _owui["up"] = ok


def _owui_started_at() -> float:
    """Heure de démarrage du conteneur Open WebUI (un redémarrage annule les tours en cours, qui
    ressemblent alors à un Stop volontaire)."""
    if time.time() - _owui.get("started_checked", 0) > 30:
        _owui["started_checked"] = time.time()
        try:
            out = subprocess.run(["podman", "inspect", "open-webui", "--format", "{{.State.StartedAt.Unix}}"],
                                 capture_output=True, text=True, timeout=10).stdout.strip()
            _owui["started_at"] = float(out)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return max(_owui.get("started_at", 0), _owui["restarted_at"])


def _final_text(leaf: dict) -> str:
    msgs = [o for o in leaf["output"] if isinstance(o, dict) and o.get("type") == "message"]
    if not msgs:
        return leaf["content"]
    return "".join(p.get("text", "") for p in (msgs[-1].get("content") or []) if isinstance(p, dict))


def _annonce_sans_action(leaf: dict) -> str | None:
    """La dernière phrase du tour annonce une action (« je construis maintenant… ») sans attendre l'utilisateur, et
    AUCUN outil n'a été appelé après le dernier texte : renvoie cette phrase, sinon None."""
    out = [o for o in leaf["output"] if isinstance(o, dict)]
    if out and out[-1].get("type") in ("function_call", "function_call_output"):
        return None
    lignes = [l.strip() for l in _final_text(leaf).strip().splitlines() if l.strip()]
    if not lignes:
        return None
    if ANNONCE_ATTENTE_RE.search(lignes[-1]):
        return None
    phrases = [p.strip() for p in re.split(r"(?<=[.!…])\s+", lignes[-1]) if p.strip()]
    fin = " ".join(phrases[-2:])
    if ANNONCE_RE.search(fin):
        return fin[:200]
    # l'annonce peut être un peu plus haut, suivie d'un « rappel » ou d'une remarque (09/11 : « Ce que je fais
    # maintenant : montage dans Blender… » puis « Rappel honnête : … » en dernière ligne → non vu, Qwen arrêté)
    for l in reversed(lignes[-6:-1]):
        m = ANNONCE_FORTE_RE.search(l)
        if m:
            return l[max(0, m.start() - 20):][:200]
    return None


def _was_cancelled(leaf: dict) -> bool:
    return any(isinstance(o, dict) and o.get("status") == "incomplete" for o in leaf["output"][-6:])


def _handle(chat_id: str, c: dict) -> None:
    leaf = _leaf(chat_id)
    if not leaf or leaf["role"] != "assistant":
        return
    uid = c.get("uid") or leaf["uid"]
    c["uid"] = uid
    now = time.time()
    updated = _ts(leaf["updated_at"])

    if c.get("state") == "attente_machine" and c.get("handled_leaf") == leaf["id"]:
        host = c.get("wait_host")
        if now - c.get("wait_check", 0) >= 30:
            c["wait_check"] = now
            if _reachable(host):
                _notify(uid, "🔁 Machine revenue — Qwen reprend", f"{host} répond de nouveau : « {leaf['title']} » reprend.",
                        chat_id)
                _resume(chat_id, uid, f"la machine {host} répond de nouveau")
            elif now - c["since"] > MACHINE_WAIT_MAX_S:
                _set(c, "bloqué", f"{host} injoignable depuis 72 h")
                _notify(uid, "⚠️ Travail en pause", f"{host} est injoignable depuis 72 h. Relance-le quand elle revient.",
                        chat_id, reply=True)
        return

    if c.get("state") == "attente_creation" and c.get("handled_leaf") == leaf["id"]:
        jobs = [_job(j) for j in c.get("creations", [])]
        if any(j and j.get("etat") in ("en_attente", "en_cours") for j in jobs):
            return
        if (CREATION_DIR / "pause_ia.json").exists() or not _qwen_pret():
            return   # Qwen n'est pas encore rechargé après la création
        if c.get("pause_auto"):
            if c.get("label") != "En pause (depuis le téléphone)":
                _set(c, "attente_creation", "En pause (depuis le téléphone)")
            return
        finis = [j for j in jobs if j]
        _notifier_creations(uid, chat_id, leaf, finis, c)
        c["suites"] = c.get("suites", 0) + 1
        post_message(chat_id, uid, _texte_suite(chat_id, leaf, finis, c))
        return

    if c.get("state") == "attente_outil" and c.get("handled_leaf") == leaf["id"]:
        if redemarrage_en_attente() or not _owui["up"] or not _qwen_pret():
            return
        c["reprises_outil"] = c.get("reprises_outil", 0) + 1
        _resume(chat_id, uid, "l'outil que tu as activé est maintenant disponible (Open WebUI a redémarré). "
                "Sers-t'en directement")
        return

    if c.get("state") == "relance_prevue" and c.get("handled_leaf") == leaf["id"]:
        if now >= c.get("retry_at", 0):
            _resume(chat_id, uid, c.get("retry_why", "le tour précédent a échoué"))
        return

    if not leaf["done"]:
        # Travail en cours… ou tour planté sans plus aucune tâche derrière.
        if (c.get("posted_at", 0) > now - STALL_S or now - updated < STALL_S or not _owui["up"]
                or c.get("user_stop_at", 0) > max(now - 600, _ts(leaf["created_at"]))):   # Stop demandé : pas de relance
            pass
        else:
            tasks = _active_tasks(chat_id, uid)
            if tasks == []:
                log.warning("Tour planté dans %s (plus de tâche Open WebUI) — relance", chat_id)
                c["handled_leaf"] = leaf["id"]
                _notify(uid, "🔁 Travail interrompu — reprise automatique",
                        f"« {leaf['title']} » s'était arrêté (redémarrage ou coupure). Qwen reprend côté serveur.", chat_id)
                _resume(chat_id, uid, "le tour précédent a été coupé (redémarrage ou coupure)")
                return
        if c.get("user_stop_at", 0) > max(now - 600, _ts(leaf["created_at"])):   # Stop sur ce tour-ci
            if c.get("state") != "arrêté":
                _set(c, "arrêté", "Arrêté par toi")
            return
        if c.get("state") != "travaille":
            c.setdefault("turn_start", _ts(leaf["created_at"]))
            _set(c, "travaille", "Qwen travaille")
        lp = c.get("last_ping", 0)
        if (lp and lp >= c.get("turn_start", now) - 30 and now - lp > DEVICE_LOST_S
                and not c.get("device_lost_notified")):
            c["device_lost_notified"] = True
            _notify(uid, "📡 Appareil déconnecté — Qwen continue",
                    f"Ton appareil ne répond plus, mais « {leaf['title']} » continue sur le serveur. "
                    "Je te préviens quand c'est fini.", chat_id)
        return

    if c.get("handled_leaf") == leaf["id"]:
        if c.get("state") == "travaille" and now - c.get("last_call", 0) > STALL_S:
            _set(c, "terminé", "Travail terminé")
        return
    c["handled_leaf"] = leaf["id"]
    duration = updated - c.get("turn_start", _ts(leaf["created_at"]))

    stopped = _was_cancelled(leaf)
    started = _owui_started_at()
    restart_during = bool(started) and -30 < started - updated < 300
    if stopped and (c.get("user_stop_at", 0) > now - 600 or not restart_during):
        _set(c, "arrêté", "Arrêté par toi")
        c["errors"] = 0
        return

    error = leaf["error"] or ORCH_ERROR_RE.match(_final_text(leaf).strip())
    if stopped or error:
        why = "Open WebUI a redémarré pendant le travail" if stopped else "le tour précédent s'est terminé sur une erreur"
        n = c.get("errors", 0)
        if n >= len(ERROR_BACKOFF_S):
            _set(c, "bloqué", "Bloqué après 3 relances")
            _notify(uid, "⚠️ Qwen est bloqué", f"« {leaf['title']} » échoue encore après {n} relances automatiques. "
                    "Il faut que tu regardes.", chat_id, reply=True, priority=4)
            return
        c["errors"] = n + 1
        delay = ERROR_BACKOFF_S[n]
        _set(c, "relance_prevue", f"Reprise automatique dans {delay // 60 or delay} {'min' if delay >= 60 else 's'}",
             retry_at=now + delay, retry_why=why)
        log.info("Erreur dans %s → relance %d/%d dans %ds", chat_id, n + 1, len(ERROR_BACKOFF_S), delay)
        return

    c["errors"] = 0
    host = _waiting_host(leaf)
    if host:
        _set(c, "attente_machine", f"En attente de {host}", wait_host=host, wait_check=now)
        _notify(uid, "⏳ Machine injoignable — Qwen attend",
                f"{host} ne répond plus. Qwen a avancé côté serveur sur « {leaf['title']} » et reprendra tout seul "
                "dès qu'elle revient.", chat_id)
        return

    if _outil_active_ce_tour(leaf) and c.get("reprises_outil", 0) < 3:
        _set(c, "attente_outil", "Attend que l'outil activé soit disponible, puis reprend tout seul")
        return

    if "```askuser" in leaf["content"]:
        _set(c, "question", "Qwen attend ta réponse")
        return  # la question part déjà sur ntfy (askuser_relay) ; sa réponse est livrée plus bas

    ids, plan = _creations_du_tour(leaf)
    if plan:
        c["plan_id"] = plan
    # Lien de création INVENTÉ : Qwen écrit « c'est lancé : /creation/voir/<id> » sans avoir appelé l'outil (vu le
    # 08/11 : id daté de 21:07 donné à 20:59, rien en file). On le lui renvoie aussitôt, sous les yeux de l'utilisateur.
    fantomes = [j for j in ids if _job(j) is None]
    ids = [j for j in ids if j not in fantomes]
    if fantomes:
        n = c.get("fantomes", 0)
        log.warning("Lien de création inventé dans %s (%d/%d) : %s", chat_id, n + 1, MAX_ANNONCES, fantomes)
        if n < MAX_ANNONCES:
            c["fantomes"] = n + 1
            post_message(chat_id, uid, f"{RESUME_PREFIX} — ⚠️ LIEN INVENTÉ : la création {', '.join(fantomes)} N'EXISTE PAS. "
                         "Aucun outil ne l'a renvoyée : tu n'as rien lancé, et l'utilisateur a reçu un faux lien.\n"
                         "Dis-le-lui en une phrase, puis appelle VRAIMENT l'outil de création maintenant et ne donne que le "
                         "lien exact renvoyé par l'outil (jamais un identifiant écrit de mémoire ou deviné). Si tu ne peux pas "
                         "lancer l'outil, dis-le honnêtement.")
            return
        _notify(uid, "⚠️ Qwen invente des liens", f"« {leaf['title']} » : il a encore donné un lien de création qui "
                f"n'existe pas ({fantomes[0]}), après {n} rappels. Rien n'est lancé : regarde la conversation.",
                chat_id, reply=True, priority=4)
    for j in ids:
        _marquer_job(j, chat_id, uid)
    attente = [j for j in ids if (_job(j) or {}).get("etat") in ("en_attente", "en_cours")]
    if attente and _prefs(uid)["suite_auto"]:
        if c.get("suites", 0) >= MAX_SUITES:
            _set(c, "terminé", f"Arrêt après {MAX_SUITES} étapes automatiques")
            _notify(uid, f"⏸️ Qwen a enchaîné {MAX_SUITES} étapes", f"« {leaf['title']} » : je ne le relance plus tout seul. "
                    "Regarde où il en est et dis-lui de continuer si besoin.", chat_id, reply=True, priority=4)
            return
        _set(c, "attente_creation", f"Attend la création {attente[0][-6:]} puis reprend tout seul", creations=attente)
        return

    annonce = None if attente else _annonce_sans_action(leaf)
    if annonce and c.get("annonces", 0) < MAX_ANNONCES:
        c["annonces"] = c.get("annonces", 0) + 1
        log.info("Annonce sans action dans %s (%d/%d) : %s", chat_id, c["annonces"], MAX_ANNONCES, annonce)
        post_message(chat_id, uid, f"{RESUME_PREFIX} — tu as terminé ton tour sur « {annonce} » mais tu n'as appelé AUCUN "
                     "outil : rien n'a été fait.\nFais-le MAINTENANT : appelle directement les outils (écrire les fichiers, "
                     "compiler, lancer…). Ne refais pas toute la conception — elle est dans ta réflexion précédente ; "
                     "écris fichier par fichier. Si un outil nécessaire est désactivé, active-le (outil Méta) ou dis "
                     "précisément lequel manque. Ne termine pas ton tour par une annonce : soit tu agis, soit tu poses une "
                     "question, soit tu fais le bilan de ce qui est FAIT.")
        return
    if annonce:
        log.warning("Annonce sans action dans %s : %d relances déjà faites, on laisse la main", chat_id, MAX_ANNONCES)
        _notify(uid, "⚠️ Qwen annonce sans agir", f"« {leaf['title']} » : il a encore fini sur « {annonce} » sans rien "
                "faire, après 2 relances. Regarde la conversation.", chat_id, reply=True)

    _set(c, "terminé", "Travail terminé")
    if duration >= LONG_TURN_S or c.get("device_lost_notified") or c.get("suites"):
        image = _derniere_image(ids) if _prefs(uid)["images"] else None
        dernier = next((jid for jid in reversed(ids) if (_job(jid) or {}).get("etat") == "termine"), None)
        _notify(uid, "✅ Qwen a terminé", f"« {leaf['title']} »\n{_excerpt(leaf['content'])}\n\n"
                "Tu veux lui demander autre chose ?", chat_id, reply=True, attach=image,
                extra_actions=[{"action": "view", "label": LIBELLE_MEDIA.get(_media_de(_job(dernier)), "✏️ Retoucher"),
                                "url": _lien_mobile(_prefs(uid)["jeton"], chat_id, dernier)}]
                if dernier and _base_publique() else None)
        c["suites"] = 0


def _deliver_answers() -> None:
    for key, chat_id, uid in askuser_relay.undelivered(UNDELIVERED_ANSWER_S):
        got = askuser_relay.claim(key)
        if got.get("ok"):
            log.info("Réponse %s livrée côté serveur (aucun onglet ne l'a prise)", key)
            post_message(chat_id, uid, got["answer"])


def _tick() -> None:
    _owui_check()
    if not _owui["up"]:
        return
    now = time.time()
    with _lock:
        for chat_id, uid in _stalled_candidates():
            c = _chat(chat_id)
            c.setdefault("uid", uid)
            c.setdefault("last_call", now)
        for chat_id in list(_state["chats"]):
            c = _state["chats"][chat_id]
            if now - max(c.get("last_call", 0), c.get("since", 0)) > TRACK_FOR_S:
                del _state["chats"][chat_id]
                continue
            try:
                _handle(chat_id, c)
            except Exception:  # noqa: BLE001
                log.exception("Gardien : erreur sur %s", chat_id)
        for tok, t in list(_state["reply_tokens"].items()):
            if now - t["created"] > REPLY_TOKEN_TTL_S:
                del _state["reply_tokens"][tok]
    try:
        _deliver_answers()
    except Exception:  # noqa: BLE001
        log.exception("Gardien : livraison des réponses impossible")
    _save()


def _loop() -> None:
    time.sleep(20)
    while True:
        try:
            _tick()
        except Exception:  # noqa: BLE001
            log.exception("Gardien : tour de boucle en échec")
        time.sleep(TICK_S)


def start() -> None:
    _load()
    threading.Thread(target=_loop, daemon=True, name="gardien").start()
    log.info("Gardien des travaux démarré (%d conversation(s) suivie(s))", len(_state["chats"]))


# ---- page « Lui répondre » (ouverte depuis la notification) -------------------------------------

def reply_page(token: str) -> str | None:
    t = _state["reply_tokens"].get(token)
    if not t:
        return None
    leaf = _leaf(t["chat_id"])
    title = html.escape(leaf["title"] if leaf else "Conversation")
    last = html.escape(_excerpt(leaf["content"], 1200) if leaf else "")
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Répondre à Qwen</title>
<style>
body{{margin:0;background:#0f0f13;color:#e8e8ea;font:16px/1.45 system-ui,sans-serif}}
main{{max-width:560px;margin:0 auto;padding:16px}}
.card{{background:#17171d;border:1px solid #2a2a33;border-radius:14px;padding:14px;margin-bottom:14px}}
.h{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#00d8e0;margin-bottom:6px}}
.last{{font-size:14px;color:#b9b9c2;max-height:40vh;overflow:auto}}
textarea{{width:100%;box-sizing:border-box;min-height:120px;background:#0f0f13;color:#e8e8ea;border:1px solid #33333d;border-radius:10px;padding:10px;font:inherit}}
button{{width:100%;padding:14px;margin-top:10px;border:0;border-radius:12px;background:#00d8e0;color:#041417;font:700 16px system-ui}}
button:disabled{{opacity:.5}} #msg{{margin:12px 0;color:#c9a35a}} .ok{{color:#3fb950!important}}
</style></head><body><main>
<div class="card"><div class="h">{title}</div><div class="last">{last}</div></div>
<form id="f"><textarea id="t" placeholder="Ta demande à Qwen…" required></textarea>
<button id="b" type="submit">Envoyer à Qwen</button></form><div id="msg"></div>
</main><script>
var f=document.getElementById('f'),b=document.getElementById('b'),m=document.getElementById('msg');
f.onsubmit=function(e){{e.preventDefault();b.disabled=true;
 fetch(location.pathname,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{text:document.getElementById('t').value}})}})
 .then(function(r){{return r.json()}}).then(function(d){{m.textContent=d.ok?'✅ Envoyé — Qwen s\\'y remet, je te préviens quand c\\'est fini.':d.error;m.className=d.ok?'ok':'';if(!d.ok)b.disabled=false;}})
 .catch(function(){{m.textContent='Serveur injoignable — réessaie.';b.disabled=false;}});}};
</script></body></html>"""


def reply_from_page(token: str, text: str) -> dict:
    t = _state["reply_tokens"].get(token)
    text = (text or "").strip()[:20000]
    if not t:
        return {"ok": False, "error": "Lien expiré."}
    if not text:
        return {"ok": False, "error": "Écris quelque chose."}
    leaf = _leaf(t["chat_id"])
    if leaf and not leaf["done"]:
        return {"ok": False, "error": "Qwen est encore en train de travailler sur cette conversation."}
    if not post_message(t["chat_id"], t["uid"], text):
        return {"ok": False, "error": "Envoi impossible pour le moment."}
    return {"ok": True}
