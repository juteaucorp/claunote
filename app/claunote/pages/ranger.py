"""Ajouter et ranger : dépôt, import de dossiers, À vérifier, Tous les documents (Organiser).

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlencode
from fastapi import File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from claunote import comptes, db, decoupage, depots, formations, importation, local, matieres, pronote, sensible
from claunote.agent import ClaudeIndisponible, ErreurAgent, LimiteAtteinte, NIVEAUX, TYPES
from claunote.jsonrapide import ReponseJSON as JSONResponse
from claunote.kdrive import KDrive, ou_disparu

from claunote.main import (AUTRE, EXTENSIONS, GARDER, _claude_en_pause, _envoyer_inbox, _propositions_matieres, _servir, _supprimer, app, moi, templates)


@app.get("/deposer", response_class=HTMLResponse)
def page_deposer(request: Request, depots_: str = Query("", alias="depots")):
    return templates.TemplateResponse(request, "deposer.html", {"niveaux": NIVEAUX, **_filtres_depot(depots_ == "tous")})


@app.post("/deposer", response_class=HTMLResponse)
def deposer(request: Request, fichiers: list[UploadFile] = File(...), niveau: str = Form(""), matiere: str = Form(""),
            paquet: int = 0):
    """Envoie les fichiers dans l'inbox kDrive, en gardant les dossiers d'un dossier déposé.

    Un niveau choisi devient un sous-dossier de l'inbox : le worker s'en sert comme année d'étude.
    Un gros dossier arrive par paquets (`paquet=1`, réponse JSON) ; le worker attend la fin
    de l'envoi avant de trier le lot.
    """
    if niveau and niveau not in NIVEAUX:
        raise HTTPException(400, "niveau inconnu")
    # Matière choisie : un sous-dossier de l'année, que le worker reconnaît (formations.matiere_depuis_dossier)
    matiere = " ".join(matiere.replace("/", " ").replace("\\", " ").split())[:80] if niveau else ""
    envoyes, ignores = _envoyer_inbox(fichiers, niveau, matiere, moi()["id"])
    if paquet:
        return JSONResponse({"envoyes": envoyes, "ignores": ignores})
    return templates.TemplateResponse(request, "deposer.html", {
        "niveaux": NIVEAUX, "envoyes": envoyes, "ignores": ignores, **_filtres_depot()})


def _filtres_depot(tous: bool = False) -> dict:
    """Listes partagées avec la page Déposer, qui écarte le code et les fichiers système avant l'envoi,
    et les matières proposées pour chaque année (celles du référentiel, puis celles déjà rangées) ; et ses derniers dépôts."""
    suivis, autres = depots.recents(tous)
    return {"extensions": sorted(EXTENSIONS), "dossiers_inutiles": sorted(importation.DOSSIERS_INUTILES),
            "matieres_depot": _matieres_depot(), "depots": suivis, "depots_autres": autres}


def _matieres_depot() -> dict[str, list[str]]:
    par_niveau: dict[str, list[str]] = defaultdict(list)
    try:
        for f in db.formations():
            if f["statut"] == "pret":
                par_niveau[f["niveau"]] += formations.noms_officiels(f["referentiel"])
        for r in db.matieres_par_annee():
            par_niveau[r["niveau"]].append(r["matiere"])
    except Exception:
        return {}
    return {n: list(dict.fromkeys(noms)) for n, noms in par_niveau.items()}


@app.get("/a-verifier", response_class=HTMLResponse)
def a_verifier(request: Request):
    docs = db.a_verifier()   # les siens seulement, même avec « Tout voir » : chacun range ses dépôts
    return templates.TemplateResponse(request, "a_verifier.html", {
        "doutes": [d for d in docs if d["statut"] != "erreur"], "erreurs": [d for d in docs if d["statut"] == "erreur"],
        "niveaux": NIVEAUX, "types": TYPES, "matieres": db.matieres(),
        # « Tout voir » : ce qui attend chez les autres, pour info (c'est à eux de ranger leurs dépôts)
        "ailleurs": db.a_verifier_ailleurs() if comptes.tout_voir(moi(), request.url.path) else []})


# --- Organiser : actions de masse -------------------------------------------

def _date_heure(valeur: str):
    """« 2026-10-23T14:00 » saisi sur le site, heure de Paris."""
    try:
        return dt.datetime.fromisoformat(valeur).replace(tzinfo=pronote.PARIS) if valeur else None
    except ValueError:
        raise HTTPException(400, f"date invalide : {valeur}")


ACTIONS = {"niveau": "Changer l'année", "matiere": "Changer la matière", "type": "Changer le type",
           "ia": "Ranger par l'IA (matière et type, garde l'année)", "hors_cours": "Mettre hors cours",
           "cours": "Remettre dans les cours", "relire": "Relire avec Claude (relit le scan, garde l'année)",
           "supprimer": "Supprimer (corbeille kDrive)"}


PAR_PAGE = (25, 50, 100)
SUPPRESSION_MAX = 200


def _filtres_organiser(du="", au="", niveau="", matiere="", type="", statut="", texte="") -> dict:
    return {"du": _date_heure(du), "au": _date_heure(au), "niveau": niveau, "matiere": matiere, "type_": type,
            "statut": statut, "texte": texte}


@app.get("/organiser", response_class=HTMLResponse)
def organiser(request: Request, du: str = "", au: str = "", niveau: str = "", matiere: str = "", type: str = "",
              statut: str = "", texte: str = "", page: int = 1, par: int = 25, message: str = ""):
    filtres = {"du": du, "au": au, "niveau": niveau, "matiere": matiere, "type": type, "statut": statut, "texte": texte}
    par = par if par in PAR_PAGE else PAR_PAGE[0]
    page = max(page, 1)
    docs, total = db.organiser(_filtres_organiser(**filtres), par, (page - 1) * par)
    pages = max(1, -(-total // par))
    if page > pages:  # page demandée au-delà de la fin (après une action de masse)
        page = pages
        docs, total = db.organiser(_filtres_organiser(**filtres), par, (page - 1) * par)
    actifs = {k: v for k, v in filtres.items() if v}
    return templates.TemplateResponse(request, "organiser.html", {
        "docs": docs, "total": total, "page": page, "pages": pages, "par": par, "par_page": PAR_PAGE,
        "f": filtres, "nb_filtres": len(actifs), "requete": urlencode({**filtres, "par": par}),
        "lien_page": lambda n, p=par: "/organiser?" + urlencode({**filtres, "par": p, "page": n}),
        "message": message, "niveaux": NIVEAUX, "types": TYPES, "matieres": db.matieres(), "statuts": db.STATUTS,
        "actions": ACTIONS, "sans_annee": db.SANS_ANNEE})


@app.post("/organiser")
def action_de_masse(ids: list[int] = Form([]), action: str = Form(...), nouveau_niveau: str = Form(""),
                    nouvelle_matiere: str = Form(""), nouveau_type: str = Form(""), requete: str = Form(""),
                    tous: str = Form("")):
    """`tous` : l'action porte sur tous les résultats du filtre, pas seulement la page affichée."""
    valeur = {"niveau": nouveau_niveau, "matiere": nouvelle_matiere, "type": nouveau_type}.get(action, "").strip()[:120]
    if action not in ACTIONS:
        raise HTTPException(400, "action inconnue")
    if (action == "niveau" and valeur not in NIVEAUX) or (action == "type" and valeur not in TYPES) \
            or (action == "matiere" and not valeur):
        raise HTTPException(400, "choisis la nouvelle valeur")
    if tous == "1":
        criteres = {k: v[0] for k, v in parse_qs(requete).items()
                    if k in ("du", "au", "niveau", "matiere", "type", "statut", "texte")}
        ids = db.ids_filtres(_filtres_organiser(**criteres))
    if action == "supprimer":
        if len(ids) > SUPPRESSION_MAX:
            raise HTTPException(400, f"pas plus de {SUPPRESSION_MAX} suppressions à la fois")
        n = sum(_supprimer(i) for i in ids)
        db.demander_scan()  # le worker envoie les fichiers à la corbeille kDrive
        message = f"{n} document{'s' if n > 1 else ''} supprimé{'s' if n > 1 else ''} (fichiers dans la corbeille kDrive)."
        return RedirectResponse(f"/organiser?{requete}&{urlencode({'message': message})}", status_code=303)
    if action in ("niveau", "matiere", "type"):
        n = db.maj_masse(ids, **{action: valeur})
        db.completer_classement(ids)
    elif action == "ia":
        n = db.maj_masse(ids, statut="reclasser")
    elif action == "relire":
        n = db.marquer_relire(ids)
    else:
        n = db.maj_masse(ids, statut="hors_cours" if action == "hors_cours" else "a_verifier")
        db.completer_classement(ids)
    if n:
        db.demander_scan()  # réveille le worker : il déplace les fichiers dans kDrive
    message = f"{n} document{'s' if n > 1 else ''} modifié{'s' if n > 1 else ''}."
    if action == "ia" and n:
        message += " L'IA les range dans les minutes qui viennent (recharge la page)."
    elif action == "relire" and n:
        message += " Claude les relit quand la file d'analyse est vide (page Analyses)."
    elif n:
        message += " Les fichiers sont déplacés dans kDrive en arrière-plan."
    if len(ids) > n:
        message += f" {len(ids) - n} ignoré{'s' if len(ids) - n > 1 else ''} (en analyse, ou en erreur pour l'IA)."
    return RedirectResponse(f"/organiser?{requete}&{urlencode({'message': message})}", status_code=303)


@app.post("/a-verifier/reessayer-tout")
def reessayer_tout():
    if db.reessayer_erreurs():
        db.demander_scan()
    return RedirectResponse("/a-verifier", status_code=303)


# --- Import de dossiers entiers : ce que le tri attend de toi -----------------------------

@app.get("/import", response_class=HTMLResponse)
def page_import(request: Request, message: str = ""):
    lots = []
    for b in db.import_bilan():
        compris = b["compris"] or {}
        arbre = []
        for dossier, n in db.import_dossiers(b["lot"]).items():
            i = importation.indices(dossier.split("/") if dossier else [])
            i.update({k: v for k, v in (compris.get(dossier) or {}).items() if v})
            arbre.append({"chemin": dossier, "nom": dossier.rsplit("/", 1)[-1] or "(racine)",
                          "profondeur": dossier.count("/"), "n": n, **i})
        lots.append({**b, "arbre": arbre[:300]})
    par_lot = defaultdict(lambda: defaultdict(list))
    for f in db.import_fichiers("inutile"):
        par_lot[f["lot"]][f["categorie"]].append(f)
    ordre = list(importation.LIBELLES)  # code d'abord, ce qui est le plus sûrement inutile
    inutiles = {lot: {"n": sum(map(len, cats.values())),
                      "categories": sorted(cats.items(), key=lambda c: ordre.index(c[0]) if c[0] in ordre else 99)}
                for lot, cats in par_lot.items()}
    groupes = [{"cle": g, "pages": db.import_groupe(g)} for g in db.import_groupes(sur=False)]
    return templates.TemplateResponse(request, "import.html", {
        "lots": lots, "inutiles": inutiles, "groupes": [g for g in groupes if g["pages"]],
        "libelles": importation.LIBELLES, "message": message,
        "doutes": db.sensibles("doute"), "corbeille": db.sensibles(), "categories": sensible.LIBELLES,
        "decoupages": db.decoupages(), "seuil_pages": decoupage.SEUIL_PAGES})


@app.post("/import/personnels")
def choix_personnels(ids: list[int] = Form([]), action: str = Form(...)):
    """Documents peut-être personnels : à la corbeille, ou analysés (ce sont des cours)."""
    decision = {"supprimer": "supprime", "analyser": "analyser"}.get(action)
    if decision is None:
        raise HTTPException(400, "action inconnue")
    lignes = db.sensible_choisir(ids, decision)
    # Le worker applique : « supprimer » met à la corbeille kDrive, « analyser » saute le garde-fou
    db.import_marquer([s["kdrive_id"] for s in lignes], "supprimer" if decision == "supprime" else "analyser")
    if lignes:
        db.demander_scan()
    n, pluriel = len(lignes), "s" if len(lignes) > 1 else ""
    message = (f"{n} document{pluriel} part{'ent' if n > 1 else ''} à la corbeille kDrive (récupérable{pluriel} 30 jours)."
               if decision == "supprime" else f"{n} document{pluriel} ajouté{pluriel} à l'analyse.")
    return RedirectResponse(f"/import?{urlencode({'message': message})}", status_code=303)


@app.post("/import/choix")
def choix_import(ids: list[int] = Form([]), action: str = Form(...)):
    """Fichiers inutiles : supprimer (corbeille kDrive), garder à part, ou analyser quand même."""
    decision = {"supprimer": "supprimer", "garder": "garder", "analyser": "analyser"}.get(action)
    if decision is None:
        raise HTTPException(400, "action inconnue")
    fichiers = db.import_fichiers("inutile", ids)
    if decision == "analyser":  # seuls les formats que Claunote sait lire
        fichiers = [f for f in fichiers if not f["dossier"] and PurePosixPath(f["nom"]).suffix.lower() in EXTENSIONS]
    n = db.import_marquer([f["kdrive_id"] for f in fichiers], decision)
    if n:
        db.demander_scan()
    pluriel = "s" if n > 1 else ""
    message = {"supprimer": f"{n} fichier{pluriel} part{'ent' if n > 1 else ''} à la corbeille kDrive (récupérable{pluriel} 30 jours).",
               "garder": f"{n} fichier{pluriel} rangé{pluriel} à part dans Etudes/autres.",
               "analyser": f"{n} fichier{pluriel} ajouté{pluriel} à l'analyse."}[decision]
    if decision == "analyser" and n < len(ids):
        message += f" {len(ids) - n} ignoré{'s' if len(ids) - n > 1 else ''} : format que Claunote ne sait pas lire."
    return RedirectResponse(f"/import?{urlencode({'message': message})}", status_code=303)


@app.post("/import/decouper")
def decouper_import(groupe: str = Form(...), coupes: list[int] = Form([]), action: str = Form("decouper")):
    """Scans au regroupement incertain : un document commence à chaque page cochée."""
    pages = db.import_groupe(groupe)
    if not pages:
        return RedirectResponse("/import", status_code=303)
    ordres = [p["ordre"] for p in pages]
    morceaux = [[o] for o in ordres] if action == "separer" else importation.decouper(ordres, set(coupes))
    par_ordre = {p["ordre"]: p["kdrive_id"] for p in pages}
    for k, morceau in enumerate(morceaux):
        ids = [par_ordre[o] for o in morceau]
        if len(ids) == 1:
            db.import_marquer(ids, "analyser", groupe=None)
        else:
            for ordre, i in enumerate(ids):
                db.import_marquer([i], "page", groupe=f"{groupe}#{k + 1}", ordre=ordre, sur=True)
    db.demander_scan()
    docs = len(morceaux)
    return RedirectResponse(f"/import?{urlencode({'message': f'{len(pages)} pages → {docs} document' + ('s' if docs > 1 else '') + '.'})}",
                            status_code=303)


@app.get("/import/fichier/{kdrive_id}")
def fichier_import(kdrive_id: int):
    """Aperçu d'un fichier en attente de tri (uniquement ceux du tri, pas tout kDrive)."""
    f = db.import_connus([kdrive_id])
    if kdrive_id not in f:
        raise HTTPException(404)
    lignes = db.import_fichiers(f[kdrive_id], [kdrive_id])
    if not lignes:
        raise HTTPException(404)
    nom = lignes[0]["nom"]
    if PurePosixPath(nom).suffix.lower() not in importation.IMAGES:
        return _servir(kdrive_id, nom)
    # Miniature légère : une page de scan pèse souvent plusieurs Mo
    with tempfile.TemporaryDirectory() as tmp:
        with ou_disparu(nom):
            chemin = KDrive.from_env().download(kdrive_id, Path(tmp) / PurePosixPath(nom).name)
        return Response(importation.miniature(chemin), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})


def _annees_matieres(comptes: list[dict]) -> list[dict]:
    """Une carte par année : formation, référentiel, matières rangées et où les ranger (page Matières)."""
    par_niveau = defaultdict(list)
    for r in comptes:
        par_niveau[r["niveau"]].append(r)
    forms = {f["niveau"]: f for f in db.formations()}
    regles = db.matieres_regles()
    annees = []
    for niveau in reversed(NIVEAUX):
        if niveau not in par_niveau and niveau not in forms:
            continue
        f = forms.get(niveau)
        ref = f["referentiel"] if f and f["statut"] == "pret" else None
        rangees = par_niveau.get(niveau, [])
        noms = [r["matiere"] for r in rangees]
        n_par_nom = {r["matiere"]: r["n"] for r in rangees}
        officielles = [{**m, "n": n_par_nom.get(m["nom"], 0)} for m in (ref or {}).get("matieres", [])]
        annees.append({
            "niveau": niveau, "formation": f, "ref": ref, "rangees": rangees, "officielles": officielles,
            "noms_officiels": [m["nom"] for m in officielles],
            "suggestions": formations.suggestions_reorganisation(niveau, noms, ref, regles),
            "regles": sorted(((src, cible) for (n, src), cible in regles.items() if n == niveau), key=lambda x: x[1]),
            "propositions": formations.suggestions(niveau)})
    return annees


@app.get("/organiser/matieres", response_class=HTMLResponse)
def page_matieres(request: Request, message: str = ""):
    comptes, groupes = _propositions_matieres()
    annees = _annees_matieres(comptes)
    montrees = {a["niveau"] for a in annees}
    officiels = {a["niveau"]: a["noms_officiels"] for a in annees}
    for g in groupes:   # le nom du référentiel de l'année, s'il est dans le groupe
        nom = next((n["nom"] for n in g["noms"] if n["nom"] in officiels.get(g["niveau"], [])), None)
        g["nom"] = nom or g["nom"]
    return templates.TemplateResponse(request, "matieres.html", {
        "groupes": groupes, "annees": annees, "message": message, "pause": _claude_en_pause(),
        "GARDER": GARDER, "AUTRE": AUTRE, "autres_niveaux": [n for n in reversed(NIVEAUX) if n not in montrees],
        "suggestions_formation": formations.suggestions(),
        "en_attente": any(a["formation"] and a["formation"]["statut"] in ("a_chercher", "en_cours") for a in annees),
        "nb_distinctes": sum(map(len, db.matieres_distinctes().values()))})


def _vers_matieres(message: str, niveau: str = "") -> RedirectResponse:
    ancre = f"#annee-{niveau}" if niveau else ""
    return RedirectResponse(f"/organiser/matieres?{urlencode({'message': message})}{ancre}", status_code=303)


@app.post("/organiser/formation")
def definir_formation(niveau: str = Form(...), nom: str = Form("")):
    """Nom de la formation d'une année : Claude cherchera son référentiel officiel (worker)."""
    if niveau not in NIVEAUX:
        raise HTTPException(400, "année inconnue")
    nom = " ".join(nom.split())[:200]
    db.definir_formation(niveau, nom)
    if not nom:
        return _vers_matieres(f"{niveau} : formation oubliée. Les règles de rangement restent.", niveau)
    db.demander_scan(prioritaire=True)   # réveille le fil prioritaire du worker
    return _vers_matieres(f"{niveau} : « {nom} » enregistrée. Claude cherche le référentiel officiel "
                          "(quelques minutes) ; la page se met à jour toute seule.", niveau)


@app.post("/organiser/reorganiser")
async def reorganiser_matieres(request: Request):
    """Ranger chaque matière d'une année dans une autre (officielle, existante ou nouveau nom).
    Chaque changement devient une règle : les prochains dépôts suivent le même rangement."""
    f = await request.form()
    niveau = f.get("niveau", "")
    if niveau not in NIVEAUX:
        raise HTTPException(400, "année inconnue")
    anciennes, cibles, autres = f.getlist("ancienne"), f.getlist("cible"), f.getlist("autre")
    if not (len(anciennes) == len(cibles) == len(autres)):
        raise HTTPException(400, "formulaire incomplet")
    vers: dict[str, list[str]] = defaultdict(list)
    for ancienne, cible, autre in zip(anciennes, cibles, autres):
        cible = " ".join(autre.split())[:80] if cible == AUTRE else cible
        if ancienne and cible and cible not in (GARDER, AUTRE) and cible != ancienne:
            vers[cible].append(ancienne)
    if not vers:
        return _vers_matieres(f"{niveau} : rien à changer.", niveau)
    n = sum(db.fusionner_matieres(niveau, olds, cible) for cible, olds in vers.items())
    if n:
        db.demander_scan()   # le worker déplace les fichiers
    resume = " ; ".join(f"{', '.join(olds)} → {cible}" for cible, olds in vers.items())
    return _vers_matieres(f"{niveau} : {resume}. {n} document{'s' if n > 1 else ''} rangé{'s' if n > 1 else ''} "
                          "autrement ; les prochains dépôts suivront ce rangement.", niveau)


@app.post("/organiser/regles/supprimer")
def supprimer_regle(niveau: str = Form(...), source: str = Form(...)):
    db.supprimer_regle(niveau, source)
    return _vers_matieres(f"{niveau} : règle « {source} » retirée. Les documents déjà rangés ne bougent pas.", niveau)


@app.post("/organiser/matieres/ia", response_class=HTMLResponse)
def matieres_ia(request: Request):
    """Second avis de l'IA (court appel Haiku) ; les propositions locales restent affichées."""
    comptes, groupes = _propositions_matieres()
    erreur = None
    if not comptes:
        ia = []
    else:
        try:
            ia = matieres.demander_ia(comptes, db.titres_par_matiere(),
                                      local.essayer_json if local.reglages()["mode"] != "jamais" else None)
        except LimiteAtteinte:
            ia, erreur = [], "Limite de ton forfait Claude atteinte : réessaie plus tard."
        except (ClaudeIndisponible, ErreurAgent) as e:
            ia, erreur = [], f"L'IA n'a pas pu répondre : {str(e)[:200]}"
    distinctes = db.matieres_distinctes()
    nouvelles = [g for g in matieres.fusionner_propositions(groupes, ia)[len(groupes):]
                 if not matieres.deja_tranche(g, distinctes)]
    return templates.TemplateResponse(request, "_matieres_ia.html", {"groupes": nouvelles, "erreur": erreur})


@app.post("/organiser/matieres/garder")
async def garder_matieres(request: Request):
    """« Laisser tel quel » : ces matières restent séparées, la proposition ne revient plus."""
    f = await request.form()
    niveau, noms = f.get("niveau", ""), [n for n in f.getlist("tous") if n]
    if niveau not in NIVEAUX or len(set(noms)) < 2:
        raise HTTPException(400, "proposition inconnue")
    db.garder_distinctes(niveau, noms)
    message = (f"{niveau} : {', '.join(sorted(set(noms)))} restent séparées. "
               "Elles ne te seront plus proposées à la fusion, et les prochains scans garderont ces noms.")
    return RedirectResponse(f"/organiser/matieres?{urlencode({'message': message})}", status_code=303)


@app.post("/organiser/matieres/reproposer")
def reproposer_matieres():
    n = db.oublier_distinctes()
    message = f"{n} choix « laisser tel quel » oublié{'s' if n > 1 else ''} : les propositions reviennent."
    return RedirectResponse(f"/organiser/matieres?{urlencode({'message': message})}", status_code=303)


@app.post("/organiser/matieres/fusionner")
async def fusionner_matieres(request: Request):
    """Fusionne des matières d'une même année sous un seul nom (choisi ou tapé)."""
    f = await request.form()
    niveau, nom = f.get("niveau", ""), " ".join((f.get("nom") or "").split())
    noms = [n for n in f.getlist("noms") if n]
    if niveau not in NIVEAUX or not nom or len(set(noms) | {nom}) < 2:
        raise HTTPException(400, "choisis au moins deux matières de la même année et le nom à garder")
    n = db.fusionner_matieres(niveau, noms, nom)
    if n:
        db.demander_scan()  # réveille le worker : il déplace les fichiers dans kDrive
    message = (f"{niveau} : {', '.join(m for m in noms if m != nom)} → {nom}. "
               f"{n} document{'s' if n > 1 else ''} renommé{'s' if n > 1 else ''}, "
               "les fichiers sont déplacés dans kDrive en arrière-plan, et les prochains dépôts suivront ce nom.")
    return RedirectResponse(f"/organiser/matieres?{urlencode({'message': message})}", status_code=303)


@app.post("/scan", response_class=HTMLResponse)
def scan():
    db.demander_scan()
    return "Scan demandé : le worker vérifie l'inbox dans les 5 secondes."


