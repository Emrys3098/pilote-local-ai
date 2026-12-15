# French → English glossary (identifiers, files, log lines)

| French | English | Where |
|---|---|---|
| Pilote | autopilot (the long-project runner) | `src/pilote` |
| étape (`E001`) | step | PLAN.md |
| plan / partie | plan / part | PLAN.md |
| passation (`ETAT.md`) | handoff | read at the top of every step |
| PROCHAINE ÉTAPE — mode d'emploi | NEXT STEP — how-to | last section of the handoff |
| objectif (`OBJECTIF.md`) | objective | |
| journal (`JOURNAL.md`) | log | append-only |
| terminer_etape | finish_step | refused unless the tests were seen passing |
| signaler_blocage | report_blocker | |
| bloqué `[!]` | blocked | after 3 failures |
| découpe / sous-étapes | split / sub-steps | after 2 failed attempts |
| essai / tentative | attempt | saved as a .patch |
| tours | rounds (model turns) | |
| réflexion low/medium/xhigh | reasoning effort | |
| relève de niveau | reasoning level-up | |
| plancher de réflexion | reasoning floor (per project) | |
| analyse_approfondie | deep_analysis (DeepSeek → GPT-OSS) | |
| dossier (for DeepSeek) | brief | |
| chaîne de réflexion | reasoning chain / relay | orchestrator |
| VERDICT: RÉSOLU / NON RÉSOLU | SOLVED / NOT SOLVED | |
| bac à sable | sandbox (bubblewrap) | `bac_a_sable.py` |
| guide de décision | decision guide (reading guard, targeted failures) | `guide_decision.py` |
| ÉCHECS CIBLÉS | targeted failures | |
| répartition / délégation | split writing / read-only delegation | |
| profil (mini … gigantesque) | size profile | `common.PROFILES` |
| niveau de lecture (léger … maximal) | verification depth | `common.READING` |
| consigne | instruction (from the user) | |
| suivi | follow-up (chat / notifications) | `suivi_chat.py` |
| chien de garde | watchdog | |
| gardien | guardian (auto "Continue") | `gardien.py` |
| surveillant | monitor | `surveillant.py` |
| ordonnanceur | scheduler | training |
| banc / tâche / correcteur / noter | bench / task / grader / grade | training |
| brut / méthode / aidé | raw / method / aided | bench phases |
| recopie fidèle | faithful copy | |
| pipette | eyedropper | |
| obligations ✔/✘ | obligation register | |
| spécialiste / pack / cartes | specialist / pack / cards | LoRA-less specialisation |
| auto-entraînement | self-training | |
| reconnaissance / domaine / fiche / critère | recognition / domain / sheet / criterion | |
| CAO / pièce / découper | CAD / part / slice | |
| second regard / juge / jury | second opinion / judge / jury | |
| Création | Creation (image / video / music / 3D server) | |
| retoucher_zone / calque | edit_zone / layer | |
| Halogen | the author's inference engine (OpenAI-compatible) | |
