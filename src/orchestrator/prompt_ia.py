"""Générateur de prompt par IA : l'utilisateur décrit ce qu'il veut, choisit une catégorie et des réglages,
Qwen rédige le meilleur prompt possible pour lancer le projet (au lieu d'aller le demander à un autre service).

- categories() : la liste affichée dans la fenêtre ✨
- messages(body) : la demande envoyée à Qwen (consigne de rédaction + ce que veut l'utilisateur)
- extraire(texte) : le prompt seul, sans les commentaires éventuels de Qwen
"""
import re

# Chaque catégorie oriente la rédaction : ce qu'un bon prompt de ce domaine doit absolument préciser.
CATEGORIES = {
    "dev": ("💻 Développement logiciel",
            "langage et versions, architecture et découpage en modules, entrées/sorties exactes, cas limites et gestion d'erreurs, "
            "tests à écrire et à faire passer, critères de « terminé », contraintes de performance ou de sécurité"),
    "web": ("🌐 Application / site web",
            "pages et parcours utilisateur, fonctionnalités une par une, données et leur stockage, style visuel (couleurs, polices, ambiance), "
            "adaptation mobile, accessibilité, technologies imposées ou libres, comment vérifier que tout fonctionne"),
    "jeu": ("🎮 Jeu vidéo",
            "genre et boucle de jeu, contrôles, règles et conditions de victoire/défaite, progression et difficulté, direction artistique, "
            "sons, plateforme et moteur, ce qui doit être jouable dans une première version"),
    "recopie": ("🪞 Recopie d'une application",
                "l'application source (adresse ou captures), exigence de clone à l'identique (interface ET fonctions), états à reproduire, "
                "ce qui est exclu, méthode de vérification par comparaison avec l'original"),
    "image": ("🖼️ Image",
              "sujet précis, composition et cadrage, style artistique, éclairage, palette, ambiance, format/proportions, "
              "éléments à éviter (prompt négatif) ; rédige le prompt de génération en ANGLAIS"),
    "video": ("🎬 Vidéo",
              "scène et action seconde par seconde, mouvements de caméra, style, éclairage, durée, format, ce qui doit rester stable ; "
              "rédige le prompt de génération en ANGLAIS"),
    "musique": ("🎵 Musique",
                "genre et sous-genre, tempo, instruments, voix (type, langue), structure (couplets, refrain), ambiance, durée, paroles éventuelles"),
    "3d": ("🧊 Modélisation 3D",
           "objet ou personnage, style (réaliste/stylisé), dimensions réelles, usage final (rendu, jeu, impression 3D), image de référence à "
           "fournir ou générer, niveau de détail, matériaux, éclairage et rendu attendus"),
    "redaction": ("📝 Rédaction",
                  "type de document, public visé, ton, longueur, plan attendu, sources ou faits à utiliser, ce qu'il faut éviter, format de sortie"),
    "recherche": ("🔎 Recherche / analyse",
                  "question précise, périmètre, sources acceptables, niveau de preuve exigé, format du rendu (synthèse, tableau, comparatif), "
                  "comment signaler les incertitudes"),
    "donnees": ("📊 Données / tableur",
                "données d'entrée (format, colonnes), traitements et calculs, graphiques, format du résultat, vérifications de cohérence"),
    "automatisation": ("⚙️ Script / automatisation",
                       "tâche à automatiser, déclencheur, environnement (système, droits), étapes, journal et gestion d'erreurs, "
                       "comment l'arrêter ou annuler, test sans risque avant usage réel"),
    "projet_long": ("🧭 Gros projet en plusieurs étapes",
                    "objectif final, découpage en étapes vérifiables, livrable de chaque étape, critères de validation, ordre et dépendances, "
                    "ce qu'il faut demander à l'utilisateur avant de continuer"),
    "autre": ("✨ Autre", "objectif, contexte, contraintes, format attendu, critères de réussite"),
}

DETAILS = {"concis": "court et dense (5 à 10 lignes)", "detaille": "complet et structuré (sections claires)",
           "tres_detaille": "très complet : chaque exigence explicitée, avec exemples et critères de vérification"}

CONSIGNE = """Tu es un expert en rédaction de prompts. L'utilisateur va lancer un projet avec une IA (ici Qwen, une IA locale
qui dispose d'outils : fichiers, terminal, ateliers de code, navigateur, génération d'images/vidéos/musique, Blender, IA image→3D…).
Il te décrit ce qu'il veut, souvent en quelques mots. Ton travail : écrire LE prompt qu'il enverra, le meilleur possible.

Règles :
- Garde fidèlement son intention ; n'invente pas de fonctionnalités ou de contraintes qu'il n'a pas suggérées. Quand un choix
  important n'est pas précisé, fais un choix raisonnable et marque-le « (à ajuster) », ou demande à l'IA de poser la question.
- Rends le prompt actionnable : rôle et objectif, contexte, exigences numérotées, contraintes, format du livrable,
  critères de réussite vérifiables, étapes de vérification avant de dire « terminé ».
- Domaine « {cat} » : un bon prompt de ce domaine précise {quoi}.
- Longueur : {detail}.
- Langue du prompt : {langue}.
{questions}- Écris le prompt à la 2e personne, adressé à l'IA qui va le recevoir.
- Réponds UNIQUEMENT avec le prompt, entre les balises <prompt> et </prompt>, sans commentaire avant ni après."""


def categories() -> dict:
    return {"categories": [{"id": k, "nom": v[0]} for k, v in CATEGORIES.items()],
            "details": [{"id": k, "nom": n} for k, n in (("concis", "Concis"), ("detaille", "Détaillé"), ("tres_detaille", "Très détaillé"))],
            "langues": [{"id": "fr", "nom": "Français"}, {"id": "en", "nom": "Anglais"}]}


def messages(body: dict) -> list[dict]:
    demande = str(body.get("demande", "")).strip()
    if not demande:
        raise ValueError("Décris d'abord ce que tu veux faire.")
    cat = CATEGORIES.get(str(body.get("categorie", "autre")), CATEGORIES["autre"])
    detail = DETAILS.get(str(body.get("detail", "detaille")), DETAILS["detaille"])
    langue = "anglais" if body.get("langue") == "en" else "français"
    if body.get("categorie") in ("image", "video") and body.get("langue") != "fr":
        langue = "anglais (prompt de génération), avec en tête une ligne en français résumant l'intention"
    questions = ("- Termine le prompt en demandant à l'IA de poser d'abord ses questions de clarification si un point essentiel manque.\n"
                 if body.get("questions", True) else "")
    systeme = CONSIGNE.format(cat=cat[0], quoi=cat[1], detail=detail, langue=langue, questions=questions)
    ask = f"Ce que l'utilisateur veut faire :\n{demande}"
    precedent = str(body.get("precedent", "")).strip()
    retouche = str(body.get("retouche", "")).strip()
    if precedent:
        ask += f"\n\nPrompt proposé précédemment :\n{precedent}"
        ask += f"\n\nCe qu'il faut changer : {retouche}" if retouche else "\n\nPropose une version différente et meilleure."
    return [{"role": "system", "content": systeme}, {"role": "user", "content": ask}]


def extraire(texte: str) -> str:
    texte = re.sub(r"<think>.*?</think>", "", texte or "", flags=re.S).strip()
    m = re.search(r"<prompt>\s*(.*?)\s*(?:</prompt>|$)", texte, flags=re.S)
    return (m.group(1) if m else texte).strip()
