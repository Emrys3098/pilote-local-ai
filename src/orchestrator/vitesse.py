"""⚡ Vitesse des IA (16/11/2026) — enregistre la vitesse de chaque appel aux modèles et sert la page.

Spec : docs/superpowers/specs/2026-11-16-vitesse-ia-design.md
- Une ligne de `reponses` = un appel à un moteur (Halogen ou Ollama), découpé en lecture / réflexion / texte / code.
- Une ligne de `bascules` = une escalade vers DeepSeek-R1 ou GPT-OSS, découpée en étapes.
Stdlib seulement : importé aussi par le runner de Pilote (autre venv).
Règle d'or : rien ici ne lève d'exception vers l'appelant ni ne bloque une réponse.
"""
from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("vitesse")

DB = Path(__file__).parent / "vitesse.db"
VIGIE_URL = "http://127.0.0.1:9191/api/live"
VIGIE_DELAI_S = 0.5
TEMP_CACHE_S = 10.0

COLONNES_REPONSES = [
    ("t", "REAL"), ("t_debut", "REAL"), ("source", "TEXT"), ("modele", "TEXT"), ("uid", "TEXT"),
    ("compte", "TEXT"), ("chat_id", "TEXT"), ("bascule_id", "INTEGER"),
    ("prompt_tokens", "INTEGER"), ("cache_tokens", "INTEGER"), ("lecture_s", "REAL"), ("attente_s", "REAL"),
    ("chargement_s", "REAL"),
    ("refl_tokens", "INTEGER"), ("refl_s", "REAL"), ("texte_tokens", "INTEGER"), ("texte_s", "REAL"),
    ("code_tokens", "INTEGER"), ("code_s", "REAL"), ("total_s", "REAL"),
    ("tokens_exacts", "INTEGER"), ("temps_estimes", "INTEGER"), ("decoupe_exacte", "INTEGER"),
    ("t_cpu", "REAL"), ("t_gpu", "REAL"), ("t_soc", "REAL"),
]
ETAPES_BASCULE = ["arret_halogen", "preparation_memoire", "chargement", "generation", "dechargement",
                  "redemarrage_halogen"]
COLONNES_BASCULES = [
    ("t_debut", "REAL"), ("t_fin", "REAL"), ("vers", "TEXT"), ("origine", "TEXT"), ("chat_id", "TEXT"),
    ("uid", "TEXT"), ("compte", "TEXT"), *[(f"{e}_s", "REAL") for e in ETAPES_BASCULE], ("relais_gpt_oss", "INTEGER"),
]
_NOMS_REPONSES = {c for c, _ in COLONNES_REPONSES}

_lock = threading.Lock()
_temp_cache: dict = {"t": 0.0, "v": None}
bascule_courante: "Bascule | None" = None


def _connexion() -> sqlite3.Connection:
    con = sqlite3.connect(DB, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def initialiser() -> None:
    with _lock, contextlib.closing(_connexion()) as con:
        con.execute("PRAGMA journal_mode=WAL")
        cols = ", ".join(f"{c} {t}" for c, t in COLONNES_REPONSES)
        con.execute(f"CREATE TABLE IF NOT EXISTS reponses (id INTEGER PRIMARY KEY AUTOINCREMENT, {cols})")
        cols = ", ".join(f"{c} {t}" for c, t in COLONNES_BASCULES)
        con.execute(f"CREATE TABLE IF NOT EXISTS bascules (id INTEGER PRIMARY KEY AUTOINCREMENT, {cols})")
        for table, colonnes in (("reponses", COLONNES_REPONSES), ("bascules", COLONNES_BASCULES)):   # colonnes ajoutées depuis
            presentes = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            for c, t in colonnes:
                if c not in presentes:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
        con.execute("CREATE INDEX IF NOT EXISTS reponses_modele_t ON reponses(modele, t)")
        con.execute("CREATE INDEX IF NOT EXISTS reponses_source_t ON reponses(source, t)")
        con.execute("CREATE INDEX IF NOT EXISTS bascules_t ON bascules(t_debut)")
        con.commit()


# ── Découpage texte / code ──────────────────────────────────────────────────────────────────
def _est_cloture(ligne: str) -> bool:
    s = ligne.lstrip(" \t")   # quelle que soit l'indentation : Qwen décale ses blocs dans les listes numérotées
    return s.startswith("```") or s.startswith("~~~")


class DecoupeCode:
    """Compte les caractères de texte et de code d'une réponse qui arrive par morceaux.
    Code = lignes entre deux clôtures ``` ou ~~~ (clôtures comprises). Une ligne n'est classée qu'une fois
    complète (une clôture peut être coupée entre deux morceaux) ; finir() classe la dernière."""

    def __init__(self):
        self.dans_code = False
        self.tampon = ""

    def _classer(self, ligne: str) -> tuple[int, int]:
        if _est_cloture(ligne):
            self.dans_code = not self.dans_code
            return 0, len(ligne)
        return (0, len(ligne)) if self.dans_code else (len(ligne), 0)

    def ajouter(self, texte: str) -> tuple[int, int]:
        t = c = 0
        self.tampon += texte
        while "\n" in self.tampon:
            ligne, self.tampon = self.tampon.split("\n", 1)
            dt, dc = self._classer(ligne + "\n")
            t, c = t + dt, c + dc
        return t, c

    def finir(self) -> tuple[int, int]:
        if not self.tampon:
            return 0, 0
        ligne, self.tampon = self.tampon, ""
        return self._classer(ligne)


# ── Températures (Vigie) ───────────────────────────────────────────────────────────────────
def temperatures() -> dict:
    now = time.time()
    if _temp_cache["v"] is not None and now - _temp_cache["t"] < TEMP_CACHE_S:
        return dict(_temp_cache["v"])
    v = {"t_cpu": None, "t_gpu": None, "t_soc": None}
    try:
        with urllib.request.urlopen(VIGIE_URL, timeout=VIGIE_DELAI_S) as r:
            s = (json.loads(r.read().decode() or "{}") or {}).get("sample") or {}
        v = {"t_cpu": s.get("cpu"), "t_gpu": s.get("gpu"), "t_soc": s.get("soc")}
    except Exception:  # noqa: BLE001 — Vigie arrêtée ou lente : pas de température
        pass
    _temp_cache.update(t=now, v=v)
    return dict(v)


# ── Écriture ──────────────────────────────────────────────────────────────────────────────
def enregistrer(ligne: dict) -> int | None:
    try:
        if not any(ligne.get(k) for k in ("prompt_tokens", "refl_tokens", "texte_tokens", "code_tokens")):
            return None   # réponse sans aucun compteur (erreur, réponse vide) : elle fausserait les moyennes
        d = {k: v for k, v in ligne.items() if k in _NOMS_REPONSES}
        d.setdefault("t", time.time())
        for k, v in temperatures().items():
            d.setdefault(k, v)
        cols = list(d)
        with _lock, contextlib.closing(_connexion()) as con:
            cur = con.execute(f"INSERT INTO reponses ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                              [d[c] for c in cols])
            con.commit()
            return cur.lastrowid
    except Exception:  # noqa: BLE001
        log.exception("Mesure de vitesse non enregistrée")
        return None


class Bascule:
    """Chrono d'une escalade : la ligne est créée à l'ouverture (id connu tout de suite), complétée à fermer()."""

    def __init__(self, vers: str, origine: str, chat_id: str | None, uid: str | None, compte: str | None):
        self.vers, self.origine = vers, origine
        self.chat_id, self.uid, self.compte = chat_id, uid, compte
        self.t_debut = time.time()
        self.durees: dict[str, float] = {}
        self.relais_gpt_oss = False
        self.id: int | None = None
        try:
            with _lock, contextlib.closing(_connexion()) as con:
                cur = con.execute("INSERT INTO bascules (t_debut, vers, origine, chat_id, uid, compte) VALUES (?,?,?,?,?,?)",
                                  (self.t_debut, vers, origine, chat_id, uid, compte))
                con.commit()
                self.id = cur.lastrowid
        except Exception:  # noqa: BLE001
            log.exception("Bascule non enregistrée")

    @contextlib.contextmanager
    def etape(self, nom: str):
        t0 = time.monotonic()
        try:
            yield
        finally:
            self.durees[nom] = self.durees.get(nom, 0.0) + time.monotonic() - t0

    def fermer(self) -> None:
        if self.id is None:
            return
        try:
            maj = {f"{e}_s": self.durees[e] for e in ETAPES_BASCULE if e in self.durees}
            maj.update(t_fin=time.time(), relais_gpt_oss=int(self.relais_gpt_oss),
                       vers="deepseek+gpt-oss" if self.relais_gpt_oss and self.vers == "deepseek" else self.vers)
            with _lock, contextlib.closing(_connexion()) as con:
                con.execute(f"UPDATE bascules SET {', '.join(f'{k}=?' for k in maj)} WHERE id=?", [*maj.values(), self.id])
                con.commit()
        except Exception:  # noqa: BLE001
            log.exception("Fin de bascule non enregistrée")


def nouvelle_bascule(vers: str, origine: str, chat_id: str | None, uid: str | None, compte: str | None) -> Bascule:
    return Bascule(vers, origine, chat_id, uid, compte)


# ── Mesure d'un flux SSE (chat) ─────────────────────────────────────────────────────────────
def _repartir(total: int, parts: list[float]) -> list[int]:
    """Répartit `total` entiers au prorata de `parts` (somme exacte, le reste va à la dernière part)."""
    s = sum(parts)
    if total <= 0 or s <= 0:
        return [0] * len(parts)
    out = [round(total * p / s) for p in parts[:-1]]
    out.append(total - sum(out))
    return out


class MesureFlux:
    """Mesure UN appel à un moteur en observant ses morceaux SSE (objets JSON décodés).
    Lecture = création → premier morceau du modèle ; chaque intervalle suivant est attribué à la phase du morceau
    (réflexion, ou réponse — répartie texte/code au prorata des caractères). 1 morceau ≈ 1 token, recalé sur le total
    exact du moteur s'il le donne (timings.predicted_n de Halogen, usage.completion_tokens d'Ollama)."""

    def __init__(self, modele: str, source: str = "chat", uid: str | None = None, chat_id: str | None = None,
                 compte: str | None = None):
        self.ligne = {"modele": modele, "source": source, "uid": uid, "chat_id": chat_id, "compte": compte,
                      "t_debut": time.time()}
        if bascule_courante is not None:   # réponse produite pendant une bascule (GPT-OSS choisi avec 🧬)
            self.ligne["bascule_id"] = bascule_courante.id
        self.t0 = time.monotonic()
        self.t_dernier: float | None = None
        self.lecture_s: float | None = None
        self.n_refl = 0
        self.p_texte = self.p_code = 0.0      # poids en « tokens » : 1 par morceau, appel d'outil ≈ caractères / 3,5
        self.s_refl = self.s_texte = self.s_code = 0.0
        self.decoupe = DecoupeCode()
        self.total_exact: int | None = None
        self.prompt_ms: float | None = None   # lecture vue par le moteur (Halogen), sans la file d'attente
        self.fini = False

    def morceau(self, obj: dict) -> None:
        try:
            timings, usage = obj.get("timings") or {}, obj.get("usage") or {}
            if timings.get("predicted_n"):
                self.total_exact = int(timings["predicted_n"])
            elif usage.get("completion_tokens"):
                self.total_exact = int(usage["completion_tokens"])
            if timings.get("prompt_n") is not None:   # Halogen : prompt_n = relus seulement, cache_n à part
                self.ligne["prompt_tokens"] = int(timings["prompt_n"]) + int(timings.get("cache_n") or 0)
            elif usage.get("prompt_tokens") is not None:
                self.ligne["prompt_tokens"] = int(usage["prompt_tokens"])
            if timings.get("cache_n") is not None:
                self.ligne["cache_tokens"] = int(timings["cache_n"])
            if timings.get("prompt_ms") is not None:
                self.prompt_ms = float(timings["prompt_ms"])
            choix = obj.get("choices") or [{}]
            delta = (choix[0] or {}).get("delta") or {}
            refl = delta.get("reasoning_content") or delta.get("reasoning")
            contenu = delta.get("content")
            outils = "".join(((tc or {}).get("function") or {}).get("arguments") or "" for tc in delta.get("tool_calls") or [])
            if not refl and not contenu and not outils:
                return
            now = time.monotonic()
            ecart = None if self.t_dernier is None else now - self.t_dernier
            if ecart is None:
                self.lecture_s = now - self.t0
            self.t_dernier = now
            if refl:
                self.n_refl += 1
                self.s_refl += ecart or 0.0
                return
            if contenu:   # le morceau va à sa catégorie : code s'il est dans un bloc ``` (ou l'ouvre/le ferme)
                etait = self.decoupe.dans_code
                self.decoupe.ajouter(contenu)
                code = etait or self.decoupe.dans_code or _est_cloture(contenu.strip("\n"))
                if code:
                    self.p_code += 1
                    self.s_code += ecart or 0.0
                else:
                    self.p_texte += 1
                    self.s_texte += ecart or 0.0
            else:         # arguments d'un appel d'outil (écrire un fichier…) = code ; Halogen peut les livrer d'un bloc
                self.p_code += max(len(outils) / 3.5, 1.0)
                self.s_code += ecart or 0.0
        except Exception:  # noqa: BLE001
            log.exception("Morceau de flux illisible pour la mesure")

    def terminer(self) -> int | None:
        if self.fini:
            return None
        self.fini = True
        try:
            if self.t_dernier is None:
                return None
            poids = [self.n_refl, self.p_texte, self.p_code]
            total = self.total_exact or round(sum(poids))
            n_refl, texte_tok, code_tok = _repartir(total, poids)
            texte_s, code_s = self.s_texte, self.s_code
            lecture, attente = self.lecture_s, None
            if self.prompt_ms is not None:
                lecture = self.prompt_ms / 1000
                attente = max(self.lecture_s - lecture, 0.0)
            # 03/12/2026 : Halogen livre souvent les arguments d'un outil d'un seul bloc → 84 tokens « écrits » en 6 ms
            # (12 764 tok/s affichés). Au-delà d'une vitesse impossible, la découpe texte/code n'est pas une mesure :
            # on garde les tokens et le temps total, mais la phase n'entre plus dans les vitesses par phase.
            exacte = 1
            for tok, sec in ((texte_tok, texte_s), (code_tok, code_s)):
                if tok and (sec <= 0 or tok / sec > PLAFOND_PHASE_TOK_S):
                    exacte = 0
            self.ligne.update(lecture_s=lecture, attente_s=attente, refl_tokens=n_refl, refl_s=self.s_refl,
                              texte_tokens=texte_tok, texte_s=texte_s, code_tokens=code_tok, code_s=code_s,
                              total_s=time.monotonic() - self.t0, tokens_exacts=int(bool(self.total_exact)),
                              temps_estimes=0, decoupe_exacte=exacte, chargement_s=0.0)
            return enregistrer(self.ligne)
        except Exception:  # noqa: BLE001
            log.exception("Mesure de flux non terminée")
            return None


# ── Compteurs des moteurs (réponses non streamées : Pilote, DeepSeek, GPT-OSS) ─────────────
def _texte_code(contenu: str) -> tuple[int, int]:
    d = DecoupeCode()
    t, c = d.ajouter(contenu or "")
    t2, c2 = d.finir()
    return t + t2, c + c2


def _phases(n_refl: int, n_rep: int, car_texte: int, car_code: int, duree_ecriture: float) -> dict:
    texte, code = _repartir(n_rep, [car_texte, car_code])
    tot = n_refl + texte + code
    part = (lambda n: duree_ecriture * n / tot) if tot else (lambda n: 0.0)
    return {"refl_tokens": n_refl, "refl_s": part(n_refl), "texte_tokens": texte, "texte_s": part(texte),
            "code_tokens": code, "code_s": part(code)}


def depuis_halogen(data: dict, duree_s: float, compte: str, source: str = "pilote") -> dict:
    """Ligne pour une réponse NON streamée de Halogen (Pilote). Lecture et tokens exacts ; temps par phase au prorata."""
    usage, timings = data.get("usage") or {}, data.get("timings") or {}
    msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
    t, c = _texte_code(msg.get("content") or "")
    c += sum(len((tc.get("function") or {}).get("arguments") or "") for tc in msg.get("tool_calls") or [])
    n_refl = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    n_rep = max(int(usage.get("completion_tokens") or 0) - n_refl, 0)
    ligne = {"source": source, "modele": data.get("model") or "halogen-qwen3.8-flash-next", "compte": compte,
             "t_debut": time.time() - duree_s, "prompt_tokens": usage.get("prompt_tokens"),
             "cache_tokens": timings.get("cache_n"), "lecture_s": (timings.get("prompt_ms") or 0) / 1000,
             "chargement_s": 0.0, "total_s": duree_s, "tokens_exacts": 1, "temps_estimes": 1}
    ligne.update(_phases(n_refl, n_rep, t, c, (timings.get("predicted_ms") or 0) / 1000))
    ligne["attente_s"] = max(duree_s - ((timings.get("prompt_ms") or 0) + (timings.get("predicted_ms") or 0)) / 1000, 0.0)
    return ligne


def depuis_ollama_natif(data: dict, modele: str, source: str = "bascule") -> dict:
    """Ligne pour une réponse NON streamée de l'API native d'Ollama (/api/chat) : DeepSeek-R1, GPT-OSS."""
    msg = data.get("message") or {}
    pensee, contenu = msg.get("thinking") or "", msg.get("content") or ""
    if not pensee and contenu.lstrip().startswith("<think>") and "</think>" in contenu:
        pensee, contenu = contenu.split("</think>", 1)
    t, c = _texte_code(contenu)
    n = int(data.get("eval_count") or 0)
    n_refl, n_rep = _repartir(n, [len(pensee), t + c])
    total = sum((data.get(k) or 0) for k in ("load_duration", "prompt_eval_duration", "eval_duration")) / 1e9
    ligne = {"source": source, "modele": modele, "t_debut": time.time() - total,
             "prompt_tokens": data.get("prompt_eval_count"), "lecture_s": (data.get("prompt_eval_duration") or 0) / 1e9,
             "chargement_s": (data.get("load_duration") or 0) / 1e9, "total_s": (data.get("total_duration") or 0) / 1e9 or total,
             "tokens_exacts": 1, "temps_estimes": 1}
    b = bascule_courante
    if b is not None:
        ligne.update(bascule_id=b.id, uid=b.uid, compte=b.compte, chat_id=b.chat_id)
    ligne.update(_phases(n_refl, n_rep, t, c, (data.get("eval_duration") or 0) / 1e9))
    return ligne


PLAFOND_PHASE_TOK_S = 400.0   # record réel d'écriture ≈ 153 tok/s : au-dessus = arrivée en rafale, pas une vitesse


# ── Requêtes de la page ⚡ Vitesse des IA ───────────────────────────────────────────────────
# `qui` = {"uid": str, "admin": bool}. Non admin : tout sauf les noms (spec § 6.2), masqué ICI, côté serveur.
PHASES = ("lect", "ecr", "refl", "texte", "code")   # ecr = écriture, toutes phases confondues (exacte partout)
_V_SQL = {
    "v_lect": "CASE WHEN lecture_s > 0 AND prompt_tokens - COALESCE(cache_tokens, 0) > 0 "
              "THEN (prompt_tokens - COALESCE(cache_tokens, 0)) / lecture_s END",
    "v_ecr": "CASE WHEN COALESCE(refl_s,0) + COALESCE(texte_s,0) + COALESCE(code_s,0) > 0 "
             "AND COALESCE(refl_tokens,0) + COALESCE(texte_tokens,0) + COALESCE(code_tokens,0) > 0 "
             "THEN (COALESCE(refl_tokens,0) + COALESCE(texte_tokens,0) + COALESCE(code_tokens,0)) * 1.0 "
             "/ (COALESCE(refl_s,0) + COALESCE(texte_s,0) + COALESCE(code_s,0)) END",
    # par phase : seulement là où la phase est VRAIMENT mesurée (pas les temps répartis au prorata)
    "v_refl": "CASE WHEN COALESCE(temps_estimes,0) = 0 AND refl_s > 0 AND refl_tokens > 0 THEN refl_tokens / refl_s END",
    "v_texte": "CASE WHEN COALESCE(temps_estimes,0) = 0 AND decoupe_exacte = 1 AND texte_s > 0 AND texte_tokens > 0 THEN texte_tokens / texte_s END",
    "v_code": "CASE WHEN COALESCE(temps_estimes,0) = 0 AND decoupe_exacte = 1 AND code_s > 0 AND code_tokens > 0 THEN code_tokens / code_s END",
}
_SELECT = "SELECT *, " + ", ".join(f"{e} AS {k}" for k, e in _V_SQL.items()) + " FROM reponses"
_TRIS = _NOMS_REPONSES | set(_V_SQL) | {"id"}
_TEMPS = ("t_cpu", "t_gpu", "t_soc")


def _lire(sql: str, params=()) -> list[dict]:
    with contextlib.closing(_connexion()) as con:
        return [dict(r) for r in con.execute(sql, params)]


def _masquer(ligne: dict, qui: dict) -> dict:
    if qui.get("admin"):
        return ligne
    l = dict(ligne)
    compte = l.get("compte") or ""
    if compte.startswith("pilote:"):
        l["compte"] = "Pilote"
    elif l.get("uid") != qui.get("uid"):
        l["compte"] = None
    for k in ("uid", "chat_id", *_TEMPS):
        l.pop(k, None)
    return l


def _depuis(jours: int) -> float:
    return time.time() - max(int(jours or 30), 1) * 86400


def _vitesse(l: dict, phase: str) -> float | None:
    return l.get("v_" + phase)


def noms_modeles() -> list[str]:
    return [r["modele"] for r in _lire("SELECT DISTINCT modele FROM reponses WHERE modele IS NOT NULL ORDER BY modele")]


SOURCES = ("chat", "pilote", "bascule", "test")


def _spark(modele: str, w: str, params: list) -> list[list[float]]:
    """Vitesse d'écriture moyenne par seau, agrégée par SQLite (petite courbe de l'accueil)."""
    bornes = _lire(f"SELECT MIN(t) a, MAX(t) b FROM reponses WHERE {w} AND modele = ?", (*params, modele))[0]
    if bornes["a"] is None:
        return []
    pas = _choisir_pas([bornes["a"], bornes["b"]])
    off = time.localtime().tm_gmtoff
    return [[r["s"], r["v"]] for r in _lire(
        f"SELECT ((CAST(t + {off} AS INTEGER) / {pas}) * {pas} - {off}) s, AVG(v) v FROM (SELECT t, {_V_SQL['v_ecr']} v "
        f"FROM reponses WHERE {w} AND modele = ?) WHERE v IS NOT NULL GROUP BY s ORDER BY s", (*params, modele))]


def _filtre(jours: int, sources: list[str] | None) -> tuple[str, list]:
    w, params = "t >= ?", [_depuis(jours)]
    sources = [x for x in (sources or []) if x in SOURCES]
    if sources:
        w += f" AND source IN ({', '.join('?' * len(sources))})"
        params += sources
    return w, params


def modeles(qui: dict, jours: int, sources: list[str] | None = None) -> list[dict]:
    """Agrégats par modèle, calculés par SQLite. `ecr` (écriture) est comparable entre tous les modèles ;
    refl/texte/code ne viennent que des mesures exactes (chat) — `n` dit sur combien de réponses."""
    w, params = _filtre(jours, sources)
    base = _lire("SELECT modele, COUNT(*) n, SUM(COALESCE(lecture_s,0)) d0, SUM(COALESCE(refl_s,0)) d1, "
                 "SUM(COALESCE(texte_s,0)) d2, SUM(COALESCE(code_s,0)) d3, AVG(t_gpu) tg, AVG(attente_s) att "
                 f"FROM reponses WHERE {w} GROUP BY modele ORDER BY modele", params)
    srcs = _lire(f"SELECT modele, source, COUNT(*) n FROM reponses WHERE {w} GROUP BY modele, source", params)
    par_phase = {}
    for p in PHASES:
        sous = f"SELECT modele, t, {_V_SQL['v_' + p]} v FROM reponses WHERE {w}"
        # date du record : requête à part (avec MAX et MIN ensemble, SQLite ne garantit pas la ligne de t)
        quand = {r["modele"]: r["t"] for r in _lire(
            f"SELECT modele, t FROM (SELECT modele, t, v, ROW_NUMBER() OVER (PARTITION BY modele ORDER BY v DESC, t DESC) rg "
            f"FROM ({sous}) WHERE v IS NOT NULL) WHERE rg = 1", params)}
        for r in _lire(f"SELECT modele, AVG(v) moy, MAX(v) mx, MIN(v) mn, COUNT(v) n FROM ({sous}) "
                       "WHERE v IS NOT NULL GROUP BY modele", params):
            par_phase[(r["modele"], p)] = {"moy": r["moy"], "max": r["mx"], "min": r["mn"],
                                           "max_t": quand.get(r["modele"]), "n": r["n"]}
    out = []
    for b in base:
        mod = b["modele"] or "?"
        durees = [b["d0"], b["d1"], b["d2"], b["d3"]]
        tot = sum(durees)
        m = {"modele": mod, "n_total": b["n"],
             "n_par_source": {r["source"]: r["n"] for r in srcs if r["modele"] == b["modele"]},
             "phases": {p: par_phase.get((b["modele"], p), {"moy": None, "max": None, "min": None, "max_t": None, "n": 0})
                        for p in PHASES},
             "part": [d / tot for d in durees] if tot else [0.25] * 4, "attente_moy": b["att"]}
        m["spark"] = _spark(b["modele"], w, params)
        if qui.get("admin"):
            m["t_gpu_moy"] = b["tg"]
        out.append(m)
    return out


PAS_POSSIBLES = (300, 900, 3600, 10800, 21600, 86400)   # 5 min, 15 min, 1 h, 3 h, 6 h, 1 jour
POINTS_MIN = 12


def _choisir_pas(ts: list[float]) -> int:
    """Le plus grand pas qui donne encore au moins POINTS_MIN points sur la durée réellement couverte par les mesures."""
    etendue = (max(ts) - min(ts)) if ts else 0
    for pas in reversed(PAS_POSSIBLES):
        if etendue / pas >= POINTS_MIN:
            return pas
    return PAS_POSSIBLES[0]


def _seau(t: float, pas: int) -> float:
    """Début du seau (heure locale : un seau d'un jour commence à minuit)."""
    if pas >= 86400:
        lt = time.localtime(t)
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    off = time.localtime(t).tm_gmtoff
    return float((int(t + off) // pas) * pas - off)


def series(qui: dict, modeles_: list[str], mesures: list[str], stats: list[str], jours: int,
           sources: list[str] | None = None) -> dict:
    import statistics
    mesures = [m for m in mesures if m in (*PHASES, "temp")]
    if "temp" in mesures and not qui.get("admin"):
        raise ValueError("températures réservées à l'administrateur")
    stats = [s for s in stats if s in ("moy", "med", "max", "min")]
    points: dict = {m: {me: {st: [] for st in stats} for me in mesures} for m in modeles_}
    nombres: dict = {m: {me: 0 for me in mesures} for m in modeles_}
    if not modeles_:
        return {"pas": PAS_POSSIBLES[-1], "points": points, "n": nombres, "etendue": None}
    w, params = _filtre(jours, sources)
    lignes = _lire(_SELECT + f" WHERE {w} AND modele IN ({', '.join('?' * len(modeles_))}) ORDER BY t",
                   (*params, *modeles_))
    pas = _choisir_pas([l["t"] for l in lignes])
    calc = {"moy": lambda v: sum(v) / len(v), "med": statistics.median, "max": max, "min": min}
    for mod in modeles_:
        ls = [l for l in lignes if l["modele"] == mod]
        for me in mesures:
            seaux: dict[float, list[float]] = {}
            for l in ls:
                v = l.get("t_gpu") if me == "temp" else _vitesse(l, me)
                if v is not None:
                    seaux.setdefault(_seau(l["t"], pas), []).append(v)
                    nombres[mod][me] += 1
            for st in stats:
                points[mod][me][st] = [[t, calc[st](vs)] for t, vs in sorted(seaux.items())]
    etendue = [_seau(lignes[0]["t"], pas), _seau(lignes[-1]["t"], pas)] if lignes else None
    return {"pas": pas, "points": points, "n": nombres, "etendue": etendue}


def historique(qui: dict, filtres: dict, tri: str, sens: str, page: int, par_page: int = 100) -> dict:
    if tri not in _TRIS or (not qui.get("admin") and tri in ("compte", "uid", "chat_id", *_TEMPS)):
        raise ValueError(f"tri inconnu : {tri}")
    sens = "ASC" if str(sens).lower() == "asc" else "DESC"
    where, params = ["t >= ?"], [_depuis(filtres.get("jours") or 30)]
    for cle, col in (("modeles", "modele"), ("sources", "source")):
        if filtres.get(cle):
            where.append(f"{col} IN ({', '.join('?' * len(filtres[cle]))})")
            params += list(filtres[cle])
    if filtres.get("comptes") and qui.get("admin"):
        where.append(f"compte IN ({', '.join('?' * len(filtres['comptes']))})")
        params += list(filtres["comptes"])
    w = " WHERE " + " AND ".join(where)
    with contextlib.closing(_connexion()) as con:
        total = con.execute("SELECT COUNT(*) FROM reponses" + w, params).fetchone()[0]
    par_page = max(1, min(int(par_page), 500))
    page = max(1, int(page or 1))
    lignes = _lire(f"SELECT * FROM ({_SELECT}{w}) ORDER BY {tri} {sens} NULLS LAST, id DESC LIMIT ? OFFSET ?",
                   (*params, par_page, (page - 1) * par_page))
    out = {"total": total, "page": page, "par_page": par_page, "lignes": [_masquer(l, qui) for l in lignes]}
    if qui.get("admin"):
        out["comptes"] = [r["compte"] for r in _lire("SELECT DISTINCT compte FROM reponses WHERE compte IS NOT NULL ORDER BY compte")]
    return out


def bascules_liste(qui: dict, jours: int) -> list[dict]:
    bs = _lire("SELECT * FROM bascules WHERE t_debut >= ? ORDER BY t_debut DESC", (_depuis(jours),))
    if not bs:
        return []
    ids = [b["id"] for b in bs]
    liees = _lire(f"SELECT bascule_id, modele, refl_tokens, texte_tokens, code_tokens, total_s FROM reponses "
                  f"WHERE bascule_id IN ({', '.join('?' * len(ids))})", ids)
    for b in bs:
        b["reponses"] = [r for r in liees if r["bascule_id"] == b["id"]]
        if not qui.get("admin"):
            for k in ("uid", "compte", "chat_id"):
                b.pop(k, None)
            b["origine"] = "pilote" if b.get("origine") == "pilote" else "chat"
    return bs
