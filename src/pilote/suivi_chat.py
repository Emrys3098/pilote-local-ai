"""Le Pilote écrit son avancement dans la conversation de suivi du projet (Open WebUI), à chaque étape.

Sans ça, la conversation reste figée au dernier message de Qwen alors que le Pilote continue en arrière-plan.
Le message est ajouté directement à l'historique (rôle assistant) : il ne relance PAS Qwen.
Si Qwen est en train de répondre dans cette conversation, la note attend l'étape suivante (file `suivi_en_attente`)."""
import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path

import requests

OWUI = "http://127.0.0.1:3000"
SECRET = Path("/home/user/data/open-webui/.webui_secret_key")
DB = Path("/home/user/data/open-webui/webui.db")
log = logging.getLogger("pilote")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _token(uid: str) -> str | None:
    try:
        secret = SECRET.read_text().strip()
        with sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10) as c:
            row = c.execute("SELECT session_stamp, active FROM auth WHERE id=?", (uid,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row or not row[1]:
        return None
    now = int(time.time())
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps({"id": uid, "session_stamp": row[0], "exp": now + 600, "jti": str(uuid.uuid4()), "iat": now}).encode())
    sig = _b64(hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def _occupe(cid: str, H: dict) -> bool:
    try:
        # Open WebUI ≥ 0.14 : « runs » ; avant : « tasks » (gardé pour un retour arrière).
        for route, cle in ((f"/api/v1/chats/{cid}/runs", "run_ids"), (f"/api/tasks/chat/{cid}", "task_ids")):
            r = requests.get(OWUI + route, headers=H, timeout=15)
            try:
                d = r.json() if r.ok else None
            except ValueError:
                d = None
            if isinstance(d, dict) and cle in d:
                return bool(d[cle])
        return False
    except Exception:  # noqa: BLE001
        return False


NOTES = Path(__file__).with_name("notes_suivi.json")   # lu par le gardien : la page ouverte s'actualise seule


def _signaler(cid: str) -> None:
    try:
        d = json.loads(NOTES.read_text()) if NOTES.exists() else {}
    except ValueError:
        d = {}
    d[cid] = time.time()
    tmp = NOTES.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(NOTES)


def image(status: dict, chemin: str) -> str:
    """Dépose une image dans Open WebUI et renvoie le Markdown qui l'affiche dans la conversation ('' si impossible)."""
    uid = status.get("suivi_uid")
    tok = _token(uid) if uid else None
    if not tok or not chemin or not Path(chemin).exists():
        return ""
    try:
        with open(chemin, "rb") as fh:
            r = requests.post(f"{OWUI}/api/v1/files/?process=false", headers={"Authorization": f"Bearer {tok}"},
                              files={"file": (Path(chemin).name, fh, "image/png")}, timeout=30)
        r.raise_for_status()
        return f"![{Path(chemin).name}](/api/v1/files/{r.json()['id']}/content)"
    except Exception as e:  # noqa: BLE001
        log.warning("capture non déposée (%s) : %s", chemin, e)
        return ""


def poster(status: dict, texte: str) -> bool:
    """Ajoute `texte` (et les notes en attente) à la conversation de suivi. Modifie status (file d'attente)."""
    cid, uid = status.get("suivi_chat"), status.get("suivi_uid")
    if not cid or not uid:
        return False
    file = status.setdefault("suivi_en_attente", [])
    if texte:
        file.append(texte)
    tok = _token(uid)
    if not tok:
        return False
    H = {"Authorization": f"Bearer {tok}"}
    if _occupe(cid, H):
        return False
    try:
        r = requests.get(f"{OWUI}/api/v1/chats/{cid}", headers=H, timeout=20)
        r.raise_for_status()
        chat = r.json()["chat"]
        hist = chat.setdefault("history", {"messages": {}, "currentId": None})
        parent = hist.get("currentId")
        mid = str(uuid.uuid4())
        msg = {"id": mid, "parentId": parent, "childrenIds": [], "role": "assistant", "content": "\n\n---\n\n".join(file),
               "model": "local-auto", "modelName": "🧭 Pilote", "timestamp": int(time.time()), "done": True}
        hist["messages"][mid] = msg
        if parent and parent in hist["messages"]:
            hist["messages"][parent].setdefault("childrenIds", []).append(mid)
        hist["currentId"] = mid
        chat.setdefault("messages", []).append(msg)
        requests.post(f"{OWUI}/api/v1/chats/{cid}", json={"chat": chat}, headers=H, timeout=20).raise_for_status()
        status["suivi_en_attente"] = []
        _signaler(cid)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("note de suivi non postée (%s) : %s", cid, e)
        return False
