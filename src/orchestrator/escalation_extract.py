# ===== VERBATIM EXTRACT of orchestrator.py (the full file is private: it also holds accounts, UI and network code). =====
# Line numbers refer to the original file. Comments/prompts are in French (original). See docs/ESCALATION.md for the English walkthrough.

# ---- orchestrator.py lines 122,140 ----
@app.post("/pilote/deepseek")
def pilote_deepseek(body: dict, request: Request):
    """Le Pilote (runner local) fait analyser un blocage par DeepSeek-R1 : même chemin que l'outil
    analyse_approfondie (pause de Halogen, DeepSeek, relance). Réservé aux appels locaux."""
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        return JSONResponse({"erreur": "réservé au poste"}, status_code=403)
    dossier = str(body.get("dossier") or "")[:120_000]
    if len(dossier) < 200:
        return JSONResponse({"erreur": "dossier trop court"}, status_code=400)
    projet = str(body.get("projet") or "")[:120] or None   # ⚡ Vitesse des IA : bascule rattachée au projet
    try:
        if body.get("modele") == "gpt":
            analyse, _src = _reflexion(dossier, int(body.get("max_tokens") or 16384), "gpt", "pilote", projet)
            return {"analyse": analyse, "source": "gpt"}
        return {"analyse": _run_deep_tool(dossier, int(body.get("max_tokens") or 16384), "pilote", projet)}
    except Exception as e:  # noqa: BLE001
        log.exception("Analyse DeepSeek pour le Pilote impossible")
        return JSONResponse({"erreur": f"{type(e).__name__}: {e}"[:500]}, status_code=500)


# ---- orchestrator.py lines 255,269 ----
# 65536 = le plafond PAR REQUÊTE que Halogen impose lui-même (voir /health -> max_tokens_cap), pas une limite arbitraire de notre part :
# Halogen traite une requête à la fois (batch-1), donc une génération plus longue monopoliserait le GPU et bloquerait tout le reste.
# Le contexte total (prompt + historique + réponse) reste plafonné séparément par halogen_num_ctx (262144 actuellement, réglable via /settings, jusqu'à 524288).

OLLAMA_CHAT_URL = "http://127.0.0.1:11434/v1/chat/completions"
OLLAMA_NATIVE_CHAT_URL = "http://127.0.0.1:11434/api/chat"
DEEPSEEK_MODEL = "deepseek-r1:70b"
DEEPSEEK_MAX_CTX = 131072  # plafond natif du modèle, non modifiable au-delà
DEEPSEEK_WEIGHTS_GIB = 42  # poids du modèle en RAM, à soustraire du calcul "safe"
DEEPSEEK_BYTES_PER_TOKEN = 350_000  # taille KV cache/token, mesurée empiriquement
GPT_OSS_MODEL = "gpt-oss:120b"  # relais quand DeepSeek-R1 ne trouve pas (08/11/2026)
GPT_OSS_MAX_CTX = 131072
GPT_OSS_WEIGHTS_GIB = 65
GPT_OSS_BYTES_PER_TOKEN = 80_000  # KV cache léger (MoE, fenêtre glissante une couche sur deux), estimation prudente
SAFE_MARGIN_GIB = 15  # marge de sécurité laissée au reste du système

# ---- orchestrator.py lines 5940,5945 ----
def _mem_available_gib() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / (1024 * 1024)
    return 0.0


# ---- orchestrator.py lines 6191,6202 ----
DEEPSEEK_SYSTEM_PROMPT = (
    "Tu es un modèle de raisonnement profond appelé en renfort par un orchestrateur "
    "local. Un autre modèle (Qwen3.8-Flash-Next) a jugé cette tâche trop complexe "
    "pour lui — analyse le problème en détail (code, documents, logique) et produis "
    "une solution ou une analyse structurée et actionnable. Ta réponse sera transmise "
    "telle quelle à ce modèle plus léger pour qu'il rédige la réponse finale à "
    "l'utilisateur : sois clair, précis, et donne directement la solution/le "
    "raisonnement, pas juste des pistes.\n\n"
    "Termine OBLIGATOIREMENT par une dernière ligne seule : « VERDICT: RÉSOLU » si tu as une "
    "solution fiable, ou « VERDICT: NON RÉSOLU » si tu n'as pas trouvé (un autre modèle prendra alors le relais)."
)


# ---- orchestrator.py lines 6254,6283 ----
def _vigie_allows_deepseek() -> bool:
    try:
        info = requests.get(VIGIE_LOAD_URL, timeout=1).json()
    except Exception:  # noqa: BLE001
        return True
    if not info.get("allow_deepseek", True):
        log.warning("Escalade DeepSeek bloquée par Vigie (état %s : %s) — on reste sur Qwen",
                    info.get("level"), info.get("reason"))
        return False
    return True


def _systemctl(action: str, unit: str) -> None:
    subprocess.run(["systemctl", "--user", action, unit], check=True, timeout=60)


def _wait_halogen(up: bool, timeout_s: int) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            r = requests.get(HALOGEN_MODELS_URL, timeout=3)
            if up and r.status_code == 200:
                return True
        except requests.RequestException:
            if not up:
                return True
        time.sleep(2)
    return False



# ---- orchestrator.py lines 6284,6310 ----
def _stop_halogen() -> None:
    log.info("Arrêt de Halogen pour libérer la RAM...")
    _systemctl("stop", HALOGEN_SERVICE)
    _wait_halogen(up=False, timeout_s=HALOGEN_STOP_TIMEOUT_S)


def _compact_memory() -> None:
    """Force la compaction mémoire du noyau avant de relancer Halogen — réduit
    les ralentissements (parfois plusieurs minutes) dus à la fragmentation
    après le gros pic d'utilisation de DeepSeek."""
    try:
        subprocess.run(
            ["sudo", "-n", "/usr/local/bin/compact-memory.sh"], check=True, timeout=30
        )
        log.info("Compaction mémoire effectuée")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        log.warning("Compaction mémoire indisponible, poursuite sans: %s", exc)


def _start_halogen() -> None:
    _compact_memory()
    log.info("Redémarrage de Halogen...")
    _systemctl("start", HALOGEN_SERVICE)
    if not _wait_halogen(up=True, timeout_s=HALOGEN_START_TIMEOUT_S):
        raise RuntimeError("Halogen n'a pas redémarré à temps")



# ---- orchestrator.py lines 6447,6540 ----
COMPACT_FOR_DEEPSEEK_INSTRUCTION = (
    "Tu dois préparer un briefing pour DeepSeek-R1 avant de lui passer la main. DeepSeek-R1 "
    "n'est PAS là pour revoir toute la structure du projet ni relire toute la conversation — "
    "il va analyser UN problème précis, raisonner dessus, et te renvoyer une solution avant "
    "que tu reprennes la main pour répondre à l'utilisateur. Rédige donc un briefing concis "
    "contenant exactement ce qui est nécessaire, rien de plus :\n"
    "1. Le problème exact à résoudre, formulé clairement.\n"
    "2. Le contexte technique strictement indispensable pour le comprendre (pas tout "
    "l'historique de la conversation — seulement ce qui touche directement à ce problème).\n"
    "3. Ce qui a déjà été essayé ou écarté, si pertinent.\n"
    "4. La question précise à laquelle DeepSeek doit répondre.\n"
    "Sois complet sur le problème lui-même, mais concis sur le reste — pas de bavardage, pas "
    "de politesse, pas de récapitulatif de ce qui fonctionne déjà et n'a rien à voir. "
    "Réponds UNIQUEMENT avec ce briefing, rien d'autre."
)


def _compact_for_deepseek(messages: list[dict]) -> str:
    """Au lieu de renvoyer tout l'historique brut à DeepSeek (coûteux, et DeepSeek n'a pas
    besoin de tout), on demande d'abord à Qwen de rédiger lui-même un briefing concis — juste
    le problème, le contexte technique indispensable, ce qui a déjà été essayé, et la question
    précise. Si l'appel de compactage échoue pour une raison quelconque, on retombe sur
    l'historique brut (tronqué au budget DeepSeek) plutôt que de bloquer l'escalade."""
    compact_request = messages + [{"role": "user", "content": COMPACT_FOR_DEEPSEEK_INSTRUCTION}]
    if _estimate_tokens(messages) > 60_000:
        log.info("Historique trop long pour un briefing Halogen (~%d jetons) : troncature directe", _estimate_tokens(messages))
        compact_request = None
    try:
        if compact_request is None:
            raise RuntimeError("briefing ignoré")
        result = _call_halogen(compact_request, max_tokens=4096)
        briefing = result["choices"][0]["message"]["content"].strip()
        if briefing:
            log.info("Briefing compacté pour DeepSeek-R1 (%d caractères, historique brut: %d)",
                      len(briefing), _estimate_tokens(messages) * 4)
            return briefing
    except Exception:  # noqa: BLE001
        log.exception("Échec du compactage avant escalade DeepSeek — repli sur l'historique brut tronqué")
    fallback = _truncate_messages_to_budget(messages, DEEPSEEK_SAFE_TOKEN_BUDGET)
    return "\n\n".join(
        f"[{m.get('role')}] {m.get('content')}"
        for m in fallback
        if isinstance(m.get("content"), str)
    )


def _call_deepseek(messages: list[dict], max_tokens: int) -> str:
    deepseek_messages = _effort_pour_ollama([{"role": "system", "content": DEEPSEEK_SYSTEM_PROMPT}] + [
        m for m in messages if m.get("role") != "system"
    ], DEEPSEEK_MODEL)
    num_ctx = _resolve_deepseek_num_ctx(load_settings())
    log.info("DeepSeek-R1 appelé avec un contexte de %d tokens", num_ctx)
    # API NATIVE d'Ollama : l'endpoint /v1 (OpenAI) ignore options.num_ctx et plafonne au contexte par
    # défaut (32768) → « request (61908 tokens) exceeds the available context size » (07/11/2026).
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": deepseek_messages,
        "stream": False,
        "options": {"num_ctx": num_ctx, "num_predict": max_tokens},
    }
    r = requests.post(OLLAMA_NATIVE_CHAT_URL, json=payload, timeout=1800)
    _raise_with_detail(r)
    data = r.json()
    _noter_ollama(data, DEEPSEEK_MODEL)
    return data["message"]["content"]


def _noter_ollama(data: dict, modele: str) -> None:
    """⚡ Vitesse des IA : compteurs d'Ollama → une ligne ; le chargement du modèle compte aussi dans la bascule."""
    try:
        vitesse.enregistrer(vitesse.depuis_ollama_natif(data, modele))
        b = vitesse.bascule_courante
        if b is not None and data.get("load_duration"):
            charge = data["load_duration"] / 1e9   # sorti de l'étape « generation » qui entoure l'appel
            b.durees["chargement"] = b.durees.get("chargement", 0.0) + charge
            b.durees["generation"] = b.durees.get("generation", 0.0) - charge
    except Exception:  # noqa: BLE001
        log.exception("Mesure de vitesse Ollama impossible")


def _unload_deepseek() -> None:
    log.info("Déchargement de DeepSeek-R1 d'Ollama...")
    subprocess.run(["ollama", "stop", DEEPSEEK_MODEL], timeout=30)


# ── Relais GPT-OSS 120b (08/11/2026) ───────────────────────────────────────────────────────────────
# Chaîne de réflexion : Halogen en pause → DeepSeek-R1 → s'il ne trouve pas (verdict NON RÉSOLU, réponse
# vide/trop courte ou erreur) → GPT-OSS 120b, dans la MÊME pause de Halogen (pas de redémarrage entre les
# deux, la fragmentation mémoire au redémarrage est le point fragile). Un seul modèle lourd chargé à la fois :
# tout Ollama est vidé avant chaque chargement. GPT-OSS (~65 Go) ne tient JAMAIS à côté de Halogen (~63 Go).
_BASCULE_LOCK = threading.Lock()  # une seule pause de Halogen à la fois (deux escalades simultanées = chaos)
COMFY_URL = "http://127.0.0.1:8188"
VERDICT_RE = re.compile(r"^\W*VERDICT\s*:\s*(NON\s+R[ÉE]SOLU|R[ÉE]SOLU)\W*$", re.IGNORECASE | re.MULTILINE)


# ---- orchestrator.py lines 6541,6742 ----
GPT_OSS_SYSTEM_PROMPT = (
    "Tu es un modèle de raisonnement appelé en DERNIER RECOURS par un orchestrateur local. Un premier "
    "modèle (Qwen3.8-Flash-Next) a bloqué, puis un second (DeepSeek-R1) n'a pas trouvé de solution fiable. "
    "Analyse le problème à neuf, sans reprendre aveuglément les pistes déjà écartées, et produis une solution "
    "ou une analyse structurée et actionnable, en français. Ta réponse sera transmise à Qwen qui rédigera la "
    "réponse finale. Si tu n'es pas sûr, dis précisément ce qui reste incertain et comment le vérifier."
)


def _ollama_charges() -> list[str]:
    try:
        return [m.get("name") or m.get("model") for m in
                requests.get("http://127.0.0.1:11434/api/ps", timeout=5).json().get("models", [])]
    except Exception:  # noqa: BLE001
        return []


def _vider_ollama() -> None:
    """Décharge TOUS les modèles Ollama (y compris ceux du sélecteur 🧬) et attend qu'ils soient partis."""
    for name in _ollama_charges():
        log.info("Déchargement d'Ollama : %s", name)
        subprocess.run(["ollama", "stop", name], timeout=30)
    deadline = time.monotonic() + 30
    while _ollama_charges() and time.monotonic() < deadline:
        time.sleep(1)


def _preparer_memoire(modele: str, besoin_gib: float) -> None:
    """Sécurité avant de charger un modèle lourd (Halogen déjà arrêté) : Ollama vidé, puis si la RAM libre
    reste insuffisante, on demande à ComfyUI de lâcher ses modèles en cache — SEULEMENT s'il ne crée rien."""
    _vider_ollama()
    libre = _mem_available_gib()
    if libre >= besoin_gib + SAFE_MARGIN_GIB:
        log.info("Mémoire prête pour %s : %.0f Gio libres", modele, libre)
        return
    try:
        q = requests.get(f"{COMFY_URL}/queue", timeout=3).json()
        if q.get("queue_running") or q.get("queue_pending"):
            log.warning("RAM juste pour %s (%.0f Gio) mais ComfyUI crée : on ne le touche pas", modele, libre)
            return
        requests.post(f"{COMFY_URL}/free", json={"unload_models": True, "free_memory": True}, timeout=10)
        time.sleep(3)
        log.info("ComfyUI vidé pour %s : %.0f → %.0f Gio libres", modele, libre, _mem_available_gib())
    except Exception:  # noqa: BLE001
        pass


def _call_gpt_oss(messages: list[dict], max_tokens: int) -> str:
    settings = load_settings()
    num_ctx = GPT_OSS_MAX_CTX
    if settings.get("safe_mode", True):
        dispo = _mem_available_gib() - GPT_OSS_WEIGHTS_GIB - SAFE_MARGIN_GIB
        num_ctx = max(4096, min(GPT_OSS_MAX_CTX, int(max(dispo, 0) * 1024**3 / GPT_OSS_BYTES_PER_TOKEN)))
    log.info("GPT-OSS 120b appelé (contexte %d, effort high)", num_ctx)
    payload = {
        "model": GPT_OSS_MODEL,
        "messages": [{"role": "system", "content": GPT_OSS_SYSTEM_PROMPT}] + [m for m in messages if m.get("role") != "system"],
        "stream": False,
        "think": "high",  # niveau de réflexion natif de gpt-oss : low / medium / high
        "options": {"num_ctx": num_ctx, "num_predict": max(max_tokens, 16384)},
    }
    r = requests.post(OLLAMA_NATIVE_CHAT_URL, json=payload, timeout=1800)
    _raise_with_detail(r)
    data = r.json()
    _noter_ollama(data, GPT_OSS_MODEL)
    msg = data.get("message") or {}
    return (msg.get("content") or "").strip() or (msg.get("thinking") or "").strip()


def _deepseek_a_echoue(texte: str) -> bool:
    if len((texte or "").strip()) < 200:
        return True
    verdicts = VERDICT_RE.findall(texte)
    return bool(verdicts) and verdicts[-1].upper().startswith("NON")


def _sans_verdict(texte: str) -> str:
    return VERDICT_RE.sub("", texte or "").strip()


def _chaine_reflexion(dossier: str, max_tokens: int, mode: str = "auto", origine: str = "chat", projet: str | None = None):
    """Générateur : produit ("statut", texte) pendant le travail, puis ("fin", analyse, source).
    mode "auto" = DeepSeek puis GPT-OSS en relais si besoin ; "gpt" = GPT-OSS directement.
    Halogen est TOUJOURS relancé à la fin, même en cas d'erreur."""
    with _BASCULE_LOCK:
        _REFLEXION_COURANTE["chat"] = (_chat_ctx.get() or {}).get("chat_id")
        _REFLEXION_ANNULEE.clear()
        ctx = _chat_ctx.get() or {}   # ⚡ Vitesse des IA : chrono de chaque étape de la bascule
        b = vitesse.nouvelle_bascule("gpt-oss" if mode == "gpt" else "deepseek", origine,
                                     None if projet else ctx.get("chat_id"), None if projet else ctx.get("uid"),
                                     f"pilote:{projet}" if projet else ctx.get("nom"))
        vitesse.bascule_courante = b
        with b.etape("arret_halogen"):
            _stop_halogen()
        try:
            echec_ds, analyse = "", ""
            if mode != "gpt":
                with b.etape("preparation_memoire"):
                    _preparer_memoire(DEEPSEEK_MODEL, DEEPSEEK_WEIGHTS_GIB)
                try:
                    with b.etape("generation"):
                        analyse = _call_deepseek([{"role": "user", "content": dossier}], max_tokens=max_tokens)
                except Exception as exc:  # noqa: BLE001
                    log.exception("DeepSeek-R1 en échec")
                    analyse, echec_ds = "", f"erreur : {exc}"
                finally:
                    with b.etape("dechargement"):
                        _unload_deepseek()
                if _REFLEXION_ANNULEE.is_set():   # Stop de l'utilisateur : ni relais GPT-OSS ni réponse, Qwen revient
                    raise RuntimeError("Réflexion profonde annulée par l'utilisateur (bouton Stop)")
                if not _deepseek_a_echoue(analyse):
                    yield ("fin", _sans_verdict(analyse), "deepseek")
                    return
                echec_ds = echec_ds or ("réponse vide" if len(analyse.strip()) < 200 else "verdict NON RÉSOLU")
                log.info("DeepSeek-R1 n'a pas trouvé (%s) : relais GPT-OSS 120b", echec_ds)
                yield ("statut", f"DeepSeek-R1 n'a pas trouvé ({echec_ds}) : relais GPT-OSS 120b…")
                b.relais_gpt_oss = True
            if _REFLEXION_ANNULEE.is_set():
                raise RuntimeError("Réflexion profonde annulée par l'utilisateur (bouton Stop)")
            with b.etape("preparation_memoire"):
                _preparer_memoire(GPT_OSS_MODEL, GPT_OSS_WEIGHTS_GIB)
            contenu = dossier
            if mode != "gpt" and analyse.strip():
                contenu += ("\n\n---\nTentative précédente de DeepSeek-R1 (jugée insuffisante, à ne pas recopier) :\n"
                            + _sans_verdict(analyse)[:30_000])
            try:
                with b.etape("generation"):
                    gpt = _call_gpt_oss([{"role": "user", "content": contenu}], max_tokens)
            except Exception as exc:  # noqa: BLE001
                log.exception("GPT-OSS 120b en échec")
                gpt = ""
                if mode == "gpt" or not analyse.strip():
                    raise RuntimeError(f"Réflexion profonde impossible ({exc})") from exc
            finally:
                with b.etape("dechargement"):
                    subprocess.run(["ollama", "stop", GPT_OSS_MODEL], timeout=30)
            if gpt.strip():
                yield ("fin", gpt, "gpt")
            else:  # GPT-OSS n'a rien donné : on rend quand même la tentative de DeepSeek
                yield ("fin", _sans_verdict(analyse), "deepseek")
        finally:
            _REFLEXION_COURANTE["chat"] = None
            try:
                with b.etape("dechargement"):
                    _vider_ollama()
                with b.etape("redemarrage_halogen"):
                    _start_halogen()
            finally:
                vitesse.bascule_courante = None
                b.fermer()


# 13/11 : arrêter un tour (bouton Stop) n'arrêtait PAS la réflexion DeepSeek lancée pour lui : elle gardait Qwen à
# l'arrêt de longues minutes, et couper Ollama à la main déclenchait le relais GPT-OSS. Le Stop l'annule maintenant.
_REFLEXION_COURANTE: dict = {"chat": None}
_REFLEXION_ANNULEE = threading.Event()


def annuler_reflexion(chat_id: str) -> bool:
    if not chat_id or _REFLEXION_COURANTE.get("chat") != chat_id:
        return False
    _REFLEXION_ANNULEE.set()
    log.info("Stop dans %s : réflexion profonde annulée (Ollama arrêté, Qwen relancé)", chat_id)
    threading.Thread(target=lambda: [subprocess.run(["ollama", "stop", m], timeout=30)
                                     for m in (DEEPSEEK_MODEL, GPT_OSS_MODEL)], daemon=True).start()
    return True


SOURCES_REFLEXION = {"deepseek": "DeepSeek-R1", "gpt": "GPT-OSS 120b (relais)"}


def _reflexion(dossier: str, max_tokens: int, mode: str = "auto", origine: str = "chat",
               projet: str | None = None) -> tuple[str, str]:
    """Version bloquante de _chaine_reflexion : (analyse, source)."""
    for evt in _chaine_reflexion(dossier, max_tokens, mode, origine, projet):
        if evt[0] == "fin":
            return evt[1], evt[2]
    raise RuntimeError("Réflexion profonde sans résultat")


def _consigne_analyse(reasoning: str, source: str) -> dict:
    nom = SOURCES_REFLEXION.get(source, source)
    return {"role": "system", "content": (
        f"Un modèle de raisonnement plus puissant ({nom}) a analysé ce "
        "problème pour toi. Utilise son analyse ci-dessous pour rédiger la "
        "réponse finale à l'utilisateur, dans ton propre style, sans "
        f"mentionner explicitement {nom} si ce n'est pas pertinent :\n\n"
        f"{reasoning}")}


def _handle_deep_think(
    messages: list[dict], max_tokens: int, tools: list[dict] | None = None, tool_choice=None, mode: str = "auto"
) -> dict:
    briefing = _compact_for_deepseek(messages)
    reasoning, source = _reflexion(briefing, max_tokens, mode)
    augmented = messages + [_consigne_analyse(reasoning, source)]
    result = _call_halogen(augmented, max_tokens=max_tokens, tools=tools, tool_choice=tool_choice)
    note = f"_(Analyse approfondie via {SOURCES_REFLEXION[source]} appliquée avant réponse)_\n\n"
    result["choices"][0]["message"]["content"] = note + result["choices"][0]["message"]["content"]
    return result



# ---- orchestrator.py lines 7085,7092 ----
def _run_deep_tool(dossier: str, max_tokens: int, origine: str = "outil", projet: str | None = None) -> str:
    if not _vigie_allows_deepseek():
        return "Analyse approfondie indisponible : la machine est trop chargée ou trop chaude (Vigie). Continue seul."
    log.info("Outil analyse_approfondie appelé (%d caractères de dossier)", len(dossier))
    analyse, source = _reflexion(dossier, max(max_tokens, 16384), "auto", origine, projet)
    if source == "gpt":
        return "[DeepSeek-R1 n'a pas trouvé : analyse fournie en relais par GPT-OSS 120b]\n\n" + analyse
    return analyse

