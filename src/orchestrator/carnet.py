"""📝 Instructions détaillées (02/12/2026, demande de l'admin) : une fenêtre où l'on écrit ses consignes en CARTES
(texte libre + autant d'images que voulu + priorité Urgent / Important / Normal), gardées en brouillon puis envoyées
d'un coup, soit à Qwen dans la conversation, soit à un projet du Pilote.

Pourquoi : les consignes passaient par Qwen qui les reformulait (détails perdus, images redessinées). Ici le texte
arrive mot pour mot et chaque image reste le fichier d'origine, décrit une fois en arrière-plan (vision de Qwen).

- Brouillons : ~/data/carnets/<uid>/<clé>.json (clé = id de conversation), images dans ~/data/carnets/<uid>/<clé>/<carte>/
- Envoi à la conversation : un « lot » figé (~/data/carnets/lots/<lot>.json) ; le message posté contient [[CARNET lot]],
  que l'orchestrateur DÉVELOPPE (texte complet + images + descriptions) à chaque requête : expand_messages().
- Envoi au Pilote (administrateur) : images copiées dans <projet>/.pilote/consignes/<lot>/, texte ajouté à OBJECTIF.md,
  re-planification (Urgent = l'étape en cours s'arrête, comme pilote_consigne tout_de_suite=true).
- Descriptions : un fil de fond décrit chaque image quand Qwen est libre (<image>.md à côté).
"""
import base64
import io
import json
import logging
import re
import shutil
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

log = logging.getLogger("carnet")
router = APIRouter()
identifier = None          # _browser_user de l'orchestrateur, branché à son démarrage
gardien = None             # module gardien (projets liés à une conversation)
pilote_bascule = None      # module pilote_bascule (_common, _travaux, appliquer_quand)

RACINE = Path.home() / "data/carnets"
LOTS = RACINE / "lots"
FILE_DESCR = RACINE / "a_decrire.json"
HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
MODELE = "halogen-qwen3.8-flash-next"
PRIORITES = ("urgent", "important", "normal")
LIB_PRIO = {"urgent": "⚡ URGENT", "important": "★ IMPORTANT", "normal": "Normal"}
EXT_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
MARQUE_RE = re.compile(r"\[\[CARNET ([0-9a-z-]{6,40})\]\]")
_verrou = threading.RLock()

CONSIGNE_DESCR = (
    "Décris cette image pour quelqu'un qui doit s'en servir dans un projet sans la voir. En français, sans rien inventer :\n"
    "1. Tout le texte visible, MOT POUR MOT (titres, sigles, chiffres, légendes), dans l'ordre de lecture.\n"
    "2. S'il s'agit d'un schéma, d'un plan ou d'une interface : chaque élément, sa position, les flèches et ce qu'elles relient.\n"
    "3. Couleurs, disposition, style quand ils comptent.\n"
    "Si un passage est illisible, écris [illisible]. Pas d'introduction, pas de conclusion.")


# ───────────────────────── stockage ─────────────────────────

def _cle(chat: str) -> str:
    return re.sub(r"[^0-9a-zA-Z_-]", "", str(chat or ""))[:64] or "sans-conversation"


def _fichier(uid: str, cle: str) -> Path:
    return RACINE / re.sub(r"[^0-9a-zA-Z_-]", "", uid) / f"{cle}.json"


def _dossier(uid: str, cle: str) -> Path:
    return RACINE / re.sub(r"[^0-9a-zA-Z_-]", "", uid) / cle


def _lire(uid: str, cle: str) -> dict:
    f = _fichier(uid, cle)
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return {"cle": cle, "cartes": [], "envois": []}


def _ecrire(uid: str, cle: str, d: dict) -> None:
    f = _fichier(uid, cle)
    f.parent.mkdir(parents=True, exist_ok=True)
    t = f.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    t.replace(f)


def _carte(d: dict, cid: str) -> dict | None:
    return next((c for c in d["cartes"] if c["id"] == cid), None)


def _nom_sur(nom: str) -> str:
    base = Path(nom or "image").name
    base = re.sub(r"[^0-9A-Za-z._-]", "_", base).strip(" ._") or "image"
    return base[-80:]


def _vue(uid: str, cle: str, d: dict) -> dict:
    """Ce que la fenêtre affiche : brouillons, envois récents (avec l'avancement des descriptions)."""
    def img(c, i):
        return {"nom": i["nom"], "url": f"/carnet/image/{cle}/{c['id']}/{i['fichier']}", "decrite": Path(i["chemin"] + ".md").exists()}
    cartes = [dict(c, images=[img(c, i) for i in c.get("images", [])]) for c in d["cartes"]]
    envois = []
    for e in d.get("envois", [])[-15:][::-1]:
        lot = _lot(e["lot"]) or {}
        imgs = [i for c in lot.get("cartes", []) for i in c.get("images", [])]
        envois.append({"lot": e["lot"], "quand": e["quand"], "cible": e["cible"], "nb": len(lot.get("cartes", [])),
                       "images": len(imgs), "decrites": sum(Path(i["chemin"] + ".md").exists() for i in imgs),
                       "resume": [((c.get("texte") or "")[:90], c.get("priorite")) for c in lot.get("cartes", [])]})
    return {"cle": cle, "cartes": cartes, "envois": envois}


# ───────────────────────── routes ─────────────────────────

def _qui(request: Request) -> dict:
    return identifier(request)


def _err(msg: str, code: int = 400):
    return JSONResponse({"erreur": msg}, status_code=code)


def _projets(viewer: dict, cle: str) -> list[dict]:
    """Projets du Pilote proposés comme destination (administrateur) : d'abord ceux liés à cette conversation."""
    if viewer.get("role") != "admin" or pilote_bascule is None:
        return []
    cm = pilote_bascule._common()
    lies = []
    try:
        with gardien._lock:
            p = ((gardien._state["chats"].get(cle) or {}).get("pilote") or {})
            lies = ([p["projet"]] if p.get("projet") else []) + list(p.get("projets_lies") or [])
    except Exception:  # noqa: BLE001
        pass
    out = []
    for n in cm.list_projects():
        st = cm.load_status(n)
        if st.get("suivi_chat") == cle and n not in lies:
            lies.append(n)
        out.append({"nom": n, "statut": cm.STATUS_LABELS.get(st.get("statut"), st.get("statut")), "code": st.get("statut"),
                    "lie": False, "film": bool(st.get("animation")), "maj": st.get("mis_a_jour", "")})
    for o in out:
        o["lie"] = o["nom"] in lies
    actif = ("en_cours", "planification", "pause", "bloque")
    out.sort(key=lambda o: o["maj"], reverse=True)
    out.sort(key=lambda o: (not o["lie"], o["code"] not in actif))
    return out


@router.get("/carnet")
def carnet_lire(request: Request, chat: str = ""):
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    cle = _cle(chat)
    with _verrou:
        d = _lire(v["id"], cle)
    return _vue(v["id"], cle, d) | {"admin": v.get("role") == "admin", "projets": _projets(v, cle)}


@router.post("/carnet/carte")
async def carnet_carte(request: Request):
    """Crée ({chat}) ou met à jour ({chat, id, texte?, priorite?}) une carte en brouillon ; {supprimer: true} l'efface."""
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    b = await request.json()
    cle = _cle(b.get("chat"))
    with _verrou:
        d = _lire(v["id"], cle)
        c = _carte(d, str(b.get("id") or ""))
        if b.get("supprimer"):
            if c:
                d["cartes"].remove(c)
                shutil.rmtree(_dossier(v["id"], cle) / c["id"], ignore_errors=True)
            _ecrire(v["id"], cle, d)
            return _vue(v["id"], cle, d)
        if not c:
            c = {"id": uuid.uuid4().hex[:10], "texte": "", "priorite": "normal", "images": [], "cree": time.time()}
            d["cartes"].append(c)
        if "texte" in b:
            c["texte"] = str(b["texte"])[:100_000]
        if b.get("priorite") in PRIORITES:
            c["priorite"] = b["priorite"]
        c["modifie"] = time.time()
        _ecrire(v["id"], cle, d)
    return _vue(v["id"], cle, d) | {"carte": c["id"]}


def _vignette(src: Path, dest: Path) -> None:
    try:
        from PIL import Image, ImageOps
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((360, 360))
            dest.parent.mkdir(parents=True, exist_ok=True)
            im.save(dest, "JPEG", quality=80)
    except Exception as e:  # noqa: BLE001 — HEIC sans greffon, fichier abîmé : pas de vignette, l'original reste
        log.warning("vignette impossible pour %s : %s", src.name, e)


@router.post("/carnet/image")
async def carnet_image(request: Request, chat: str = Form(""), carte: str = Form(...), fichier: UploadFile = File(...)):
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    cle = _cle(chat)
    nom = _nom_sur(fichier.filename)
    if Path(nom).suffix.lower() not in EXT_IMAGES:
        return _err(f"« {nom} » n'est pas une image.")
    with _verrou:
        d = _lire(v["id"], cle)
        c = _carte(d, carte)
        if not c:
            return _err("Carte introuvable (fermée ailleurs ?).", 404)
        n = 1 + max((int(i["fichier"][:3]) for i in c["images"] if i["fichier"][:3].isdigit()), default=0)
    dossier = _dossier(v["id"], cle) / c["id"]
    dossier.mkdir(parents=True, exist_ok=True)
    dest = dossier / f"{n:03d}_{nom}"
    with dest.open("wb") as out:
        while True:
            bloc = await fichier.read(1 << 20)
            if not bloc:
                break
            out.write(bloc)
    _vignette(dest, dossier / ".mini" / (dest.name + ".jpg"))
    with _verrou:
        d = _lire(v["id"], cle)
        c = _carte(d, carte)
        if not c:
            dest.unlink(missing_ok=True)
            return _err("Carte supprimée pendant l'envoi.", 404)
        c["images"].append({"nom": nom, "fichier": dest.name, "chemin": str(dest), "taille": dest.stat().st_size})
        c["modifie"] = time.time()
        _ecrire(v["id"], cle, d)
    return {"ok": True, "image": {"nom": nom, "url": f"/carnet/image/{cle}/{c['id']}/{dest.name}"}}


@router.post("/carnet/image/retirer")
async def carnet_image_retirer(request: Request):
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    b = await request.json()
    cle = _cle(b.get("chat"))
    with _verrou:
        d = _lire(v["id"], cle)
        c = _carte(d, str(b.get("carte")))
        if c:
            i = next((i for i in c["images"] if i["fichier"] == b.get("fichier")), None)
            if i:
                c["images"].remove(i)
                Path(i["chemin"]).unlink(missing_ok=True)
                (Path(i["chemin"]).parent / ".mini" / (i["fichier"] + ".jpg")).unlink(missing_ok=True)
        _ecrire(v["id"], cle, d)
    return _vue(v["id"], cle, d)


@router.get("/carnet/image/{cle}/{carte}/{fichier}")
def carnet_image_voir(request: Request, cle: str, carte: str, fichier: str, grand: int = 0):
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    base = _dossier(v["id"], _cle(cle)) / re.sub(r"[^0-9a-z]", "", carte)
    f = base / Path(fichier).name
    mini = base / ".mini" / (Path(fichier).name + ".jpg")
    cible = mini if (not grand and mini.exists()) else f
    if not cible.is_file():
        return _err("introuvable", 404)
    return FileResponse(cible, headers={"Cache-Control": "private, max-age=86400"})


# ───────────────────────── envoi ─────────────────────────

def _lot(lid: str) -> dict | None:
    try:
        return json.loads((LOTS / f"{re.sub(r'[^0-9a-z-]', '', lid)}.json").read_text())
    except (OSError, ValueError):
        return None


def _a_decrire(chemins: list[tuple[str, str, list]]) -> None:
    with _verrou:
        try:
            q = json.loads(FILE_DESCR.read_text())
        except (OSError, ValueError):
            q = []
        connus = {x["chemin"] for x in q}
        for c, ctx, copies in chemins:
            if Path(c + ".md").exists():          # déjà décrite (renvoyée) : on recopie seulement la description
                for cp in copies:
                    shutil.copy2(c + ".md", cp + ".md")
            elif c in connus:
                next(x for x in q if x["chemin"] == c).setdefault("copies", []).extend(copies)
            else:
                q.append({"chemin": c, "contexte": ctx[:1500], "copies": copies})
                connus.add(c)
        FILE_DESCR.parent.mkdir(parents=True, exist_ok=True)
        FILE_DESCR.write_text(json.dumps(q, ensure_ascii=False))


def _ordre(cartes: list[dict]) -> list[dict]:
    return sorted(cartes, key=lambda c: (PRIORITES.index(c.get("priorite", "normal")), c.get("cree", 0)))


@router.post("/carnet/envoyer")
async def carnet_envoyer(request: Request):
    """{chat, ids?: [cartes] (défaut : toutes celles qui ont du texte ou des images), cible: 'chat' | 'pilote:<projet>',
    tout_de_suite?: bool, relancer?: bool}"""
    try:
        v = _qui(request)
    except PermissionError as e:
        return _err(str(e), 401)
    b = await request.json()
    cle = _cle(b.get("chat"))
    cible = str(b.get("cible") or "chat")
    if cible.startswith("pilote:") and v.get("role") != "admin":
        return _err("Envoyer au Pilote est réservé à l'administrateur.", 403)
    with _verrou:
        d = _lire(v["id"], cle)
        ids = set(b.get("ids") or [c["id"] for c in d["cartes"]])
        choisies = [c for c in d["cartes"] if c["id"] in ids and (c.get("texte", "").strip() or c.get("images"))]
        if not choisies:
            return _err("Rien à envoyer : écris au moins une instruction ou ajoute une image.")
        lid = time.strftime("%m%d-%H%M-") + uuid.uuid4().hex[:6]
        lot = {"lot": lid, "uid": v["id"], "chat": cle, "cible": cible, "quand": time.strftime("%d/%m/%Y %H:%M"),
               "cartes": [{"texte": c.get("texte", "").strip(), "priorite": c.get("priorite", "normal"),
                           "images": [{"nom": i["nom"], "chemin": i["chemin"]} for i in c.get("images", [])]}
                          for c in _ordre(choisies)]}
        if cible.startswith("pilote:"):
            try:
                res = _vers_pilote(lot, cible[7:], bool(b.get("tout_de_suite")), bool(b.get("relancer", True)))
            except Exception as e:  # noqa: BLE001
                log.exception("Envoi au Pilote impossible")
                return _err(f"Envoi au Pilote impossible : {type(e).__name__} : {e}"[:400], 500)
        else:
            res = {"message": _message_chat(lot)}
        LOTS.mkdir(parents=True, exist_ok=True)
        (LOTS / f"{lid}.json").write_text(json.dumps(lot, ensure_ascii=False, indent=1))
        d["cartes"] = [c for c in d["cartes"] if c not in choisies]
        d.setdefault("envois", []).append({"lot": lid, "quand": lot["quand"], "cible": cible})
        d["envois"] = d["envois"][-60:]
        _ecrire(v["id"], cle, d)
    _a_decrire([(i["chemin"], c["texte"], [i["chemin_projet"]] if i.get("chemin_projet") else [])
                for c in lot["cartes"] for i in c["images"]])
    _reveiller()
    return _vue(v["id"], cle, d) | res | {"lot": lid}


def _compte(lot: dict) -> str:
    n = {p: sum(c["priorite"] == p for c in lot["cartes"]) for p in PRIORITES}
    imgs = sum(len(c["images"]) for c in lot["cartes"])
    parts = [f"{n['urgent']} urgente(s)" if n["urgent"] else "", f"{n['important']} importante(s)" if n["important"] else "",
             f"{n['normal']} normale(s)" if n["normal"] else ""]
    return f"{len(lot['cartes'])} instruction(s) — " + ", ".join(p for p in parts if p) + (f" — {imgs} image(s)" if imgs else "")


def _message_chat(lot: dict) -> str:
    lignes = [f"📝 Instructions détaillées ({_compte(lot)}) [[CARNET {lot['lot']}]]"]
    for k, c in enumerate(lot["cartes"], 1):
        t = " ".join(c["texte"].split())
        lignes.append(f"{k}. {LIB_PRIO[c['priorite']]} — {t[:140]}{'…' if len(t) > 140 else ''}"
                      + (f" ({len(c['images'])} image(s))" if c["images"] else ""))
    return "\n".join(lignes)


def _descr(chemin: str, maxi: int) -> str:
    try:
        t = Path(chemin + ".md").read_text().strip()
    except OSError:
        return ""
    t = " ".join(t.split())
    return t if len(t) <= maxi else t[:maxi] + " […suite dans " + Path(chemin).name + ".md]"


def _texte_lot(lot: dict, pour_pilote: bool = False) -> str:
    """Texte complet d'un lot : chaque instruction MOT POUR MOT, ses images (fichiers d'origine) et leurs descriptions."""
    total = sum(len(c["images"]) for c in lot["cartes"])
    maxi = 700 if total <= 30 else 300 if total <= 120 else 120
    out = []
    for k, c in enumerate(lot["cartes"], 1):
        out.append(f"### Instruction {k} — {LIB_PRIO[c['priorite']]}\n{c['texte'] or '(pas de texte : voir les images)'}")
        if c["images"]:
            out.append(f"Images jointes ({len(c['images'])}) — fichiers d'ORIGINE, à reprendre tels quels si on te demande "
                       f"une image ou un schéma « à l'identique » (jamais redessinés) :")
            for i in c["images"]:
                ch = i.get("chemin_projet") if pour_pilote else i["chemin"]
                d = _descr(i["chemin"], maxi)
                out.append(f"- {ch}" + (f" — {d}" if d else " — (description en cours ; si tu as un outil de vision, regarde le fichier)"))
    return "\n\n".join(out)


def _vers_pilote(lot: dict, nom: str, tout_de_suite: bool, relancer: bool) -> dict:
    cm = pilote_bascule._common()
    st = cm.load_status(nom)
    if not st:
        raise ValueError(f"projet « {nom} » introuvable")
    d = cm.project_dir(nom)
    dossier = d / ".pilote" / "consignes" / lot["lot"]
    for c in lot["cartes"]:
        for i in c["images"]:
            dest = dossier / Path(i["chemin"]).name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(i["chemin"], dest)
            i["chemin_projet"] = str(dest)
    gi = d / ".gitignore"
    try:
        lignes = gi.read_text().splitlines() if gi.exists() else []
        if ".pilote/consignes/" not in lignes:
            gi.write_text("\n".join(lignes + [".pilote/consignes/"]) + "\n")
    except OSError:
        pass
    urgent = any(c["priorite"] == "urgent" for c in lot["cartes"])
    obj = cm.pilot_path(nom, "OBJECTIF.md")
    cm.write_text(obj, cm.read_text(obj).rstrip() + (
        f"\n\n## Instructions détaillées de l'utilisateur du {lot['quand']} (lot {lot['lot']})\n"
        "Écrites par l'utilisateur lui-même dans la fenêtre 📝, MOT POUR MOT. Traite-les dans l'ordre de priorité "
        "(⚡ URGENT, puis ★ IMPORTANT, puis Normal). Les descriptions des images sont dans <image>.md à côté de chaque "
        "fichier (écrites en arrière-plan : relis-les si elles manquent ici). RÈGLE : ne modifier QUE ce que ces "
        "instructions demandent ; garder tout le reste tel quel.\n\n" + _texte_lot(lot, pour_pilote=True) + "\n"))
    cm.append_journal(nom, f"📝 INSTRUCTIONS DÉTAILLÉES ({lot['quand']}, lot {lot['lot']}) : {_compte(lot)} → "
                           + ("étape en cours ARRÊTÉE (urgent), " if urgent and st.get("etape") else "")
                           + "re-planification des étapes restantes.")
    try:
        cm.git(nom, "add", ".gitignore", ".pilote/OBJECTIF.md", ".pilote/JOURNAL.md")
        cm.git(nom, "commit", "-q", "-m", f"Instructions détaillées de l'utilisateur ({lot['lot']})")
    except Exception:  # noqa: BLE001
        pass

    def maj(s):
        s["replanifier"] = True
        s["replan_raison"] = f"instructions détaillées de l'utilisateur du {lot['quand']} (lot {lot['lot']}, fin d'OBJECTIF.md)"
        if urgent and s.get("etape") and s.get("statut") in ("en_cours", "planification"):
            s["interrompre"] = f"instruction urgente du {lot['quand']}"
        if relancer and s.get("statut") in ("pause", "bloque", "arrete", "termine"):
            s["statut"] = "en_cours" if cm.read_text(cm.pilot_path(nom, "PLAN.md")) else "planification"
            s["etape"] = None
            s["essais"] = 0
    st = cm.modifier_status(nom, maj)
    if tout_de_suite:
        pilote_bascule.appliquer_quand(nom, "libre")
    try:
        ok, raison = pilote_bascule._travaux().peut_commencer(1800, cle=f"pilote:{nom}")
    except Exception:  # noqa: BLE001
        ok, raison = True, ""
    etat = cm.STATUS_LABELS.get(st.get("statut"), st.get("statut"))
    msg = f"Envoyé au Pilote, projet « {nom} » ({etat}). "
    if st.get("statut") not in ("en_cours", "planification"):
        msg += "Le projet ne tourne pas : coche « relancer » pour qu'il reprenne."
    elif not ok:
        msg += f"⏸️ Il attend : {raison}. Coche « démarrer tout de suite » pour ne pas attendre."
    elif urgent and st.get("interrompre"):
        msg += "L'étape en cours s'arrête dans la minute et le plan est revu aussitôt."
    else:
        msg += "Le plan sera revu après l'étape en cours."
    return {"pilote": msg}


# ───────────────────────── développement dans la conversation ─────────────────────────

def expand_messages(messages: list[dict], uid: str | None) -> list[dict]:
    """Remplace dans les messages de l'utilisateur la marque [[CARNET lot]] par le texte complet du lot."""
    if not uid:
        return messages
    out = []
    for m in messages:
        if m.get("role") != "user":
            out.append(m)
            continue
        c = m.get("content")
        texte = c if isinstance(c, str) else " ".join(p.get("text", "") for p in (c or []) if isinstance(p, dict))
        lots = MARQUE_RE.findall(texte or "")
        if not lots:
            out.append(m)
            continue
        ajout = []
        for lid in dict.fromkeys(lots):
            lot = _lot(lid)
            if not lot or lot.get("uid") != uid:
                continue
            ajout.append(f"\n\n[Contenu complet des instructions détaillées (lot {lid}, {lot['quand']}), écrites par "
                         "l'utilisateur lui-même dans la fenêtre 📝 — respecte-les à la lettre, dans l'ordre de priorité "
                         "(⚡ URGENT d'abord, puis ★ IMPORTANT, puis Normal) ; ne les reformule pas en les résumant]\n\n"
                         + _texte_lot(lot))
        if not ajout:
            out.append(m)
            continue
        m = dict(m)
        if isinstance(c, str):
            m["content"] = c + "".join(ajout)
        else:
            m["content"] = list(c or []) + [{"type": "text", "text": "".join(ajout)}]
        out.append(m)
    return out


# ───────────────────────── descriptions en arrière-plan ─────────────────────────

_evt = threading.Event()


def _reveiller() -> None:
    _evt.set()


def _qwen_libre() -> bool:
    try:
        return not json.load(urllib.request.urlopen("http://127.0.0.1:9090/halogen/activite", timeout=5)).get("en_cours")
    except Exception:  # noqa: BLE001
        return False


def _decrire(chemin: Path, contexte: str) -> str:
    from PIL import Image, ImageOps
    with Image.open(chemin) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((2000, 2000))
        b = io.BytesIO()
        im.save(b, "JPEG", quality=90)
    txt = CONSIGNE_DESCR + (f"\n\nCe que l'utilisateur a écrit avec cette image (pour savoir quoi regarder) :\n{contexte}" if contexte else "")
    corps = {"model": MODELE, "max_tokens": 3000, "temperature": 0.1,
             "messages": [{"role": "user", "content": [{"type": "text", "text": txt}, {"type": "image_url", "image_url": {
                 "url": "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()}}]}]}
    req = urllib.request.Request(HALOGEN, data=json.dumps(corps).encode(), headers={"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=900))
    return re.sub(r"<think>.*?</think>", "", r["choices"][0]["message"]["content"] or "", flags=re.S).strip()


def _boucle() -> None:
    while True:
        _evt.wait(60)
        _evt.clear()
        while True:
            with _verrou:
                try:
                    q = json.loads(FILE_DESCR.read_text())
                except (OSError, ValueError):
                    q = []
            if not q:
                break
            if not _qwen_libre():
                time.sleep(20)
                continue
            x = q[0]
            p = Path(x["chemin"])
            try:
                if p.exists() and not Path(x["chemin"] + ".md").exists():
                    t = _decrire(p, x.get("contexte", ""))
                    Path(x["chemin"] + ".md").write_text(t + "\n", encoding="utf-8")
                for cp in x.get("copies") or []:      # copies envoyées au Pilote : description à côté
                    if Path(x["chemin"] + ".md").exists() and Path(cp).parent.exists():
                        shutil.copy2(x["chemin"] + ".md", cp + ".md")
            except Exception as e:  # noqa: BLE001
                log.warning("description impossible pour %s : %s", p.name, e)
                Path(x["chemin"] + ".md").write_text(f"[description impossible : {type(e).__name__}]\n", encoding="utf-8")
            with _verrou:
                try:
                    q = json.loads(FILE_DESCR.read_text())
                except (OSError, ValueError):
                    q = []
                q = [y for y in q if y["chemin"] != x["chemin"]]
                FILE_DESCR.write_text(json.dumps(q, ensure_ascii=False))


def demarrer() -> None:
    threading.Thread(target=_boucle, daemon=True, name="carnet-descriptions").start()
    _reveiller()
