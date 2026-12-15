"""Skills créés par les utilisateurs (prompts système activables depuis le panneau 🎯).

- Un skill appartient à son créateur et n'est actif que pour lui (« privé »).
- « Proposer à tous » le met « en attente » : l'administrateur le valide (→ « public », visible et
  activable par tous les comptes) ou le refuse (→ redevient privé, avec un mot d'explication).
  Un skill d'administrateur partagé est public directement.
- Les 4 skills de base restent ceux de la table `model` d'Open WebUI (lecture seule ici).
- Modifier un skill PARTAGÉ (public) crée une « révision » : l'ancienne version reste en service pour
  tout le monde tant que l'administrateur n'a pas validé ; un refus supprime seulement la révision.
  Un skill privé (ou pas encore validé) n'est utilisé que par son auteur : il le modifie directement.
- Chaque compte choisit, pour chaque skill auquel il a accès, « actif en permanence » (injecté dans
  toutes ses conversations, dans le bloc système fixe : n'invalide jamais le cache) ou « à activer »
  (case cochée dans le panneau, injecté en fin de contexte pour le tour concerné). Préférence
  personnelle : elle ne change rien pour les autres comptes.
Un skill est injecté tel quel comme message système : seuls son auteur, ou tout le monde après
validation, peuvent l'activer — c'est ce qui empêche un compte d'imposer ses consignes aux autres.
"""
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import askuser_relay

log = logging.getLogger("skills")

STORE_FILE = Path(__file__).with_name("user_skills.json")
WEBUI_DB = "/home/user/data/open-webui/webui.db"
BUILTIN_IDS = ["code-dev", "3d-modelisme", "securite-pentest", "redaction-recherche"]
BUILTIN_ICONS = {"code-dev": "💻", "3d-modelisme": "🧊", "securite-pentest": "🛡️", "redaction-recherche": "📝"}
NAME_MAX, TITLE_MAX = 60, 160

SKILL_WRITER_INSTRUCTION = (
    "Tu es un expert en rédaction de « skills » : des consignes système qui transforment un assistant IA "
    "généraliste (ici Qwen, avec des outils : fichiers, terminal, navigateur, Blender, génération d'images…) "
    "en spécialiste fiable d'un domaine. À partir de la demande de l'utilisateur, rédige le meilleur skill "
    "possible, directement utilisable.\n\n"
    "Le skill est écrit en français, à la 2e personne (« Tu es… », « Tu dois… »), en Markdown, et contient :\n"
    "1. **Rôle** — l'expertise précise et le niveau d'exigence attendus.\n"
    "2. **Quand l'appliquer** — le périmètre exact ; précise qu'en dehors de ce contexte l'assistant se "
    "comporte normalement.\n"
    "3. **Méthode** — les étapes concrètes à suivre, dans l'ordre, propres à ce domaine.\n"
    "4. **Règles et exigences de qualité** — ce qui fait la différence entre un résultat moyen et excellent, "
    "avec des critères vérifiables.\n"
    "5. **Pièges à éviter** — les erreurs typiques du domaine.\n"
    "6. **Format des réponses** — structure, longueur, ton.\n"
    "7. **Vérification avant de répondre** — une courte liste de contrôle.\n"
    "Sois spécifique au domaine (pas de conseils génériques valables partout), concret et dense : chaque "
    "phrase doit changer le comportement de l'assistant. N'invente pas d'outils qui n'existent pas.\n\n"
    "Réponds EXACTEMENT sous cette forme, sans rien avant ni après :\n"
    "NOM: <nom court du skill, 2 à 5 mots>\n"
    "TITRE: <présentation en une phrase, moins de 140 caractères>\n"
    "---\n"
    "<le skill complet>"
)

_lock = threading.RLock()


def _load() -> dict:
    try:
        return json.loads(STORE_FILE.read_text())
    except (OSError, ValueError):
        return {"skills": {}}


def _save(d: dict) -> None:
    tmp = STORE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(STORE_FILE)


def _slug(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:24] or "skill"


def _builtins() -> list[dict]:
    out = []
    try:
        conn = sqlite3.connect(f"file:{WEBUI_DB}?mode=ro", uri=True, timeout=10)
        try:
            rows = conn.execute(
                f"SELECT id, name, meta FROM model WHERE id IN ({','.join('?' * len(BUILTIN_IDS))})", BUILTIN_IDS
            ).fetchall()
        finally:
            conn.close()
        by_id = {r[0]: r for r in rows}
        for sid in BUILTIN_IDS:
            if sid in by_id:
                meta = json.loads(by_id[sid][2] or "{}")
                out.append({"id": sid, "name": by_id[sid][1], "title": meta.get("description", ""),
                            "icon": BUILTIN_ICONS.get(sid, "🎯"), "kind": "base"})
    except Exception:  # noqa: BLE001
        log.exception("Skills de base illisibles")
    return out


def _prefs(d: dict, uid: str) -> dict:
    return d.setdefault("prefs", {}).setdefault(uid, {"permanent": []})


def _public_view(s: dict, uid: str, is_admin: bool, permanent: set) -> dict:
    mine = s["owner_id"] == uid
    v = {k: s[k] for k in ("id", "name", "title", "status", "owner_name", "updated")}
    v.update(kind="user", mine=mine, icon="⚡" if s.get("auto") else "✨", permanent=s["id"] in permanent,
             created=s.get("created"), auto=s.get("auto", ""))
    if mine or is_admin:
        v.update(content=s["content"], note=s.get("note", ""))
        rev = s.get("revision")
        if rev:
            v["revision"] = {k: rev.get(k) for k in ("name", "title", "content", "submitted")}
    return v


def list_for(user: dict) -> dict:
    uid, is_admin = user["id"], user.get("role") == "admin"
    with _lock:
        d = _load()
    permanent = set(d.get("prefs", {}).get(uid, {}).get("permanent", []))
    skills = list(d["skills"].values())
    skills.sort(key=lambda s: s["name"].lower())
    base = _builtins()
    for b in base:
        b["permanent"] = b["id"] in permanent
    view = lambda s: _public_view(s, uid, is_admin, permanent)  # noqa: E731
    return {
        "base": base,
        "public": [view(s) for s in skills if s["status"] == "public" and s["owner_id"] != uid],
        "mine": [view(s) for s in skills if s["owner_id"] == uid],
        "pending": [view(s) | {"review_kind": "revision" if s.get("revision") else "nouveau"}
                    for s in skills if is_admin and (s["status"] == "pending" or s.get("revision"))],
        "admin": is_admin,
    }


def can_use(sid: str, uid: str) -> bool:
    if sid in BUILTIN_IDS:
        return True
    with _lock:
        s = _load()["skills"].get(sid)
    return bool(s and (s["status"] == "public" or s["owner_id"] == uid))


def set_pref(user: dict, sid: str, body: dict) -> dict:
    """« Actif en permanence » ou « à activer », pour CE compte seulement."""
    if not can_use(sid, user["id"]):
        raise PermissionError("Tu n'as pas accès à ce skill.")
    permanent = bool(body.get("permanent"))
    with _lock:
        d = _load()
        lst = _prefs(d, user["id"])["permanent"]
        if permanent and sid not in lst:
            lst.append(sid)
        elif not permanent and sid in lst:
            lst.remove(sid)
        _save(d)
    return {"ok": True, "permanent": permanent}


def permanent_ids(uid: str | None) -> list[str]:
    """Skills actifs en permanence pour ce compte, triés (ordre stable = préfixe de cache stable)."""
    if not uid:
        return []
    with _lock:
        lst = _load().get("prefs", {}).get(uid, {}).get("permanent", [])
    return sorted(sid for sid in lst if can_use(sid, uid))


def _clean(body: dict) -> tuple[str, str, str]:
    name = str(body.get("name", "")).strip()[:NAME_MAX]
    title = str(body.get("title", "")).strip()[:TITLE_MAX]
    content = str(body.get("content", "")).strip()
    if not name:
        raise ValueError("Donne un nom au skill.")
    if not content:
        raise ValueError("Le contenu du skill est vide.")
    return name, title, content


def _notify_admin_pending(s: dict) -> None:
    askuser_relay._notify(askuser_relay.OWNER_ID, "📥 Skill proposé à tous",
                          f"{s['owner_name']} propose « {s['name']} » : {s['title']}\n"
                          "À valider dans le panneau Skills (🎯).", priority=3)


def create(user: dict, body: dict) -> dict:
    name, title, content = _clean(body)
    share = bool(body.get("share"))
    is_admin = user.get("role") == "admin"
    sid = f"u-{_slug(name)}-{secrets.token_hex(2)}"
    s = {"id": sid, "name": name, "title": title, "content": content, "owner_id": user["id"],
         "owner_name": user.get("name", ""), "status": ("public" if is_admin else "pending") if share else "private",
         "created": time.time(), "updated": time.time()}
    with _lock:
        d = _load()
        d["skills"][sid] = s
        if body.get("permanent"):
            _prefs(d, user["id"])["permanent"].append(sid)
        _save(d)
    log.info("Skill créé : %s (%s) par %s", sid, s["status"], s["owner_name"])
    if s["status"] == "pending":
        _notify_admin_pending(s)
    return {"ok": True, "id": sid, "status": s["status"]}


def _notify_admin_revision(s: dict) -> None:
    askuser_relay._notify(askuser_relay.OWNER_ID, "✏️ Mise à jour de skill proposée",
                          f"{s['owner_name']} a modifié « {s['name']} » (skill partagé).\n"
                          "L'ancienne version reste en service tant que tu n'as pas validé — panneau Skills (🎯).",
                          priority=3)


def update(user: dict, sid: str, body: dict) -> dict:
    name, title, content = _clean(body)
    share = bool(body.get("share"))
    is_admin = user.get("role") == "admin"
    notify = None
    with _lock:
        d = _load()
        s = d["skills"].get(sid)
        if not s or (s["owner_id"] != user["id"] and not is_admin):
            raise PermissionError("Seul l'auteur du skill (ou l'administrateur) peut le modifier.")
        if "permanent" in body and s["owner_id"] == user["id"]:
            lst = _prefs(d, user["id"])["permanent"]
            if body["permanent"] and sid not in lst:
                lst.append(sid)
            elif not body["permanent"] and sid in lst:
                lst.remove(sid)
        changed = (name, title, content) != (s["name"], s["title"], s["content"])
        result = "applied"
        if is_admin:
            # L'administrateur valide lui-même : modification appliquée directement.
            s.update(name=name, title=title, content=content, updated=time.time())
            s.pop("revision", None)
            if s["owner_id"] == user["id"]:
                s["status"] = "public" if share else "private"
        elif s["status"] == "public":
            if not share:
                # L'auteur retire son skill du partage : il redevient privé (révision abandonnée).
                s["status"] = "private"
                s.pop("revision", None)
                if changed:
                    s.update(name=name, title=title, content=content, updated=time.time())
            elif changed:
                # Skill partagé : la modification attend l'administrateur, l'ancienne version reste en service.
                s["revision"] = {"name": name, "title": title, "content": content, "submitted": time.time()}
                result, notify = "revision", "revision"
        else:
            # Privé ou pas encore validé : seul l'auteur l'utilise, modification directe.
            s.update(name=name, title=title, content=content, updated=time.time())
            if share and s["status"] == "private":
                s["status"], notify = "pending", "pending"
            elif not share:
                s["status"] = "private"
        _save(d)
    if notify == "pending":
        _notify_admin_pending(s)
    elif notify == "revision":
        _notify_admin_revision(s)
    return {"ok": True, "status": s["status"], "result": result}


def delete(user: dict, sid: str) -> dict:
    with _lock:
        d = _load()
        s = d["skills"].get(sid)
        if not s or (s["owner_id"] != user["id"] and user.get("role") != "admin"):
            raise PermissionError("Ce skill ne t'appartient pas.")
        del d["skills"][sid]
        _save(d)
    return {"ok": True}


def review(user: dict, sid: str, body: dict) -> dict:
    if user.get("role") != "admin":
        raise PermissionError("Réservé à l'administrateur.")
    approve = bool(body.get("approve"))
    note = str(body.get("note", "")).strip()[:500]
    with _lock:
        d = _load()
        s = d["skills"].get(sid)
        if not s:
            raise ValueError("Skill introuvable.")
        rev = s.pop("revision", None)
        if rev:
            if approve:
                s.update(name=rev["name"], title=rev["title"], content=rev["content"], updated=time.time())
            s["note"] = "" if approve else note
            kind = "revision"
        else:
            s["status"] = "public" if approve else "private"
            s["note"] = "" if approve else note
            s["updated"] = time.time()
            kind = "nouveau"
        _save(d)
    if kind == "revision":
        msg = (f"Ta mise à jour de « {s['name']} » est validée : elle est en service pour tout le monde." if approve else
               f"Ta mise à jour de « {s['name']} » n'a pas été retenue : l'ancienne version reste en service."
               + (f"\nMot de l'admin : {note}" if note else ""))
        titre = "✅ Mise à jour validée" if approve else "Mise à jour non retenue"
    else:
        msg = (f"« {s['name']} » est maintenant disponible pour tout le monde." if approve else
               f"« {s['name']} » reste privé (tu peux toujours l'utiliser)." + (f"\nMot de l'admin : {note}" if note else ""))
        titre = "✅ Skill validé" if approve else "Skill non retenu pour tous"
    askuser_relay._notify(s["owner_id"], titre, msg, priority=3)
    return {"ok": True, "status": s["status"], "kind": kind}


def prompt_for(sid: str, uid: str | None, auto: bool = False) -> str | None:
    """Contenu d'un skill utilisateur, seulement s'il est public ou appartient à `uid`."""
    with _lock:
        s = _load()["skills"].get(sid)
    if not s or not (s["status"] == "public" or (uid and s["owner_id"] == uid)):
        return None
    if auto:
        # 02/12/2026 : l'ancien libellé « activé automatiquement » poussait Qwen à commenter à chaque tour
        # « le skill X s'est activé, je ne l'utilise pas » (déclenché par un simple mot : photo, capture, révision…).
        return (f"[Fiche de méthode « {s['name']} » jointe en arrière-plan parce qu'un mot de la conversation y fait "
                f"penser. Sers-t'en seulement si elle aide VRAIMENT la demande en cours ; sinon ignore-la. Dans les deux "
                f"cas, ne la mentionne JAMAIS à l'utilisateur (ni « skill activé », ni « je ne l'utilise pas »).]\n"
                f"{s['content']}")
    return f"[Skill « {s['name']} » activé par l'utilisateur]\n{s['content']}"


def auto_ids(textes: list[str], uid: str | None) -> list[str]:
    """Skills à déclenchement automatique (champ `auto` : expression régulière) dont les mots-clés apparaissent
    dans les derniers messages de l'utilisateur — toujours disponibles sans passer par le sélecteur 🎯."""
    with _lock:
        skills = list(_load()["skills"].values())
    out = []
    for s in skills:
        motif = s.get("auto")
        if not motif or not (s["status"] == "public" or (uid and s["owner_id"] == uid)):
            continue
        try:
            if any(re.search(motif, t, re.IGNORECASE) for t in textes):
                out.append(s["id"])
        except re.error:
            log.warning("Déclencheur invalide pour le skill %s", s["id"])
    return out


def parse_generated(text: str) -> dict:
    text = (text or "").strip()
    name = re.search(r"^\s*NOM\s*:\s*(.+)$", text, re.MULTILINE)
    title = re.search(r"^\s*TITRE\s*:\s*(.+)$", text, re.MULTILINE)
    parts = re.split(r"^\s*---\s*$", text, maxsplit=1, flags=re.MULTILINE)
    content = parts[1].strip() if len(parts) == 2 else text
    return {"name": name.group(1).strip()[:NAME_MAX] if name else "",
            "title": title.group(1).strip()[:TITLE_MAX] if title else "", "content": content}
