"""Agenda : emploi du temps, Pronote, résultats.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
from urllib.parse import urlencode
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from claunote import comptes, db, emploi_du_temps, ical, matieres, pronote, resultats

from claunote.main import (_sans_erreur, app, matiere_lisible, moi, templates)


# --- Scolarité (ex-Agenda, Pronote) -------------------------------------------------------

def _agenda(request: Request, erreur: str | None = None, message: str | None = None):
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
    if not etat.get("connecte") and ctx["ical"].get("actif"):
        ctx |= _emploi_du_temps([])   # pas de Pronote : l'emploi du temps du lien iCal
    if etat.get("connecte"):
        matieres = sorted({r["matiere"] for r in db.niveaux_matieres()})
        evaluations = [{**e, "cours": pronote.trouver_matiere(e["matiere"], matieres)}
                       for e in db.evenements_a_venir("evaluation", 60)]
        ctx |= {"evaluations": evaluations, "devoirs": db.evenements_a_venir("devoir", 14),
                "documents": db.documents_pronote(30),
                "notes": db.notes_recentes(15), "synchro": db.etat_valeur(pronote.cle("pronote_synchro")),
                "erreurs_synchro": db.etat_valeur(pronote.cle("pronote_erreurs")), "paris": pronote.PARIS}
        ctx |= _emploi_du_temps(evaluations)
        ctx["a_venir"] = _a_venir(evaluations, ctx["devoirs"])
    return templates.TemplateResponse(request, "agenda.html", ctx)


def _a_venir(evaluations: list[dict], devoirs: list[dict]) -> list[tuple]:
    """Évaluations et devoirs sur une seule frise, regroupés par jour : [(date, [événements])], le plus proche d'abord."""
    par_jour: dict = {}
    for e in sorted(evaluations + devoirs, key=lambda e: (e["le"], e.get("genre") != "evaluation")):
        par_jour.setdefault(e["le"].astimezone(pronote.PARIS).date(), []).append(e)
    return list(par_jour.items())


def _emploi_du_temps(evaluations: list[dict]) -> dict:
    """Emploi du temps des 2 semaines (contrôles repérés) et quoi revoir avant les prochains cours."""
    maintenant = dt.datetime.now(pronote.PARIS)
    try:
        jours = emploi_du_temps.jours(maintenant.date(), 14)
    except Exception:
        return {"edt_jours": []}
    controles = {(e["matiere"], e["le"].astimezone(pronote.PARIS).replace(second=0, microsecond=0))
                 for e in evaluations if e["id"].startswith("cours:")}
    for j in jours:
        for c in j["creneaux"]:
            c["controle"] = (c.get("matiere"), c["debut"].replace(second=0, microsecond=0)) in controles
            c["maintenant"] = c["debut"] <= maintenant < c["fin"]
    return {"edt_jours": jours, "edt_connu": emploi_du_temps.connu(maintenant.date()), "maintenant": maintenant,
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
def agenda(request: Request):
    return _agenda(request)


@app.get("/agenda/resultats", response_class=HTMLResponse)
def page_resultats(request: Request, periode: str | None = None):
    """Statistiques des notes Pronote par semestre / trimestre et sur l'année (lues en base : aucun appel à Pronote)."""
    maintenant = dt.datetime.now(pronote.PARIS)
    r = resultats.calculer(db.resultats_donnees(), periode, maintenant)
    for p in (r["graphe"] or {}).get("points", []):   # bulle de la courbe : noms de matières lisibles
        for n in p["notes"]:
            n["matiere"] = matiere_lisible(n["matiere"])
    return templates.TemplateResponse(request, "resultats.html", {"r": r, "paris": pronote.PARIS,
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
def agenda_preparer(ev_id: str = Form(...)):
    """Évaluation Pronote → révision sur les cours de la matière (ou formulaire prérempli)."""
    if not comptes.peut(moi(), "reviser"):   # sans « Réviser », il ne pourrait pas ouvrir la révision créée
        raise HTTPException(403, "Ton compte n'a pas le droit « Réviser ».")
    ev = db.evenement(ev_id)
    if ev is None:
        raise HTTPException(404)
    if ev["revision_id"]:
        return RedirectResponse(f"/revision/{ev['revision_id']}", status_code=303)
    rev_id = pronote.preparer(ev)
    if rev_id:
        return RedirectResponse(f"/revision/{rev_id}", status_code=303)
    le = ev["le"].astimezone(pronote.PARIS).date()
    params = {"sujet": ev["titre"] if ev["id"].startswith("devoir:") else "", "genre": "fiche",
              "date_eval": le.isoformat()}
    return RedirectResponse(f"/reviser/nouvelle?{urlencode(params)}", status_code=303)
