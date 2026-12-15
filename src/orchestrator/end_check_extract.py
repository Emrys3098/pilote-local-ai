# ===== VERBATIM EXTRACT of orchestrator.py lines 7178-7221: the chat "🔎 Contrôle de fin" (end-of-turn check, like a Claude Code Stop hook). =====
# Qwen announces success without proof → its final message is held back, Qwen is relaunched with the reason (once per user request).
# The decision itself is boucle_qwen.raison_de_continuer() in boucle_qwen.py. See docs/ANALYST.md.

def _stream_avec_controle_fin(messages: list[dict], max_tokens: int, tools: list[dict] | None, tool_choice,
                              relances: int = 0):
    """Étape 05 de la boucle (« Stop hook » de Claude Code) : la fin du tour (finish_reason=stop, sans appel
    d'outil) est retenue le temps de demander à boucle_qwen si Qwen peut livrer. Sinon, une note visible est
    affichée et Qwen continue DANS le même message avec la raison (une seule relance par demande)."""
    texte, appel_outil, retenu = [], False, []
    for line in _stream_with_deep_tool(messages, max_tokens, tools, tool_choice):
        if retenu:
            retenu.append(line)
            continue
        raw = line.strip()
        if raw == "data: [DONE]":
            retenu.append(line)
            continue
        if not raw.startswith("data:"):
            yield line
            continue
        try:
            chunk = json.loads(raw[5:])
        except ValueError:
            yield line
            continue
        choice = (chunk.get("choices") or [{}])[0]
        delta = choice.get("delta") or {}
        if delta.get("content"):
            texte.append(delta["content"])
        if delta.get("tool_calls"):
            appel_outil = True
        if choice.get("finish_reason") == "stop" and not appel_outil and not relances:
            if delta.get("content"):
                yield _sse_chunk(delta["content"])
            retenu.append(line)
            continue
        yield line
    final = "".join(texte)
    raison = None if (appel_outil or relances or not retenu) else boucle_qwen.raison_de_continuer(messages, final)
    if not raison:
        yield from retenu
        return
    log.info("Contrôle de fin : Qwen relancé (%s)", raison[:160])
    yield _sse_chunk(f"\n\n_({boucle_qwen.MARQUE_CONTROLE} : réussite annoncée sans preuve, Qwen vérifie avant de livrer…)_\n\n")
    suite = messages + [{"role": "assistant", "content": final}, {"role": "user", "content": raison}]
    yield from _stream_avec_controle_fin(suite, max_tokens, tools, tool_choice, relances + 1)

