#!/usr/bin/env python3
"""Épreuves « Cache Hunter » sur l'orchestrateur (inspirées du protocole de la vidéo « 10 harnais IA
locale testés ») : la même conversation passe par l'orchestrateur comme un vrai chat Open WebUI, et on
lit pour chaque requête combien de jetons Halogen a repris du cache et combien il a dû recalculer.

  .venv/bin/python cache_hunter_test.py
"""
import json
import time
import uuid

import requests

URL = "http://127.0.0.1:9090/v1/chat/completions"
CHAT = "cachehunter-" + uuid.uuid4().hex[:8]
historique = []
for i in range(15):   # une vraie conversation déjà longue (~6-8k jetons)
    historique += [{"role": "user", "content": f"Étape {i} du projet : " + "décris précisément le module et ses contraintes " * 10},
                   {"role": "assistant", "content": f"Étape {i} : " + "voici l'analyse détaillée du module et de ses dépendances " * 10}]


def envoyer(messages, epreuve):
    t0 = time.time()
    r = requests.post(URL, json={"model": "local-auto", "messages": messages, "stream": False, "max_tokens": 64},
                      headers={"x-openwebui-chat-id": CHAT}, timeout=1200)
    r.raise_for_status()
    d = r.json()
    t = d.get("timings") or {}
    rep = ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    total = (t.get("prompt_n") or 0) + (t.get("cache_n") or 0)
    part = (t.get("cache_n") or 0) / total if total else 0
    verdict = "✅" if part >= 0.9 else "🟡" if part >= 0.5 else "❌"
    print(f"{verdict} {epreuve:46} repris du cache {t.get('cache_n')!s:>6} | recalculés {t.get('prompt_n')!s:>6} "
          f"| prefill {(t.get('prompt_ms') or 0) / 1000:5.1f} s | total {time.time() - t0:5.1f} s", flush=True)
    return rep, part


conv = list(historique)
conv.append({"role": "user", "content": "Planifie la prochaine étape (réponds en une phrase)."})
r, _ = envoyer(conv, "0. premier envoi (à froid, attendu ❌)")
conv += [{"role": "assistant", "content": r}, {"role": "user", "content": "Implémente-la maintenant (une phrase)."}]
r, _ = envoyer(conv, "1. plan → build (tour suivant)")
conv += [{"role": "assistant", "content": r}, {"role": "user", "content": "Avec ce skill, que changes-tu ? (une phrase) !!skills:code-dev"}]
r, _ = envoyer(conv, "2. skill ajouté pour ce tour")
conv[-1] = {"role": "user", "content": "Avec ce skill, que changes-tu ? (une phrase)"}   # Open WebUI garde le message nettoyé
conv += [{"role": "assistant", "content": r}, {"role": "user", "content": "Et sans le skill ? (une phrase)"}]
r, _ = envoyer(conv, "3. skill retiré au tour suivant")
conv += [{"role": "assistant", "content": r}, {"role": "user", "content": "Écris-le en Rust (une phrase). !!lang:impose:rust"}]
r, _ = envoyer(conv, "4. langage imposé (onglet </>)")
conv[-1] = {"role": "user", "content": "Écris-le en Rust (une phrase)."}
conv += [{"role": "assistant", "content": r}]
texte = "\n".join(f"{m['role'].upper()}: {m['content']}" for m in conv)
compact = [{"role": "user", "content": "### Task:\nSummarize the conversation history.\n\n### Messages Being Compacted:\n"
            + texte + "\n\n### Recent Messages Kept In Context:\n" + texte[-500:]}]
envoyer(compact, "5. compactage (en place)")
print("\nDétail : ~/scripts/ai_orchestrator/cache_hunter.jsonl ; synthèse admin : GET /cache_hunter")
