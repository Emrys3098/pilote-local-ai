#!/usr/bin/env python3
"""Auto-entraînement de nuit du spécialiste Garmin (02→03/12/2026) : Qwen invente un exercice, l'écrit avec le
spécialiste actuel (pack + exemples), le VRAI compilateur juge, Qwen corrige d'après les erreurs (3 reprises max).
Chaque réussite → cartes (code vérifié) + paires « erreur → correction » réellement rencontrées.

  python3 autoentrainement.py --jusqua 04:15
Fichiers : ~/data/specialistes/garmin/auto/ (journal.jsonl, projets/), cartes ajoutées à cartes-brutes.jsonl
(source auto-*, pack=false : elles enrichissent la BASE d'exemples ; le pack ne prend que la synthèse des erreurs)."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/home/user/scripts/atelier_code")
sys.path.insert(0, str(Path(__file__).parent))
import garmin as G  # noqa: E402
import specialistes as S  # noqa: E402
import fabriquer as F  # noqa: E402
import ab_test as AB  # noqa: E402

HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
D = S.RACINE / "garmin" / "auto"
PROJETS = Path.home() / "workspace/_ab_specialiste/auto"
APPAREIL = "fenix847mm"
INTERDITS = [t for _, t in AB.TACHES_CACHEES.values()]

DOMAINES = ["Position/GPS", "Sensor (FC, cadence, altitude, température)", "ActivityMonitor (pas, calories, étages)",
            "Attention (vibrations, tonalités, rétroéclairage)", "Application.Storage", "Application.Properties et réglages",
            "Menu2 et sous-menus", "Picker / TextPicker", "ConfirmationDialog", "ProgressBar", "Timer",
            "Graphics : arcs, polygones, cercles", "BufferedBitmap", "polices et alignement du texte", "cadrans (WatchFace, onPartialUpdate)",
            "DataField complet (onLayout/compute/onUpdate)", "SimpleDataField", "ActivityRecording et FitContributor",
            "Communications.makeWebRequest (JSON)", "Background (ServiceDelegate, temporal events)", "Gregorian / Time / Duration",
            "Math (trigonométrie, arrondis)", "Lang : tableaux, dictionnaires, chaînes, format()", "exceptions et null-safety",
            "BehaviorDelegate et InputDelegate (boutons, appuis longs)", "toucher, balayage (onTap, onSwipe)", "ViewLoop / pages",
            "WatchUi.showToast et notifications", "SensorHistory", "UserProfile", "Weather", "Complications",
            "animations (WatchUi.animate)", "Layouts XML et Drawables", "strings et ressources localisées"]

SCHEMA_TACHE = {"type": "object", "properties": {"titre": {"type": "string"},
                "type_app": {"type": "string", "enum": ["watch-app", "watchface", "datafield"]},
                "consigne": {"type": "string"}}, "required": ["titre", "type_app", "consigne"]}
SCHEMA_ERREURS = {"type": "object", "properties": {"corrections": {"type": "array", "items": {"type": "object",
                  "properties": {"erreur": {"type": "string"}, "mauvais": {"type": "string"}, "correct": {"type": "string"}},
                  "required": ["erreur", "mauvais", "correct"]}}}, "required": ["corrections"]}


def _appel(messages, max_tokens=16000, schema=None, effort="medium"):
    p = {"model": "halogen-qwen3.8-flash-next", "messages": messages, "max_tokens": max_tokens, "reasoning_effort": effort}
    if schema:
        p["response_format"] = {"type": "json_schema", "json_schema": {"name": "r", "schema": schema}}
    for essai in range(4):
        try:
            req = urllib.request.Request(HALOGEN, data=json.dumps(p).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=1800) as r:
                c = json.loads(r.read())["choices"][0]["message"]["content"] or ""
            return json.loads(c) if schema else c
        except Exception as e:  # noqa: BLE001
            print("  ⚠️", e, flush=True)
            time.sleep(60)
    return None


def _code(rep: str) -> str:
    blocs = re.findall(r"```(?:monkeyc|mc)?\s*\n(.*?)```", rep or "", re.S)
    return max(blocs, key=len) if blocs else ""


def _perms(rep: str) -> list[str]:
    m = re.search(r"PERMISSIONS:\s*(.*)", rep or "")
    return [re.sub(r"[^A-Za-z]", "", p) for p in (m[1] if m else "").split(",") if p.strip() and p.strip().lower() != "aucune"]


def _ecrire(d: Path, rep: str, man0: str) -> None:
    for f in (d / "source").glob("*.mc"):
        f.unlink()
    (d / "source/App.mc").write_text(_code(rep) or "// pas de code")
    perm = "<iq:permissions>" + "".join(f'<iq:uses-permission id="{p}"/>' for p in _perms(rep)) + "</iq:permissions>"
    (d / "manifest.xml").write_text(man0.replace("<iq:permissions/>", perm))


_NOMS: dict | None = None


def _noms() -> dict:
    """Tous les noms qui existent dans la doc officielle hors ligne : nom → titres de pages où il est défini."""
    global _NOMS
    if _NOMS is None:
        idx = json.loads(G.DOC_INDEX.read_text())
        _NOMS = {}
        for m in idx:
            if not str(m.get("page", "")).startswith("Toybox/"):
                continue
            titre = m.get("titre") or m.get("title") or ""
            for nom in re.findall(r"\b[A-Za-z_]\w{2,}\b", (m.get("texte") or m.get("text") or "") + " " + titre):
                _NOMS.setdefault(nom, set()).add(titre[:120])
    return _NOMS


def _doc_pour(erreurs: list[dict]) -> str:
    """Pour chaque nom inventé : les noms EXISTANTS les plus proches (doc officielle) + la fiche du meilleur
    (03/12 : sans ça, Qwen devinait un autre nom à chaque reprise et échouait 4 fois sur 7)."""
    import difflib
    vus, parts = set(), []
    for e in erreurs:
        m = re.search(r"Undefined symbol ':(\w+)'|Cannot override '[^']*?\.(\w+)'|Cannot resolve type '(\w+)'", e["message"])
        if not m:
            continue
        sym = next(g for g in m.groups() if g)
        if sym in vus or len(parts) >= 5:
            continue
        vus.add(sym)
        try:
            noms = _noms()
            proches = [x for x in difflib.get_close_matches(sym, list(noms), n=8, cutoff=0.55) if x != sym]
            if sym.isupper():   # constante : celles qui partagent le plus de mots, puis les plus ressemblantes
                cles = set(sym.split("_"))
                cands = [x for x in noms if x.isupper() and "_" in x and cles & set(x.split("_"))]
                cands.sort(key=lambda x: (-len(cles & set(x.split("_"))), -difflib.SequenceMatcher(None, sym, x).ratio()))
                proches = cands[:12] + proches
            proches = list(dict.fromkeys(proches))[:12]
            bloc = f"--- « {sym} » n'existe pas. Noms qui existent dans le SDK : {', '.join(proches) or '(aucun proche)'}"
            if sym in noms:
                bloc += f"\n(« {sym} » existe, mais ailleurs : {'; '.join(sorted(noms[sym])[:3])})"
            elif proches:
                bloc += "\n" + G.doc(proches[0], n=1)[:900]
            parts.append(bloc)
        except Exception as ex:  # noqa: BLE001
            print("  doc :", ex, flush=True)
    return ("\n\nDOC OFFICIELLE CONNECT IQ :\n" + "\n".join(parts)) if parts else ""


def un_exercice(n: int, deja: list[str]) -> dict:
    dom = DOMAINES[n % len(DOMAINES)]
    t = _appel([{"role": "user", "content": (
        f"Invente UN exercice d'appli Connect IQ (montre Garmin fenix 8) qui fait pratiquer surtout : {dom}. "
        f"Petite appli réaliste (1 fichier, 80 à 250 lignes), utile à un sportif, vérifiable en compilant. "
        f"Pas d'exercice déjà fait : {'; '.join(deja[-25:]) or 'aucun'}. "
        f"N'utilise AUCUN de ces sujets (réservés) : {' | '.join(INTERDITS)}. "
        "Donne un titre court, le type d'appli et une consigne précise de 2 à 4 phrases.")}],
        max_tokens=3000, schema=SCHEMA_TACHE, effort="low")
    if not t:
        return {}
    d = PROJETS / f"{n:03d}"
    if d.exists():
        shutil.rmtree(d)
    nom_id = "Auto" + str(n)
    G.nouveau_projet(str(d), nom_id, t["type_app"], APPAREIL)
    man0 = (d / "manifest.xml").read_text()
    entree = re.search(r'entry="(\w+)"', man0)[1]
    r = S.registre()["garmin"]
    msgs = [{"role": "system", "content": AB.SYSTEME + "\n\n" + (S.pack("garmin", r["pack"]) or "")}]
    if (be := S.bloc_exemples("garmin", t["consigne"])):
        msgs.append({"role": "user", "content": be})
    msgs.append({"role": "user", "content": AB.FORMAT.format(entree=entree, tache=t["consigne"])})
    t0 = time.time()
    rep = _appel(msgs)
    historique, premiere = [], None
    for reprise in range(4):
        if rep is None:
            break
        _ecrire(d, rep, man0)
        c = G.compiler(d, APPAREIL)
        errs = [f"{e['message']} (ligne {e['ligne']} : {e['code']})" for e in c["erreurs"][:12]]
        if premiere is None:
            premiere = {"ok": c["ok"], "erreurs": errs}
        if c["ok"]:
            break
        historique.append({"code": _code(rep), "erreurs": errs or [c.get("brut", "")[-800:]]})
        if reprise == 3:
            break
        msgs += [{"role": "assistant", "content": rep}, {"role": "user", "content": (
            "Le compilateur Connect IQ refuse ton code :\n" + "\n".join(errs or [c.get("brut", "")[-1500:]]) +
            _doc_pour(c["erreurs"]) +
            "\nCorrige TOUTES ces erreurs EN T'APPUYANT SUR LA DOC CI-DESSUS (n'invente pas un autre nom : si un "
            "symbole n'existe pas, utilise celui que donne la doc). Même format de réponse (PERMISSIONS puis le fichier complet).")}]
        rep = _appel(msgs)
    ok = bool(rep) and c["ok"]
    res = {"n": n, "t": datetime.now().strftime("%H:%M"), "domaine": dom, "titre": t["titre"], "type": t["type_app"],
           "premier_jet_ok": premiere and premiere["ok"], "erreurs_premier_jet": premiere and premiere["erreurs"],
           "reprises": len(historique), "ok": ok, "duree_s": round(time.time() - t0)}
    if ok:
        # Cartes depuis le code vérifié + corrections réellement faites
        src = f"===== source/App.mc =====\n{_code(rep)}"
        cartes = F._qwen(F.CONSIGNE.format(domaine="garmin", origine="appli écrite par toi puis vérifiée par le compilateur",
                                           enonce="\n\nÉnoncé : " + t["consigne"], source=src))
        corr = []
        if historique:
            k = _appel([{"role": "user", "content": (
                "Voici des erreurs de compilation Connect IQ que tu as faites, puis ton code final qui compile. Pour "
                "chaque erreur, donne : le message d'erreur (court), le code fautif exact, et la forme correcte exacte "
                "tirée du code final. Seulement ce que le code final prouve.\n\nERREURS ET CODE FAUTIF :\n" +
                "\n\n".join("\n".join(h["erreurs"]) for h in historique) + "\n\nCODE FINAL :\n" + _code(rep))}],
                max_tokens=6000, schema=SCHEMA_ERREURS, effort="low")
            corr = (k or {}).get("corrections", [])
        with (S.RACINE / "garmin" / "cartes-brutes.jsonl").open("a") as f:
            f.write(json.dumps({"morceau": f"auto-{n:03d}#0", "source": f"auto-{n:03d}", "priorite": 6, "pack": False,
                                "cartes": cartes, "duree_s": res["duree_s"]}, ensure_ascii=False) + "\n")
        res["cartes"], res["corrections"] = len(cartes), corr
    with (D / "journal.jsonl").open("a") as f:
        f.write(json.dumps(res, ensure_ascii=False) + "\n")
    print(f"{n:03d} {res['t']} {'✅' if ok else '❌'} 1er jet {'OK' if res['premier_jet_ok'] else 'KO'} "
          f"reprises {len(historique)} {res['duree_s']} s — {t['titre']}", flush=True)
    return res


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--jusqua", default="04:15")
    args = a.parse_args()
    D.mkdir(parents=True, exist_ok=True)
    PROJETS.mkdir(parents=True, exist_ok=True)
    journal = [json.loads(l) for l in (D / "journal.jsonl").read_text().splitlines()] if (D / "journal.jsonl").exists() else []
    deja = [j["titre"] for j in journal]
    n = max([j["n"] for j in journal], default=-1) + 1
    h, m = map(int, args.jusqua.split(":"))
    fin = datetime.now().replace(hour=h, minute=m, second=0)
    if fin < datetime.now():
        fin = fin.replace(day=fin.day + 1)
    while datetime.now() < fin:
        try:
            r = un_exercice(n, deja)
            if r.get("titre"):
                deja.append(r["titre"])
        except Exception as e:  # noqa: BLE001
            print(f"{n:03d} erreur : {e}", flush=True)
            time.sleep(30)
        n += 1
    print("Fin de l'auto-entraînement", flush=True)


if __name__ == "__main__":
    main()
