#!/usr/bin/env python3
"""Test A/B rapide du spécialiste Garmin : Qwen écrit 12 petites applis EN UN SEUL JET (sans outils), le vrai
compilateur Connect IQ juge. Conditions : brut | pack | pack+exemples.
  python3 ab_test.py <condition> [--taches t1,t2] [--essai N]
Résultats : ~/workspace/_ab_specialiste/resultats-<condition>-<essai>.json"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, "/home/user/scripts/atelier_code")
sys.path.insert(0, str(Path(__file__).parent))
import garmin as G  # noqa: E402
import specialistes as S  # noqa: E402

HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
BASE = Path.home() / "workspace/_ab_specialiste"
APPAREIL = "fenix847mm"

TACHES = {
    "gps_vitesse": ("watch-app", "Affiche en continu la vitesse GPS en km/h (1 décimale) et la distance parcourue depuis le lancement en km, calculée à partir des positions successives."),
    "menu2": ("watch-app", "Au lancement, un menu Menu2 avec 3 choix (Course, Vélo, Natation). Choisir un élément ouvre une vue qui affiche le sport choisi en gros ; BACK revient au menu."),
    "chrono": ("watch-app", "Un chronomètre : START lance/arrête, l'écran affiche mm:ss.d et se met à jour 10 fois par seconde pendant qu'il tourne ; BACK (maintenu non requis) quitte."),
    "frequence_cardiaque": ("watch-app", "Affiche la fréquence cardiaque en direct depuis le capteur (Sensor), « -- » tant qu'il n'y a pas de valeur, et le maximum vu depuis le lancement."),
    "compteur_persistant": ("watch-app", "Un compteur affiché au centre : SELECT/START l'incrémente, et sa valeur est conservée d'un lancement de l'appli à l'autre (Application.Storage)."),
    "alerte_vibration": ("watch-app", "Un écran « Appuie sur START » : à chaque appui, la montre vibre deux fois (motifs différents) et joue une tonalité si l'appareil le permet."),
    "enregistrement": ("watch-app", "Enregistre une séance de course (ActivityRecording, sport course) : START démarre puis arrête l'enregistrement et le SAUVEGARDE ; l'écran affiche l'état (prêt / en cours / sauvegardé)."),
    "cadran": ("watchface", "Un cadran de montre : heure HH:MM en très gros au centre, la date (jour et mois) au-dessus, le pourcentage de batterie en dessous."),
    "champ_cadence": ("datafield", "Un champ de données d'activité (DataField simple) qui affiche la cadence actuelle (pas/min), ou 0 si inconnue."),
    "arc_pas": ("watch-app", "Dessine un arc de cercle de progression le long du bord de l'écran rond : pas du jour (ActivityMonitor) / objectif de pas, avec le nombre de pas au centre."),
    "tactile_moitie": ("watch-app", "Deux compteurs : toucher la moitié gauche de l'écran incrémente celui de gauche, la moitié droite celui de droite (gestion du toucher avec les coordonnées)."),
    "boussole": ("watch-app", "Une boussole : lit le cap (heading) du capteur et dessine une flèche (polygone) qui pointe toujours vers le nord, mise à jour en continu."),
}

# Jeu CACHÉ (02/12 nuit) : jamais montré à l'auto-entraînement → mesure honnête de la généralisation.
TACHES_CACHEES = {
    "altimetre": ("watch-app", "Affiche l'altitude actuelle en mètres (capteur ou position) et le dénivelé positif cumulé depuis le lancement."),
    "minuteur_rebours": ("watch-app", "Un compte à rebours de 1 minute : START le lance, l'écran affiche les secondes restantes, à zéro la montre vibre et affiche « Terminé »."),
    "liste_defilante": ("watch-app", "Affiche une liste de 10 villes ; les boutons UP/DOWN déplacent la sélection (surbrillance) et l'écran défile pour garder la ligne choisie visible."),
    "reglage_objectif": ("watch-app", "Un sélecteur numérique (Picker) pour choisir un objectif de 1 à 20 km ; la valeur choisie est enregistrée et affichée sur l'écran principal."),
    "graphique_fc": ("watch-app", "Trace une courbe des 60 dernières valeurs de fréquence cardiaque (relevées chaque seconde) avec le minimum et le maximum."),
    "cadran_analogique": ("watchface", "Un cadran analogique : aiguilles des heures et des minutes dessinées (polygones) et 12 graduations autour du cadran."),
    "champ_allure": ("datafield", "Un champ de données qui affiche l'allure moyenne de l'activité en min/km au format m:ss, ou « --:-- » si la vitesse est nulle."),
    "confirmation": ("watch-app", "Un écran avec un compteur ; maintenir MENU ou appuyer sur BACK demande « Remettre à zéro ? » (dialogue de confirmation) avant de le remettre à 0."),
    "pages_balayage": ("watch-app", "Trois pages (Heure, Pas, Batterie) : balayer l'écran ou appuyer sur UP/DOWN passe à la page suivante/précédente."),
    "lever_soleil": ("watch-app", "Calcule et affiche approximativement l'heure du lever et du coucher du soleil pour la position GPS actuelle (formule astronomique simple)."),
    "bitmap_tampon": ("watch-app", "Dessine un fond étoilé complexe UNE seule fois dans un BufferedBitmap, puis l'affiche à chaque rafraîchissement avec l'heure par-dessus."),
    "parametres_couleur": ("watch-app", "Lit un réglage utilisateur « couleur » (Properties, défini dans les ressources de réglages) et dessine un disque de cette couleur ; valeur par défaut rouge."),
}

SYSTEME = ("Tu es un développeur expert d'applications pour montres Garmin (Connect IQ, Monkey C, SDK 9). Tu écris du "
           "code qui COMPILE du premier coup avec le compilateur strict (typage activé) et fonctionne sur la montre.")

FORMAT = """Écris l'appli complète pour une fenix 8 47 mm (écran rond tactile, boutons). Ta réponse contient EXACTEMENT :
1. une ligne « PERMISSIONS: » suivie des permissions du manifeste nécessaires, séparées par des virgules (ex. Positioning, Sensor, FitContributor, SensorHistory…) ou « aucune » ;
2. UN SEUL bloc ```monkeyc contenant TOUT le code source (toutes les classes dans ce fichier), dont la classe d'entrée nommée exactement `{entree}` qui étend Application.AppBase.
Les ressources existantes : Rez.Strings.AppName et Rez.Drawables.LauncherIcon. N'en utilise pas d'autres.

Appli demandée : {tache}"""


AMORCE = None   # 05/12/2026 : --amorce fr|en → réflexion amorcée dans cette langue (comme le chat et Pilote)
AMORCES = {"fr": "Réflexion (en français) :\n", "en": "Reasoning (in English):\n"}


def _qwen(messages: list[dict]) -> tuple[str, float, dict]:
    payload = {"model": "halogen-qwen3.8-flash-next", "messages": messages, "max_tokens": 16000,
               "reasoning_effort": "medium"}
    if AMORCE:
        payload.update(messages=[*messages, {"role": "assistant", "content": "<think>\n" + AMORCES[AMORCE]}],
                       continue_final_message=True, add_generation_prompt=False)
    t = time.time()
    req = urllib.request.Request(HALOGEN, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        x = json.loads(r.read())
    return x["choices"][0]["message"]["content"] or "", time.time() - t, x.get("timings") or {}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("condition", choices=["brut", "pack", "pack_exemples"])
    a.add_argument("--taches", default=",".join(TACHES))
    a.add_argument("--essai", type=int, default=1)
    a.add_argument("--pack", default="")
    a.add_argument("--jeu", choices=["public", "cache"], default="public")
    a.add_argument("--amorce", choices=["fr", "en"], default=None)
    args = a.parse_args()
    global AMORCE
    AMORCE = args.amorce
    systeme = SYSTEME
    if args.condition != "brut":
        r = S.registre().get("garmin") or {}
        f = args.pack or r.get("pack_candidat") or r.get("pack")
        texte = S.pack("garmin", f) if f else None
        if not texte:
            sys.exit("Pas de pack Garmin.")
        systeme += "\n\n" + texte
        print(f"pack {f} : {len(texte)} car.", flush=True)
    jeu = TACHES if args.jeu == "public" else TACHES_CACHEES
    if args.taches == ",".join(TACHES) and args.jeu == "cache":
        args.taches = ",".join(TACHES_CACHEES)
    suffixe = ("" if args.jeu == "public" else "-cache") + (f"-amorce{args.amorce}" if args.amorce else "")
    res_f = BASE / f"resultats-{args.condition}-{args.essai}{suffixe}.json"
    res = json.loads(res_f.read_text()) if res_f.exists() else {}
    for nom in args.taches.split(","):
        if nom in res:
            continue
        type_app, tache = jeu[nom]
        d = BASE / f"{args.condition}-{args.essai}{suffixe}" / nom
        if d.exists():
            shutil.rmtree(d)
        nom_id = "Ab" + "".join(w.title() for w in nom.split("_"))
        G.nouveau_projet(str(d), nom_id, type_app, APPAREIL)
        entree = re.search(r'entry="(\w+)"', (d / "manifest.xml").read_text())[1]
        msgs = [{"role": "system", "content": systeme}]
        if args.condition == "pack_exemples" and (be := S.bloc_exemples("garmin", tache)):
            msgs.append({"role": "user", "content": be})
        msgs.append({"role": "user", "content": FORMAT.format(entree=entree, tache=tache)})
        try:
            rep, duree, tim = _qwen(msgs)
        except Exception as e:  # noqa: BLE001
            print(nom, "échec appel", e, flush=True)
            continue
        (d / "reponse.md").write_text(rep)
        blocs = re.findall(r"```(?:monkeyc|mc)?\s*\n(.*?)```", rep, re.S)
        perms = re.search(r"PERMISSIONS:\s*(.*)", rep)
        perms = [p.strip() for p in (perms[1] if perms else "").split(",") if p.strip() and p.strip().lower() != "aucune"]
        for f in (d / "source").glob("*.mc"):
            f.unlink()
        (d / "source/App.mc").write_text(max(blocs, key=len) if blocs else "// pas de code")
        man = (d / "manifest.xml").read_text()
        perm_xml = "<iq:permissions>" + "".join(f'<iq:uses-permission id="{re.sub(r"[^A-Za-z]", "", p)}"/>' for p in perms) + "</iq:permissions>"
        (d / "manifest.xml").write_text(man.replace("<iq:permissions/>", perm_xml))
        c = G.compiler(d, APPAREIL)
        res[nom] = {"ok": c["ok"], "erreurs": len(c["erreurs"]), "detail": [e["message"][:160] for e in c["erreurs"][:6]],
                    "permissions": perms, "duree_s": round(duree), "jetons_sortie": tim.get("predicted_n"),
                    "repris_cache": tim.get("cache_n"), "recalcules": tim.get("prompt_n")}
        res_f.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"{nom:22s} {'✅' if c['ok'] else '❌'} {len(c['erreurs'])} err  {duree:.0f} s", flush=True)
    ok = sum(1 for v in res.values() if v["ok"])
    print(f"== {args.condition} essai {args.essai} : {ok}/{len(res)} compilent du premier coup, "
          f"{sum(v['erreurs'] for v in res.values())} erreurs au total", flush=True)


if __name__ == "__main__":
    main()
