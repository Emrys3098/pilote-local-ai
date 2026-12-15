"""Server side of Qwen/DeepSeek multiple-choice questions ("askuser" blocks).

- Every askuser block that leaves the orchestrator is registered as a pending question with a
  deadline (5 min by default), tagged with the Open WebUI account that asked for it. Its key is
  computed exactly like the browser's (see CHAT_UX_JS), so the popup and the server agree on which
  question is which.
- Notifications are strictly per account: each friend has their own private ntfy room
  ("<Pseudo>-fedora-IA-locale-evo-X3-<random>") created on request through Qwen's tool; the owner
  (and only the owner) falls back to Vigie's topic. Nobody ever receives someone else's questions,
  and only the owner gets temperature/health messages (those are Vigie's, not this module's).
- Replies are read ONLY from separate, random, secret ntfy reply topics, one per account: Qwen has
  real tools, so an answer channel anyone could guess would be a way to inject instructions. A
  reply only ever answers questions of the account owning that reply topic.
- Answers come from the popup (web), ntfy (phone) or the deadline (recommended options). The
  browser polls /askuser/state and claims a remote/auto answer once before sending it to the chat.
"""
import html
import json
import logging
import subprocess
import re
import secrets
import string
import threading
import time
import unicodedata
from pathlib import Path

import requests

log = logging.getLogger("askuser")

CONFIG_FILE = Path(__file__).with_name("askuser.json")
VIGIE_CONFIG_URL = "http://127.0.0.1:9191/api/config"
PUBLIC_NTFY_SERVER = "https://ntfy.sh"
OWNER_ID = "00000000-0000-0000-0000-000000000000"  # compte Open WebUI « user » (propriétaire de la machine)
ROOM_SUFFIX = "-fedora-IA-locale-evo-X3-"
ROOM_RANDOM_LEN = 12
DEFAULT_TIMEOUT_S = 300
FORGET_AFTER_S = 24 * 3600
REC_RE = re.compile(r"\s*\((recommandé|recommandée|recommended)\)\s*$", re.IGNORECASE)
BLOCK_RE = re.compile(r"```askuser[^\n]*\n(.*?)```", re.DOTALL)

_lock = threading.Lock()
_cfg_lock = threading.RLock()
_pending: dict[str, dict] = {}
_started = False
_subs_generation = 0


def _random_token(n: int) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def _load_config() -> dict:
    with _cfg_lock:
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            cfg = {}
        changed = False
        if not cfg.get("reply_topic"):
            cfg["reply_topic"] = "ia-reponses-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y").lower()
            changed = True
        for k, v in (("timeout_s", DEFAULT_TIMEOUT_S), ("enabled", True), ("users", {}), ("proposed", []), ("prefs", {})):
            if k not in cfg:
                cfg[k] = v
                changed = True
        if changed or not CONFIG_FILE.exists():
            _save_config(cfg)
        return cfg


def _save_config(cfg: dict) -> None:
    with _cfg_lock:
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(CONFIG_FILE)


def _vigie_ntfy() -> tuple[str, str, str] | None:
    try:
        n = requests.get(VIGIE_CONFIG_URL, timeout=5).json().get("ntfy", {})
    except Exception:  # noqa: BLE001
        return None
    if not n.get("enabled") or not n.get("topic"):
        return None
    return n.get("server", PUBLIC_NTFY_SERVER).rstrip("/"), n["topic"], n.get("token", "")


def _ntfy_target(uid: str | None) -> tuple[str, str, str] | None:
    """(server, notify topic, token) for THIS account: its own room if it has one, else Vigie's
    topic for the owner only. Unknown account → no notification at all."""
    if uid:
        u = _load_config()["users"].get(uid)
        if u:
            return (PUBLIC_NTFY_SERVER, u["topic"], "") if u.get("enabled", True) else None
    return _vigie_ntfy() if uid == OWNER_ID else None


def _reply_topic(uid: str | None) -> tuple[str, str] | None:
    """(server, secret reply topic) for this account."""
    cfg = _load_config()
    u = cfg["users"].get(uid) if uid else None
    if u:
        return PUBLIC_NTFY_SERVER, u["reply_topic"]
    if uid == OWNER_ID:
        v = _vigie_ntfy()
        return (v[0], cfg["reply_topic"]) if v else None
    return None


# ---- key: must match the browser exactly ---------------------------------------------------

def normalize(spec: dict) -> list[dict]:
    qs = spec.get("questions") if isinstance(spec.get("questions"), list) else [spec]
    out = []
    for q in qs[:4]:
        opts = []
        for o in q.get("options") or []:
            if isinstance(o, str):
                # Old style "Label — description" (same split as normalizeSpec in the browser).
                head, sep, tail = o.partition(" — ")
                if not sep or not head:
                    head, tail = o, ""
                label, desc = REC_RE.sub("", head), REC_RE.sub("", tail)
                rec = bool(REC_RE.search(head) or REC_RE.search(o))
            else:
                raw = str(o.get("label") or o.get("titre") or o.get("option") or "")
                label, desc = REC_RE.sub("", raw), str(o.get("description") or "")
                rec = bool(o.get("recommande") or o.get("recommandé") or o.get("recommended") or REC_RE.search(raw))
            if label:
                opts.append({"label": label, "description": desc, "rec": rec})
        question = str(q.get("question") or "")
        if question or opts:
            out.append({"question": question, "header": str(q.get("header") or q.get("titre") or ""),
                        "multi": bool(q.get("multi") or q.get("multiple")), "options": opts})
    return out


def question_key(questions: list[dict]) -> str:
    canonical = "\u0003".join(q["question"] + "\u0001" + "\u0002".join(o["label"] for o in q["options"]) for q in questions)
    h = 0
    units = canonical.encode("utf-16-le")
    for i in range(0, len(units), 2):
        h = (((h << 5) - h) + int.from_bytes(units[i:i + 2], "little")) & 0xFFFFFFFF
    if h >= 0x80000000:
        h -= 0x100000000
    return f"ai-askuser-{h}"


def _parse_block(raw: str) -> list[dict] | None:
    for candidate in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            return normalize(json.loads(candidate))
        except (ValueError, AttributeError, TypeError):
            continue
    return None


# ---- answers ------------------------------------------------------------------------------------

def _recommended_answer(questions: list[dict]) -> str:
    parts = []
    for q in questions:
        picks = [o["label"] for o in q["options"] if o["rec"]] or [o["label"] for o in q["options"][:1]]
        if not q["multi"]:
            picks = picks[:1]
        ans = ", ".join(picks)
        parts.append(ans if len(questions) == 1 else f"{q['header'] or q['question']} : {ans}")
    return "\n".join(parts)


def _answer_from_reply(text: str, questions: list[dict]) -> str | None:
    """'2', '1 et 3', '1,3', 'Autre : je veux…' ; several questions: one line (or ';') per question."""
    chunks = [c.strip() for c in re.split(r"[;\n]", text) if c.strip()]
    if len(questions) > 1 and len(chunks) != len(questions):
        return None
    if len(questions) == 1:
        chunks = [text.strip()]
    parts = []
    for q, chunk in zip(questions, chunks):
        chunk = re.sub(r"^q?\d+\s*[:=)]\s*(?=\S)", "", chunk, flags=re.IGNORECASE) if len(questions) > 1 else chunk
        other = re.match(r"(?is)^\s*(?:autre|other)\s*[:\-–]?\s*(.+)$", chunk)
        if other:
            ans = other.group(1).strip()
        else:
            nums = [int(n) for n in re.findall(r"\d+", chunk)]
            if not nums or any(n < 1 or n > len(q["options"]) for n in nums):
                return None
            if not q["multi"]:
                nums = nums[:1]
            ans = ", ".join(q["options"][n - 1]["label"] for n in dict.fromkeys(nums))
        parts.append(ans if len(questions) == 1 else f"{q['header'] or q['question']} : {ans}")
    return "\n".join(parts)


def _publish(target: tuple[str, str, str], title: str, body: str, actions: list[dict] | None = None,
             priority: int = 4, tags: list[str] | None = None, click: str | None = None, attach: str | None = None) -> bool:
    server, topic, token = target
    payload = {"topic": topic, "title": title, "message": body, "priority": priority, "tags": tags or ["question"]}
    if actions:
        payload["actions"] = actions
    if click:
        payload["click"] = click
    if attach:   # lien (privé, réseau Tailscale) : c'est le téléphone qui télécharge l'image, pas ntfy.sh
        payload["attach"] = attach
        payload["filename"] = attach.rsplit("/", 1)[-1].split("?")[0] or "image.png"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = requests.post(server, data=json.dumps(payload).encode(), headers=headers, timeout=10)
        r.raise_for_status()
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("ntfy : envoi impossible : %s", e)
        return False


# ---- English for accounts set to English with 🌐 FR|EN (i18n/langues.json) — French texts unchanged ----

_LANGS_FILE = Path(__file__).resolve().parent / "i18n" / "langues.json"
_WEBUI_DB = "/home/user/data/open-webui/webui.db"
_EN_TEXTS = [
    ("❓ Qwen te pose une question", "❓ Qwen has a question for you"),
    ("⏱ Réponse automatique appliquée", "⏱ Automatic answer applied"),
    ("Sans réponse de ta part, Qwen continue avec :", "No answer from you, Qwen goes on with:"),
    ("Aucune question en attente", "No pending question"),
    ("Cette réponse n'a été appliquée à rien (déjà répondue ou expirée).",
     "This reply was not applied to anything (already answered or expired)."),
    ("Réponse non comprise", "Answer not understood"),
    ("Exemples : 2 · 1 et 3 · Autre : ta réponse", "Examples: 2 · 1 and 3 · Other: your answer"),
    ("(plusieurs questions : une ligne ou un ; par question)", "(several questions: one line or one ; per question)"),
    ("✅ Réponse transmise à Qwen", "✅ Answer sent to Qwen"),
    (" (recommandé)", " (recommended)"),
    ("(plusieurs réponses possibles)", "(several answers allowed)"),
    ("Touche la notification pour répondre (choix multiple, plusieurs questions, Autre…).",
     "Tap the notification to answer (multiple choice, several questions, Other…)."),
    ("Ou réponds dans le canal de réponse : 2 · 1 et 3 · Autre : …", "Or reply in the reply channel: 2 · 1 and 3 · Other: …"),
    ("Ou réponds une ligne par question dans le canal de réponse, ex. : 2 ; 1 et 3 ; Autre : …",
     "Or reply one line per question in the reply channel, e.g.: 2 ; 1 and 3 ; Other: …"),
    ("🔔 Test des notifications", "🔔 Notification test"),
    ("Ça marche : tu recevras ici les questions que Qwen te pose pendant tes travaux (et uniquement les tiennes).",
     "It works: you will receive here the questions Qwen asks you during your work (and only yours)."),
    ("🔔 Salon créé", "🔔 Room created"),
    ("📝 Répondre", "📝 Answer"),
]
_EN_PATTERNS = [
    (re.compile(r"Sans réponse dans (\d+) min, Qwen applique la réponse recommandée\."),
     r"No answer within \1 min: Qwen applies the recommended answer."),
    (re.compile(r"Bienvenue (.+?) : ce salon est à toi\. Tu recevras ici les questions de Qwen et les fins de génération\."),
     r"Welcome \1: this room is yours. You will receive here Qwen's questions and the end of your generations."),
]


def _lang(uid: str | None) -> str:
    try:
        prefs = json.loads(_LANGS_FILE.read_text())
    except (OSError, ValueError):
        return "fr"
    email = ""
    if uid:
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{_WEBUI_DB}?mode=ro", uri=True, timeout=2)
            row = con.execute("select email from user where id = ?", (uid,)).fetchone()
            con.close()
            email = (row[0] or "").lower() if row else ""
        except Exception:  # noqa: BLE001
            email = ""
    return prefs.get(email, prefs.get("", "fr")) if email else prefs.get("", "fr")


def _en(text: str) -> str:
    for fr, en in _EN_TEXTS:
        text = text.replace(fr, en)
    for rx, en in _EN_PATTERNS:
        text = rx.sub(en, text)
    return text


def _localize(uid: str | None, title: str, body: str, actions: list[dict] | None):
    if _lang(uid) != "en":
        return title, body, actions
    return _en(title), _en(body), [a | {"label": _en(a["label"])} for a in actions] if actions else actions


def _notify(uid: str | None, title: str, body: str, actions: list[dict] | None = None, priority: int = 4,
            click: str | None = None, attach: str | None = None) -> None:
    target = _ntfy_target(uid)
    if target:
        title, body, actions = _localize(uid, title, body, actions)
        _publish(target, title, body, actions, priority, click=click, attach=attach)


def _notify_question(uid: str | None, short_id: str, questions: list[dict], deadline: float, page_token: str) -> None:
    if not _ntfy_target(uid):
        return
    reply = _reply_topic(uid)
    lines = []
    for qi, q in enumerate(questions, 1):
        if len(questions) > 1:
            lines.append(f"Q{qi}. {q['header'] + ' — ' if q['header'] else ''}{q['question']}")
        else:
            lines.append(q["question"])
        for i, o in enumerate(q["options"], 1):
            lines.append(f"  {i}. {o['label']}{' (recommandé)' if o['rec'] else ''}")
        lines.append("  (plusieurs réponses possibles)" if q["multi"] else "")
    minutes = max(1, round((deadline - time.time()) / 60))
    page = _page_url(page_token)
    how = ("Touche la notification pour répondre (choix multiple, plusieurs questions, Autre…)." if page else "")
    how += ("\nOu réponds dans le canal de réponse : 2 · 1 et 3 · Autre : …" if len(questions) == 1
            else "\nOu réponds une ligne par question dans le canal de réponse, ex. : 2 ; 1 et 3 ; Autre : …")
    body = "\n".join(l for l in lines if l is not None) + f"\n\n{how}\nSans réponse dans {minutes} min, Qwen applique la réponse recommandée."
    actions = []
    if page:
        actions.append({"action": "view", "label": "📝 Répondre", "url": page, "clear": True})
    if len(questions) == 1 and not questions[0]["multi"] and reply:
        server, reply_topic = reply
        q = questions[0]
        ordered = sorted(range(len(q["options"])), key=lambda i: not q["options"][i]["rec"])[:3 - len(actions)]
        for i in ordered:
            label = q["options"][i]["label"]
            actions.append({"action": "http", "label": f"{i + 1}. {label}"[:40], "url": f"{server}/{reply_topic}",
                            "method": "POST", "body": f"#{short_id} {i + 1}", "clear": True})
    _notify(uid, "❓ Qwen te pose une question", body.strip(), actions, click=page)


def register_text(text: str, uid: str | None = None, chat_id: str | None = None) -> None:
    """Register every complete askuser block found in a model answer given to account `uid`."""
    if not text or "```askuser" not in text or not _load_config().get("enabled", True):
        return
    for m in BLOCK_RE.finditer(text):
        questions = _parse_block(m.group(1))
        if not questions:
            continue
        key = question_key(questions)
        with _lock:
            if key in _pending:
                continue
            deadline = time.time() + get_timeout(uid)
            short_id = secrets.token_hex(2)
            page_token = secrets.token_urlsafe(16)
            _pending[key] = {"questions": questions, "created": time.time(), "deadline": deadline, "short_id": short_id,
                             "answer": None, "source": None, "claimed": False, "uid": uid, "page_token": page_token,
                             "chat_id": chat_id}
        log.info("Question enregistrée %s (#%s, compte %s), réponse auto dans %ds", key, short_id, uid or "inconnu",
                 int(deadline - time.time()))
        threading.Thread(target=_notify_question, args=(uid, short_id, questions, deadline, page_token), daemon=True).start()


def close_answered_in_chat(messages: list[dict]) -> None:
    """A question followed by a user message in the conversation is answered, whatever the way
    (popup, typed reply…): stop its countdown so no automatic answer is sent on top of it."""
    for i, m in enumerate(messages[:-1]):
        content = m.get("content") if m.get("role") == "assistant" else None
        if not isinstance(content, str) or "```askuser" not in content:
            continue
        if not any(n.get("role") == "user" for n in messages[i + 1:]):
            continue
        for block in BLOCK_RE.finditer(content):
            questions = _parse_block(block.group(1))
            if not questions:
                continue
            with _lock:
                p = _pending.get(question_key(questions))
                if p and p["answer"] is None:
                    p.update(answer="(répondu dans la conversation)", source="chat", claimed=True)
                    log.info("Question %s : répondue directement dans la conversation", question_key(questions))


def state(key: str) -> dict:
    with _lock:
        p = _pending.get(key)
        if not p:
            return {"known": False}
        return {"known": True, "deadline": p["deadline"], "now": time.time(), "answer": p["answer"],
                "source": p["source"], "claimed": p["claimed"]}


def answer_from_web(key: str, answer: str) -> dict:
    with _lock:
        p = _pending.get(key)
        if p and p["answer"] is None:
            p.update(answer=answer, source="web", claimed=True)
    return {"ok": True}


def claim(key: str) -> dict:
    """First browser to claim a remote/automatic answer sends it; the others just show it."""
    with _lock:
        p = _pending.get(key)
        if not p or p["answer"] is None or p["claimed"]:
            return {"ok": False}
        p["claimed"] = True
        text = p["answer"]
        if p["source"] == "auto":
            text += "\n(réponse appliquée automatiquement : option recommandée, l'utilisateur n'a pas répondu à temps)"
        return {"ok": True, "answer": text, "source": p["source"]}


def _resolve_remote(key: str, answer: str, source: str) -> bool:
    with _lock:
        p = _pending.get(key)
        if not p or p["answer"] is not None:
            return False
        p.update(answer=answer, source=source, resolved_at=time.time())
        return True


def undelivered(min_age_s: float) -> list[tuple[str, str, str]]:
    """Réponses (téléphone, délai écoulé) qu'aucun onglet n'a récupérées : le gardien les livre
    lui-même dans la conversation, côté serveur."""
    now = time.time()
    with _lock:
        return [(k, p["chat_id"], p["uid"]) for k, p in _pending.items()
                if p["answer"] is not None and not p["claimed"] and p.get("chat_id") and p.get("uid")
                and now - p.get("resolved_at", now) >= min_age_s]


def _deadline_loop() -> None:
    while True:
        time.sleep(5)
        now = time.time()
        expired = []
        with _lock:
            for key, p in list(_pending.items()):
                if p["answer"] is None and now >= p["deadline"]:
                    expired.append((key, p))
                if now - p["created"] > FORGET_AFTER_S:
                    del _pending[key]
        for key, p in expired:
            ans = _recommended_answer(p["questions"])
            if _resolve_remote(key, ans, "auto"):
                log.info("Question %s : délai écoulé, réponse recommandée appliquée", key)
                _notify(p.get("uid"), "⏱ Réponse automatique appliquée",
                        f"Sans réponse de ta part, Qwen continue avec :\n{ans}", priority=3)


# ---- reply channels (one secret topic per account) ---------------------------------------------

def _reply_topics() -> dict[str, tuple[str, str | None]]:
    """reply topic → (server, uid)."""
    cfg = _load_config()
    out = {u["reply_topic"]: (PUBLIC_NTFY_SERVER, uid) for uid, u in cfg["users"].items()}
    v = _vigie_ntfy()
    if v:
        out[cfg["reply_topic"]] = (v[0], OWNER_ID)
    return out


def _subscription_loop(server: str, topics: list[str], generation: int) -> None:
    since = str(int(time.time()))
    url = f"{server}/{','.join(topics)}/json"
    while _subs_generation == generation:
        try:
            with requests.get(url, params={"since": since}, stream=True, timeout=(10, 120)) as r:
                for line in r.iter_lines(decode_unicode=True):
                    if _subs_generation != generation:
                        return
                    if not line:
                        continue
                    msg = json.loads(line)
                    if msg.get("event") != "message":
                        continue
                    since = msg.get("id", since)
                    _handle_reply(msg.get("message", ""), msg.get("topic", ""))
        except Exception as e:  # noqa: BLE001
            log.debug("abonnement ntfy interrompu (%s), reconnexion", e)
            time.sleep(5)


def _reply_supervisor() -> None:
    """(Re)starts one subscription per server whenever the set of reply topics changes."""
    global _subs_generation
    current = None
    while True:
        wanted: dict[str, list[str]] = {}
        for topic, (server, _) in _reply_topics().items():
            wanted.setdefault(server, []).append(topic)
        snapshot = {s: sorted(t) for s, t in wanted.items()}
        if snapshot != current:
            current = snapshot
            _subs_generation += 1
            for server, topics in snapshot.items():
                threading.Thread(target=_subscription_loop, args=(server, topics, _subs_generation),
                                 daemon=True, name="askuser-ntfy").start()
            log.info("Abonnements réponses ntfy : %d canal(aux)", sum(len(t) for t in snapshot.values()))
        time.sleep(30)


def _handle_reply(text: str, topic: str) -> None:
    owner = _reply_topics().get(topic)
    if not owner:
        return
    uid = owner[1]
    text = text.strip()
    target_id = None
    m = re.match(r"^#([0-9a-f]{4})\s*(.*)$", text, re.DOTALL)
    if m:
        target_id, text = m.group(1), m.group(2)
    with _lock:
        open_items = [(k, p) for k, p in _pending.items() if p["answer"] is None and p.get("uid") == uid]
        if target_id:
            open_items = [(k, p) for k, p in open_items if p["short_id"] == target_id]
        open_items.sort(key=lambda kp: kp[1]["created"])
    if not open_items:
        _notify(uid, "Aucune question en attente", "Cette réponse n'a été appliquée à rien (déjà répondue ou expirée).",
                priority=2)
        return
    key, p = open_items[-1]
    ans = _answer_from_reply(text, p["questions"])
    if ans is None:
        _notify(uid, "Réponse non comprise", "Exemples : 2 · 1 et 3 · Autre : ta réponse" +
                ("\n(plusieurs questions : une ligne ou un ; par question)" if len(p["questions"]) > 1 else ""), priority=3)
        return
    if _resolve_remote(key, ans, "ntfy"):
        log.info("Question %s : réponse reçue par ntfy", key)
        _notify(uid, "✅ Réponse transmise à Qwen", ans, priority=2)


# ---- answer page (opened from the notification) -------------------------------------------------
# One unguessable token per question: the page can only answer that one question, so it is not an
# injection channel. Served by the orchestrator on :9090, reachable from the phone over Tailscale/LAN.

_page_base_cache: str | None = None


def _page_url(token: str) -> str | None:
    global _page_base_cache
    base = _load_config().get("page_base") or _page_base_cache
    if not base:
        try:
            ip = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
            _page_base_cache = base = f"http://{ip[0]}:9090" if ip else None
        except Exception:  # noqa: BLE001
            base = None
    return f"{base.rstrip('/')}/askuser/r/{token}" if base else None


def _by_token(token: str) -> tuple[str, dict] | tuple[None, None]:
    with _lock:
        for k, p in _pending.items():
            if token and secrets.compare_digest(p.get("page_token", ""), token):
                return k, p
    return None, None


def format_answer(questions: list[dict], picks: list[list[int]], others: list[str]) -> str | None:
    """Same text as the browser popup: 'A, B' — or 'Header : A, B' one line per question."""
    parts = []
    for qi, q in enumerate(questions):
        idx = [i for i in (picks[qi] if qi < len(picks) else []) if isinstance(i, int) and 0 <= i < len(q["options"])]
        if not q["multi"]:
            idx = idx[:1]
        chosen = [q["options"][i]["label"] for i in dict.fromkeys(idx)]
        other = str(others[qi] if qi < len(others) else "").strip()[:2000]
        if other and (q["multi"] or not chosen):
            chosen.append(other)
        if not chosen:
            return None
        ans = ", ".join(chosen)
        parts.append(ans if len(questions) == 1 else f"{q['header'] or q['question']} : {ans}")
    return "\n".join(parts)


def answer_from_page(token: str, picks: list, others: list) -> dict:
    key, p = _by_token(token)
    if not p:
        return {"ok": False, "error": "Question inconnue ou expirée."}
    if p["answer"] is not None:
        return {"ok": False, "error": "Déjà répondu : " + p["answer"]}
    ans = format_answer(p["questions"], picks if isinstance(picks, list) else [], others if isinstance(others, list) else [])
    if ans is None:
        return {"ok": False, "error": "Choisis au moins une réponse par question."}
    if not _resolve_remote(key, ans, "page"):
        return {"ok": False, "error": "Déjà répondu entre-temps."}
    log.info("Question %s : réponse reçue par la page téléphone", key)
    return {"ok": True, "answer": ans}


def answer_page(token: str, lang: str | None = None) -> str | None:
    key, p = _by_token(token)
    if not p:
        return None
    e = html.escape
    blocks = []
    for qi, q in enumerate(p["questions"]):
        kind = "checkbox" if q["multi"] else "radio"
        rows = []
        for oi, o in enumerate(q["options"]):
            rec = ' <span class="rec">recommandé</span>' if o["rec"] else ""
            desc = f'<div class="d">{e(o["description"])}</div>' if o["description"] else ""
            rows.append(f'<label class="o"><input type="{kind}" name="q{qi}" value="{oi}"><div><b>{e(o["label"])}</b>{rec}{desc}</div></label>')
        rows.append(f'<label class="o"><input type="{kind}" name="q{qi}" value="autre"><div><b>Autre</b>'
                    f'<textarea data-q="{qi}" rows="2" placeholder="Ta réponse…"></textarea></div></label>')
        head = f'<div class="h">{e(q["header"])}</div>' if q["header"] else ""
        hint = '<div class="m">Plusieurs réponses possibles</div>' if q["multi"] else ""
        blocks.append(f'<section>{head}<div class="q">{e(q["question"])}</div>{hint}{"".join(rows)}</section>')
    done = p["answer"] is not None
    page = f"""<!doctype html><html lang="fr" data-ai-lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Question de Qwen</title>
<style>
body{{margin:0;background:#0f0f13;color:#e8e8ea;font:16px/1.4 system-ui,sans-serif}}
main{{max-width:560px;margin:0 auto;padding:16px}}
section{{background:#17171d;border:1px solid #2a2a33;border-radius:14px;padding:14px;margin-bottom:14px}}
.h{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#00d8e0;margin-bottom:4px}}
.q{{font-weight:600;margin-bottom:6px}} .m{{font-size:13px;color:#9a9aa4;margin-bottom:6px}}
.o{{display:flex;gap:12px;align-items:flex-start;padding:10px 4px;border-top:1px solid #24242c}}
.o input{{width:22px;height:22px;margin-top:1px;flex:none;accent-color:#00d8e0}}
.o div{{flex:1;min-width:0}} .d{{font-size:13px;color:#9a9aa4}}
.rec{{font-size:11px;color:#041417;background:#00d8e0;border-radius:6px;padding:1px 6px;margin-left:4px}}
textarea{{width:100%;box-sizing:border-box;margin-top:6px;background:#0f0f13;color:#e8e8ea;border:1px solid #33333d;border-radius:8px;padding:8px;font:inherit}}
button{{width:100%;padding:14px;border:0;border-radius:12px;background:#00d8e0;color:#041417;font:700 16px system-ui}}
button:disabled{{opacity:.5}} #msg{{margin:12px 0;color:#c9a35a}} .ok{{color:#3fb950!important}}
</style></head><body><main>
<p style="color:#9a9aa4;margin:4px 0 14px">❓ Qwen attend ta réponse — <span id="left"></span></p>
<form id="f">{"".join(blocks)}<button id="b" type="submit">Envoyer</button></form><div id="msg"></div>
</main><script>
var N={len(p["questions"])}, deadline={p["deadline"]}, skew=Date.now()/1000-{time.time()};
var f=document.getElementById('f'), msg=document.getElementById('msg'), b=document.getElementById('b');
function done(t,ok){{msg.textContent=t;msg.className=ok?'ok':'';if(ok){{b.disabled=true;f.querySelectorAll('input,textarea').forEach(function(x){{x.disabled=true}});}}}}
{"done(" + json.dumps("Déjà répondu : " + (p["answer"] or "")) + ",true);" if done else ""}
f.querySelectorAll('textarea').forEach(function(t){{t.addEventListener('input',function(){{
  var i=f.querySelector('input[name=q'+t.dataset.q+'][value=autre]'); if(t.value.trim()) i.checked=true;}});}});
(function tick(){{var s=Math.max(0,Math.round(deadline-(Date.now()/1000-skew)));
  document.getElementById('left').textContent='réponse recommandée automatique dans '+Math.floor(s/60)+':'+('0'+s%60).slice(-2);
  if(s>0)setTimeout(tick,1000);}})();
f.onsubmit=function(ev){{ev.preventDefault();var picks=[],others=[];
  for(var q=0;q<N;q++){{var sel=[].slice.call(f.querySelectorAll('input[name=q'+q+']:checked'));
    picks.push(sel.filter(function(i){{return i.value!=='autre'}}).map(function(i){{return +i.value}}));
    var t=f.querySelector('textarea[data-q="'+q+'"]'), use=sel.some(function(i){{return i.value==='autre'}});
    others.push(use?t.value:'');}}
  b.disabled=true;
  fetch(location.pathname,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{picks:picks,others:others}})}})
   .then(function(r){{return r.json()}}).then(function(d){{if(d.ok)done('✅ Réponse transmise à Qwen : '+d.answer,true);else{{done(d.error,false);b.disabled=false;}}}})
   .catch(function(){{done('Serveur injoignable — réessaie.',false);b.disabled=false;}});}};
</script><script src="/i18n/i18n.js?lang=fr" defer></script></body></html>"""
    # Langue de la page : celle du compte qui reçoit la question, ou ?lang= (bouton 🌐 de la page).
    # Le bouton 🌐 n'affiche et ne change que la langue de CETTE page (pas celle de la machine).
    lang = lang if lang in ("fr", "en") else _lang(p.get("uid"))
    return _en_page(page) if lang == "en" else page


_EN_PAGE = [
    ('<html lang="fr" data-ai-lang="fr">', '<html lang="en" data-ai-lang="en">'),
    ('/i18n/i18n.js?lang=fr', '/i18n/i18n.js?lang=en'), ("<title>Question de Qwen</title>", "<title>Qwen's question</title>"),
    ('<span class="rec">recommandé</span>', '<span class="rec">recommended</span>'), ("<b>Autre</b>", "<b>Other</b>"),
    ('placeholder="Ta réponse…"', 'placeholder="Your answer…"'),
    ("Plusieurs réponses possibles", "Several answers allowed"), ("❓ Qwen attend ta réponse — ", "❓ Qwen is waiting for your answer — "),
    (">Envoyer</button>", ">Send</button>"), ('"Déjà répondu : ', '"Already answered: '),
    ("'réponse recommandée automatique dans '", "'recommended answer applied automatically in '"),
    ("'✅ Réponse transmise à Qwen : '", "'✅ Answer sent to Qwen: '"), ("'Serveur injoignable — réessaie.'", "'Server unreachable — try again.'"),
]


def _en_page(page: str) -> str:
    for fr, en in _EN_PAGE:
        page = page.replace(fr, en)
    return page


# ---- per-account rooms (managed by Qwen through the orchestrator's tool) ------------------------

def _slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_-]+", "", s)[:20] or "utilisateur"


def _room_info(u: dict | None, owner_fallback: bool = False) -> dict:
    if not u:
        return {"configure": False, "salon_proprietaire_vigie": owner_fallback}
    topic = u["topic"]
    return {
        "configure": True,
        "actif": u.get("enabled", True),
        "salon": topic,
        "serveur": PUBLIC_NTFY_SERVER,
        "lien_web": f"{PUBLIC_NTFY_SERVER}/{topic}",
        "lien_appli": f"ntfy://ntfy.sh/{topic}",
        "cree_le": time.strftime("%d/%m/%Y %H:%M", time.localtime(u["created"])),
    }


INSTALL_HELP = (
    "1. Installer l'application gratuite « ntfy » : Android → Google Play ou F-Droid ; iPhone → App Store. "
    "2. Dans l'application, toucher « + » (S'abonner), coller le nom du salon exactement, laisser le serveur par défaut "
    "(ntfy.sh), valider. Sur Android, ouvrir le lien_appli fait l'abonnement directement. "
    "3. Optionnel sur ordinateur : ouvrir le lien_web dans un navigateur et autoriser les notifications. "
    "Le nom du salon est la seule protection : ne pas le partager. En cas de doute, demander à le régénérer."
)


def room_status(uid: str) -> dict:
    u = _load_config()["users"].get(uid)
    return _room_info(u, owner_fallback=(uid == OWNER_ID)) | {
        "installation": INSTALL_HELP, "delai_reponse_auto_s": get_timeout(uid), "delai_defaut_s": DEFAULT_TIMEOUT_S,
        "delai_min_s": MIN_TIMEOUT_S, "delai_max_s": MAX_TIMEOUT_S}


def room_create(uid: str, name: str, regenerate: bool = False) -> dict:
    with _cfg_lock:
        cfg = _load_config()
        old = cfg["users"].get(uid)
        # Double-clic (ou clics répétés pendant l'attente) : le salon tout juste créé est gardé, pas remplacé.
        if old and (not regenerate or time.time() - old.get("created", 0) < 60):
            return _room_info(old) | {"deja_existant": True, "installation": INSTALL_HELP}
        u = {"name": name, "topic": f"{_slug(name)}{ROOM_SUFFIX}{_random_token(ROOM_RANDOM_LEN)}",
             "reply_topic": "ia-reponses-" + _random_token(24), "enabled": True, "created": time.time()}
        cfg["users"][uid] = u
        if uid not in cfg["proposed"]:
            cfg["proposed"].append(uid)
        _save_config(cfg)
    if old:
        # L'ancien salon n'est plus jamais utilisé (ni ses réponses lues). On y laisse un dernier
        # message sans révéler le nouveau nom : ntfy.sh efface ensuite son cache sous 12 h.
        _publish((PUBLIC_NTFY_SERVER, old["topic"], ""), "🔒 Salon fermé",
                 "Ce salon de notifications a été remplacé. Désabonne-toi et abonne-toi au nouveau "
                 "salon indiqué dans Open WebUI.", priority=3, tags=["lock"])
    log.info("Salon de questions %s pour %s (%s)", "régénéré" if old else "créé", name, uid)
    # Premier message du salon : ntfy.sh le garde 12 h, il s'affiche donc aussi dès l'abonnement.
    w_title, w_body, _ = _localize(uid, "🔔 Salon créé",
                                   f"Bienvenue {name} : ce salon est à toi. Tu recevras ici les questions de Qwen et les fins de génération.", None)
    bienvenue = _publish((PUBLIC_NTFY_SERVER, u["topic"], ""), w_title, w_body, priority=3, tags=["bell"])
    return _room_info(u) | {"regenere": bool(old), "ancien_salon_ferme": bool(old), "installation": INSTALL_HELP,
                            "bienvenue_envoyee": bienvenue}


def room_set_enabled(uid: str, enabled: bool) -> dict:
    with _cfg_lock:
        cfg = _load_config()
        u = cfg["users"].get(uid)
        if not u:
            return {"configure": False, "erreur": "Aucun salon pour ce compte : il faut d'abord en créer un."}
        u["enabled"] = bool(enabled)
        _save_config(cfg)
    return _room_info(u)


def room_test(uid: str) -> dict:
    target = _ntfy_target(uid)
    if not target:
        return {"envoye": False, "erreur": "Aucun salon actif pour ce compte."}
    title, body, _ = _localize(uid, "🔔 Test des notifications", "Ça marche : tu recevras ici les questions que Qwen te pose "
                               "pendant tes travaux (et uniquement les tiennes).", None)
    ok = _publish(target, title, body, priority=3, tags=["bell"])
    return {"envoye": ok}


MIN_TIMEOUT_S, MAX_TIMEOUT_S = 30, 7 * 86400


def get_timeout(uid: str | None) -> int:
    """Délai avant réponse automatique : réglage propre à chaque compte, 300 s par défaut."""
    cfg = _load_config()
    return int(cfg["prefs"].get(uid or "", {}).get("timeout_s") or cfg.get("timeout_s") or DEFAULT_TIMEOUT_S)


def set_timeout(uid: str, seconds: int) -> int:
    seconds = max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, int(seconds)))
    with _cfg_lock:
        cfg = _load_config()
        cfg["prefs"].setdefault(uid, {})["timeout_s"] = seconds
        _save_config(cfg)
    return seconds


def needs_proposal(uid: str | None) -> bool:
    if not uid or uid == OWNER_ID:
        return False
    cfg = _load_config()
    return uid not in cfg["users"] and uid not in cfg["proposed"]


def mark_proposed(uid: str) -> None:
    with _cfg_lock:
        cfg = _load_config()
        if uid not in cfg["proposed"]:
            cfg["proposed"].append(uid)
            _save_config(cfg)


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    _load_config()
    threading.Thread(target=_deadline_loop, daemon=True, name="askuser-deadline").start()
    threading.Thread(target=_reply_supervisor, daemon=True, name="askuser-ntfy-supervisor").start()
