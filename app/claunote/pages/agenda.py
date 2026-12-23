"""Agenda : emploi du temps, Pronote, résultats.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
from urllib.parse import urlencode
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from claunote import comptes, db, emploi_du_temps, ical, pronote, resultats, saisie, simulateur, supprimes

from claunote.main import (_fait, _sans_erreur, app, matiere_lisible, moi, templates)


# --- Scolarité (ex-Agenda, Pronote) -------------------------------------------------------

VUES = ("a-venir", "emploi-du-temps", "documents")
JOURS_PROCHES = 7   # « À venir » : une semaine, puis « Voir la suite »


def _agenda(request: Request, erreur: str | None = None, message: str | None = None, vue: str = "a-venir"):
    try:
        etat = pronote.Client().etat()
    except pronote.ErreurPronote:
        # Service arrêté (mise à jour, redémarrage) : l'agenda de la dernière synchro reste lisible
        etat = {"connecte": bool(db.etat_valeur(pronote.cle("pronote_synchro"))), "injoignable": True}
    pause = pronote.pause()
    if pause:
        pause["autre_jour"] = pause["jusqu"].date() != dt.datetime.now(pronote.PARIS).date()
    ctx = {"etat": etat, "erreur": erreur, "message": message, "pause": pause,
           "ical": _sans_erreur(ical.etat) or {}}
    # Avec ou sans Pronote : les contrôles et devoirs saisis à la main, et ce que la dernière synchro avait laissé
    matieres = sorted({r["matiere"] for r in db.niveaux_matieres()})
    evaluations = [{**e, "cours": pronote.trouver_matiere(e["matiere"], matieres)}
                   for e in _visibles("evaluation", 60)]
    devoirs = _visibles("devoir", 14)
    ctx |= {**_a_venir(evaluations, devoirs), "documents": db.documents_pronote(30), "synchro": db.etat_valeur(pronote.cle("pronote_synchro")),
            "erreurs_synchro": db.etat_valeur(pronote.cle("pronote_erreurs")), "paris": pronote.PARIS}
    ctx["edt_montre"] = bool(etat.get("connecte") or ctx["ical"].get("actif"))   # sans Pronote : celui du lien iCal
    if ctx["edt_montre"]:
        ctx |= _emploi_du_temps(evaluations)
    ctx["docs_montres"] = bool(etat.get("connecte") or ctx["documents"])
    montrees = {"a-venir", *(["emploi-du-temps"] if ctx["edt_montre"] else []), *(["documents"] if ctx["docs_montres"] else [])}
    ctx |= {"vue": vue if vue in montrees else "a-venir",
            "onglets_scolarite": _onglets(ctx["edt_montre"], bool(etat.get("connecte") or db.notes_recentes(1)))}
    return templates.TemplateResponse(request, "agenda.html", ctx)


def _visibles(genre: str, jours: int) -> list[dict]:
    """Ceux de Pronote sur les prochaines semaines, et toutes les saisies, même lointaines : sinon un contrôle ajouté
    pour dans trois mois semblerait perdu."""
    limite = dt.datetime.now(pronote.PARIS) + dt.timedelta(days=jours)
    return [e for e in db.evenements_a_venir(genre, saisie.JOURS_MAX + 2) if saisie.a_la_main(e) or e["le"] < limite]


def _a_venir(evaluations: list[dict], devoirs: list[dict]) -> dict:
    """Évaluations et devoirs sur une seule frise, regroupés par jour ([(date, [événements])], le plus proche d'abord) :
    ceux des 7 prochains jours, puis la suite. Semaine vide : le premier jour qui a quelque chose, plutôt qu'une page vide."""
    par_jour: dict = {}
    for e in sorted(evaluations + devoirs, key=lambda e: (e["le"], e.get("genre") != "evaluation")):
        par_jour.setdefault(e["le"].astimezone(pronote.PARIS).date(), []).append(e)
    jours = list(par_jour.items())
    limite = dt.datetime.now(pronote.PARIS).date() + dt.timedelta(days=JOURS_PROCHES)
    n = sum(j < limite for j, _ in jours)
    proches, suite = jours[:max(n, 1)], jours[max(n, 1):]
    return {"a_venir": jours, "proches": proches, "suite": suite, "nb_suite": sum(len(evs) for _, evs in suite),
            "rien_7_jours": bool(jours) and not n, "nb_venir": sum(not e.get("fait") for _, evs in jours[:n] for e in evs)}


def _onglets(edt: bool, notes: bool) -> list[tuple]:
    """(clé, adresse, nom) des onglets de Scolarité ; seulement ceux qui ont quelque chose à montrer."""
    return ([("a-venir", "/agenda", "À venir")] + ([("emploi-du-temps", "/agenda?vue=emploi-du-temps", "Emploi du temps")] if edt else [])
            + ([("resultats", "/agenda/resultats", "Résultats")] if notes else []))


def _emploi_du_temps(evaluations: list[dict]) -> dict:
    """Emploi du temps des 2 semaines (contrôles repérés) et quoi revoir avant les prochains cours."""
    maintenant = dt.datetime.now(pronote.PARIS)
    try:
        jours = emploi_du_temps.jours(maintenant.date(), 14)
    except Exception:
        return {"edt_jours": []}
    for j in jours:
        controles = saisie.creneaux_de_controle(evaluations, j["creneaux"])
        for i, c in enumerate(j["creneaux"]):
            c["controle"] = i in controles
            c["maintenant"] = c["debut"] <= maintenant < c["fin"]
    # La journée finie (ou sans cours) : ouvert sur le prochain jour, pas sur les cours déjà passés
    ouvert = next((j["date"] for j in jours if max(c["fin"] for c in j["creneaux"]) > maintenant), jours[0]["date"] if jours else None)
    return {"edt_jours": jours, "edt_ouvert": ouvert, "edt_connu": emploi_du_temps.connu(maintenant.date()), "maintenant": maintenant,
            "avance": _sans_erreur(lambda: emploi_du_temps.avant_les_cours(maintenant.date()))}


def _demander_documents():
    """Le worker récupère les documents des profs (trop long pour une page web), sur la session Pronote que la page
    vient d'ouvrir : seulement les documents, pas une deuxième synchro."""
    db.etat_ecrire(pronote.cle("pronote_documents"), "oui")   # le sien : chaque compte a son Pronote
    db.demander_scan()  # réveille le worker


SYNCHRO_RAPPROCHEE = dt.timedelta(minutes=10)   # bouton Synchroniser : pas deux synchros en moins de 10 min


def _connecter(request: Request, connexion) -> HTMLResponse:
    try:
        try:
            connexion()
        except pronote.ErreurPronote as e:
            pronote.noter_echec(e)   # IP suspendue : tous les comptes en pause, comme pour le worker
            raise
        pronote.noter_succes()   # la connexion a marché : Pronote ne bloque plus, fin de la pause
        r = pronote.synchroniser()
    except pronote.ErreurPronote as e:
        return _agenda(request, erreur=str(e))
    _demander_documents()
    return _agenda(request, message=f"Connecté à Pronote : {r.get('evenements', 0)} évaluation(s) et devoir(s) récupérés. "
                                    "Les documents des profs arrivent dans Cours dans quelques minutes.")


@app.get("/agenda", response_class=HTMLResponse)
def agenda(request: Request, vue: str = "a-venir"):
    return _agenda(request, vue=vue)


@app.get("/agenda/resultats", response_class=HTMLResponse)
def page_resultats(request: Request, periode: str | None = None):
    """Statistiques des notes Pronote par semestre / trimestre et sur l'année (lues en base : aucun appel à Pronote)."""
    return _resultats(request, periode, {})


@app.get("/agenda/resultats/simuler", response_class=HTMLResponse)
def simuler_moyenne(request: Request, periode: str | None = None, matiere: str = "", coef: str = "", sur: str = "",
                    vise: str = "", note: str = ""):
    """La réponse seule pendant la frappe ; toute la page sans JavaScript. Rien n'est enregistré."""
    return _resultats(request, periode, {"matiere": matiere, "coef": coef, "sur": sur, "vise": vise, "note": note})


def _matiere_du_prochain_controle(matieres: list[str]) -> str | None:
    for e in _sans_erreur(lambda: db.evenements_a_venir("evaluation", 60, a_faire=True)) or []:
        for m in matieres:
            if saisie.meme_matiere(e["matiere"], m):
                return m
    return None


def _resultats(request: Request, periode: str | None, champs: dict):
    maintenant = dt.datetime.now(pronote.PARIS)
    donnees = db.resultats_donnees()
    if champs and request.headers.get("HX-Request"):
        s = simulateur.preparer(donnees, periode, champs, maintenant)
        if s is None:
            raise HTTPException(404, "Plus de note à simuler sur cette période.")
        return templates.TemplateResponse(request, "_simulateur_resultat.html", {"s": s})
    r = resultats.calculer(donnees, periode, maintenant)
    simu = simulateur.preparer(donnees, r["cle"], champs, maintenant, _matiere_du_prochain_controle)
    for p in (r["graphe"] or {}).get("points", []):   # bulle de la courbe : noms de matières lisibles
        for n in p["notes"]:
            n["matiere"] = matiere_lisible(n["matiere"])
    edt = bool(db.etat_valeur(pronote.cle("pronote_synchro")) or (_sans_erreur(ical.etat) or {}).get("actif"))   # sans appeler Pronote
    return templates.TemplateResponse(request, "resultats.html", {
        "r": r, "simu": simu, "paris": pronote.PARIS, "vue": "resultats", "onglets_scolarite": _onglets(edt, True),
        "nb_venir": _a_venir(_visibles("evaluation", JOURS_PROCHES), _visibles("devoir", JOURS_PROCHES))["nb_venir"],
        "notes": [n for n in db.notes_recentes(60) if r["cle"] in (None, resultats.ANNEE, n.get("periode"))][:15],
        "MOIS_COURTS": resultats.MOIS_COURTS})


@app.post("/agenda/connexion-qr", response_class=HTMLResponse)
def agenda_connexion_qr(request: Request, qr: str = Form(...), pin: str = Form(...)):
    return _connecter(request, lambda: pronote.Client().connexion_qr(qr.strip(), pin.strip()))


@app.post("/agenda/connexion", response_class=HTMLResponse)
def agenda_connexion(request: Request, url: str = Form(...), identifiant: str = Form(...),
                     mot_de_passe: str = Form(...)):
    return _connecter(request, lambda: pronote.Client().connexion_identifiants(url.strip(), identifiant.strip(),
                                                                               mot_de_passe))


@app.post("/agenda/synchroniser", response_class=HTMLResponse)
def agenda_synchroniser(request: Request):
    age = _sans_erreur(pronote.synchro_recente)
    if age is not None and age < SYNCHRO_RAPPROCHEE:
        # Chaque appui = des requêtes à Pronote depuis l'IP de la maison : rien de neuf en quelques minutes
        return _agenda(request, message=f"Déjà synchronisé il y a {max(1, int(age.total_seconds() // 60))} min : "
                                        "réessaie dans quelques minutes.")
    try:
        r = pronote.synchroniser()
    except pronote.ErreurPronote as e:
        return _agenda(request, erreur=str(e))
    _demander_documents()
    msg = (f"Synchronisé : {r.get('evenements', 0)} évaluation(s) et devoir(s). "
           "Les nouveaux documents des profs sont récupérés en arrière-plan.")
    if r.get("preparees"):
        msg += f" {len(r['preparees'])} révision(s) lancée(s)."
    return _agenda(request, message=msg)


@app.post("/agenda/ical", response_class=HTMLResponse)
def agenda_ical(request: Request, lien: str = Form(""), retirer: bool = Form(False)):
    """Lien iCal de Pronote : l'emploi du temps de secours quand Pronote bloque Claunote."""
    if retirer:
        ical.enregistrer(None)
        return _agenda(request, message="Lien iCal retiré.")
    try:
        url = ical.valider(lien)
        cours = ical.lire(ical.telecharger(url), *_fenetre_ical())
    except ical.ErreurIcal as e:
        return _agenda(request, erreur=str(e))
    ical.enregistrer(url)
    message = f"Lien iCal enregistré : {len(cours)} cours trouvés sur 4 semaines."
    if pronote.pause() or not _pronote_connecte():
        try:   # Pronote indisponible : l'emploi du temps vient de ce lien dès maintenant
            ical.synchroniser()
            message += " L'emploi du temps vient de ce lien tant que Pronote n'est pas disponible."
        except ical.ErreurIcal as e:
            return _agenda(request, erreur=str(e))
    else:
        message += " Il prendra le relais si Pronote bloque Claunote."
    return _agenda(request, message=message)


def _fenetre_ical() -> tuple[dt.datetime, dt.datetime]:
    du = dt.datetime.now(pronote.PARIS).replace(hour=0, minute=0, second=0, microsecond=0)
    return du, du + dt.timedelta(days=ical.JOURS)


def _pronote_connecte() -> bool:
    try:
        return bool(pronote.Client().etat().get("connecte"))
    except pronote.ErreurPronote:
        return False


@app.post("/agenda/deconnexion")
def agenda_deconnexion():
    try:
        pronote.Client().deconnexion()
    except pronote.ErreurPronote:
        pass
    return RedirectResponse("/agenda", status_code=303)


@app.post("/agenda/preparer")
def agenda_preparer(ev_id: str = Form(...), avant: str | None = Form(None)):
    """Évaluation (Pronote ou saisie à la main) → révision sur les cours de la matière (ou formulaire prérempli).
    `avant` : la fiche déjà liée au contrôle quand la page a été ouverte. Encore elle : on en veut une autre ; plus elle
    (double toucher, deuxième onglet) : la nouvelle est déjà demandée, on l'ouvre."""
    if not comptes.peut(moi(), "reviser"):   # sans « Réviser », il ne pourrait pas ouvrir la révision créée
        raise HTTPException(403, "Ton compte n'a pas le droit « Réviser ».")
    ev = db.evenement(ev_id)
    if ev is None:
        raise HTTPException(404)
    if ev["revision_id"] and avant != str(ev["revision_id"]):
        return RedirectResponse(f"/revision/{ev['revision_id']}", status_code=303)
    rev_id = pronote.preparer(ev)
    if rev_id:
        return RedirectResponse(f"/revision/{rev_id}", status_code=303)
    le = ev["le"].astimezone(pronote.PARIS).date()
    params = {"sujet": pronote.sujet_evaluation(ev), "genre": "fiche",
              "date_eval": le.isoformat()}
    return RedirectResponse(f"/reviser/nouvelle?{urlencode(params)}", status_code=303)


# --- Contrôles et devoirs ajoutés à la main (saisie.py) ----------------------------------------------------

def _formulaire_saisie(request: Request, valeurs: dict, ident: str, existe: bool, erreur: saisie.SaisieInvalide | None = None):
    aujourd_hui = dt.datetime.now(pronote.PARIS).date()
    return templates.TemplateResponse(request, "agenda_saisie.html", {
        "v": valeurs, "ident": ident, "existe": existe, "erreur": str(erreur) if erreur else "",
        "champ": erreur.champ if erreur else "", "genres": saisie.GENRES, "tailles": saisie.TAILLES,
        "aujourd_hui": aujourd_hui, "date_max": aujourd_hui + dt.timedelta(days=saisie.JOURS_MAX),
        "matieres": _matieres_connues()}, status_code=400 if erreur else 200)


def _matieres_connues() -> list[str]:
    """Les matières de ses cours et celles de Pronote, sous leur nom lisible."""
    return sorted({matiere_lisible(m) for m in [*db.matieres(), *db.matieres_pronote()] if m}, key=pronote.normaliser)


def _saisie(ident: str) -> dict | None:
    return db.saisie(saisie.PREFIXE + ident) if saisie.IDENT.fullmatch(ident) else None


def _disparue(request: Request):
    """Supprimée dans un autre onglet ou sur un autre appareil : la page Scolarité à jour, qui le dit."""
    reponse = _agenda(request, message="Ce contrôle ou ce devoir n'existe plus : il a été supprimé entre-temps.")
    reponse.status_code = 404
    return reponse


def _lire_saisie(genre, matiere, date, titre, description) -> dict:
    champs = saisie.valider(genre, matiere, date, titre, description, dt.datetime.now(pronote.PARIS).date())
    # « maths » écrit de mémoire : le nom de ses cours, sinon « Réviser » ne les trouverait pas
    champs["matiere"] = saisie.nom_connu(champs["matiere"], _matieres_connues())
    return champs


@app.get("/agenda/saisie", response_class=HTMLResponse)
def nouvelle_saisie(request: Request, genre: str = "evaluation"):
    return _formulaire_saisie(request, {"genre": genre if genre in saisie.GENRES else "evaluation"}, saisie.nouvel_ident(), False)


@app.post("/agenda/saisie", response_class=HTMLResponse)
def ajouter_saisie(request: Request, genre: str = Form(""), matiere: str = Form(""), date: str = Form(""),
                   titre: str = Form(""), description: str = Form(""), ident: str = Form("")):
    try:
        champs = _lire_saisie(genre, matiere, date, titre, description)
    except saisie.SaisieInvalide as e:
        return _formulaire_saisie(request, {"genre": genre, "matiere": matiere, "date": date, "titre": titre,
                                            "description": description}, ident, False, e)
    ident = saisie.ajouter(ident, champs)   # l'ancre ouvre « Voir la suite » si la date est loin
    return _fait(RedirectResponse(f"/agenda#ev-{ident}", status_code=303), f"{saisie.GENRES[genre]} ajouté")


@app.get("/agenda/saisie/{ident}", response_class=HTMLResponse)
def modifier_saisie(request: Request, ident: str):
    e = _saisie(ident)
    if e is None:
        return _disparue(request)
    return _formulaire_saisie(request, {**e, "date": saisie.jour(e).isoformat()}, ident, True)


@app.post("/agenda/saisie/{ident}", response_class=HTMLResponse)
def enregistrer_saisie(request: Request, ident: str, genre: str = Form(""), matiere: str = Form(""), date: str = Form(""),
                       titre: str = Form(""), description: str = Form("")):
    avant = _saisie(ident)
    if avant is None:   # supprimée entre-temps : le texte écrit reste, prêt à être ajouté de nouveau
        reponse = _formulaire_saisie(request, {"genre": genre, "matiere": matiere, "date": date, "titre": titre, "description": description},
                                     saisie.nouvel_ident(), False, saisie.SaisieInvalide(
                                         "Il a été supprimé entre-temps : « Ajouter » le remet avec ce texte.", ""))
        reponse.status_code = 404
        return reponse
    try:
        champs = _lire_saisie(genre, matiere, date, titre, description)
    except saisie.SaisieInvalide as e:
        return _formulaire_saisie(request, {"genre": genre, "matiere": matiere, "date": date, "titre": titre,
                                            "description": description}, ident, True, e)
    saisie.modifier(avant, champs)
    return _fait(RedirectResponse(f"/agenda#ev-{ident}", status_code=303), f"{saisie.GENRES[genre]} modifié")


@app.post("/agenda/saisie/{ident}/fait", response_class=HTMLResponse)
def saisie_faite(request: Request, ident: str, fait: bool = Form(True)):
    """`fait` : l'état voulu, pas une bascule (deux touchers ne s'annulent pas)."""
    if _saisie(ident) is None:
        return _disparue(request)
    db.maj_saisie(saisie.PREFIXE + ident, fait=fait)
    return _fait(RedirectResponse(f"/agenda#ev-{ident}", status_code=303), "Marqué comme fait" if fait else "Remis à faire")


@app.post("/agenda/saisie/{ident}/supprimer", response_class=HTMLResponse)
def supprimer_saisie(request: Request, ident: str):
    e = _saisie(ident)
    if e is None:
        return _disparue(request)
    chez_pronote = bool((db.evenement(e["id"]) or {}).get("pronote"))
    db.partager_fiche(e["id"])
    sid = supprimes.mettre_de_cote("saisie", f"{e['titre']} ({matiere_lisible(e['matiere'])})", [("pronote_evenements", e["id"])])
    return _fait(RedirectResponse("/agenda#a-venir", status_code=303),
                 "Ta saisie est supprimée, celui de Pronote reste" if chez_pronote else f"{saisie.GENRES[e['genre']]} supprimé",
                 f"/supprimes/{sid}/restaurer")
