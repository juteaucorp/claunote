"""Réglages de son compte : profil, apparence, notifications, données, conditions.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import datetime as dt
import html
import re
import threading
from urllib.parse import quote, urlencode
from fastapi import Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from claunote import appareils, apparence, auth, comptes, cursus, db, demandes_ia, disque, emploi_du_temps, export, fonctions, installation, kdrive_seul, maj, memoire, notifications, profil, pronote, reglages, securite, supprimes, verrou, version
from claunote.kdrive import KDrive

from claunote.main import (_contexte_compte, _cookie_session, _duree_min, _echec_code, _fait, _noter_reglage, _page_installation, _refus_apercu, _sans_erreur, adresse_https, apercu_en_cours, app, bandeau_service, etat_service, moi, templates)


@app.post("/compte/double-auth")
def double_auth_preparer(request: Request):
    """Nouveau QR code à scanner. Refusé une fois la double authentification active (réinitialisation : VM ou admin)."""
    try:
        if verrou.preparer(moi()["id"]) is None:
            raise HTTPException(403, f"Déjà configurée : réinitialisation seulement sur la VM ({verrou.COMMANDE}).")
    except reglages.CleIndisponible as e:
        return templates.TemplateResponse(request, "compte.html", _contexte_compte(request, erreur_2fa=str(e)),
                                          status_code=400)
    return RedirectResponse("/compte#double-auth", status_code=303)


@app.post("/compte/double-auth/confirmer", response_class=HTMLResponse)
def double_auth_confirmer(request: Request, code: str = Form("")):
    compte = moi()
    if not verrou.confirmer(compte["id"], code.strip().replace(" ", "")):
        return templates.TemplateResponse(request, "compte.html", _contexte_compte(
            request, erreur_2fa="Code refusé : tape le code à 6 chiffres affiché par l'appli (l'heure du téléphone "
                                "doit être juste)."), status_code=400)
    if comptes.est_admin(compte):
        securite.noter("code_admin", request, f"double authentification de {compte['identifiant']} configurée",
                       alerte=f"Double authentification de {compte['identifiant']} configurée sur le site. "
                              "Si ce n'est pas toi : réinitialise-la sur la VM.")
    else:
        securite.noter("code_2fa", request, f"double authentification de {compte['identifiant']} activée")
    return RedirectResponse("/compte?double_auth=ok#double-auth", status_code=303)


@app.post("/compte/double-auth/retirer", response_class=HTMLResponse)
def double_auth_retirer(request: Request, code: str = Form("")):
    """Invité qui l'avait activée lui-même : la retirer avec un code de l'appli (pas si l'admin l'exige)."""
    compte = moi()
    if verrou.exigee(compte):
        raise HTTPException(403, "Double authentification obligatoire pour ce compte.")
    res = verrou.verifier(compte["id"], code.strip().replace(" ", ""))
    if not res["ok"]:
        erreur, deconnecte = _echec_code(request, compte, res, "code_2fa")
        if deconnecte:
            return RedirectResponse("/connexion", status_code=303)
        return templates.TemplateResponse(request, "compte.html", _contexte_compte(request, erreur_2fa=erreur),
                                          status_code=400)
    db.totp_effacer(compte["id"])
    securite.noter("code_2fa", request, f"double authentification de {compte['identifiant']} retirée par le compte")
    return RedirectResponse("/compte?double_auth=retiree#double-auth", status_code=303)


@app.get("/compte", response_class=HTMLResponse)
def page_compte(request: Request, erreur_export: str = ""):
    return templates.TemplateResponse(request, "compte.html", _contexte_compte(request, erreur_export=erreur_export[:200]))


@app.post("/compte", response_class=HTMLResponse)
def changer_mot_de_passe(request: Request, actuel: str = Form(...), nouveau: str = Form(...),
                         confirmation: str = Form(...), retirer_cles: str = Form("")):
    compte = db.compte(moi()["id"])
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    erreur = None
    if limiteur.bloque(ip) or not auth.verifier_compte(compte, actuel):
        limiteur.echec(ip)
        erreur = "Mot de passe actuel incorrect."
        securite.echec("connexion_echec", request, "mot de passe actuel faux (page Compte)")
    else:
        erreur = comptes.verifier_mot_de_passe(nouveau, confirmation, compte["identifiant"])
    if erreur:
        return templates.TemplateResponse(request, "compte.html", _contexte_compte(request, erreur=erreur),
                                          status_code=400)
    # Nouveau mot de passe = nouvelles signatures : les autres appareils sont déconnectés, pas celui-ci
    retirer = retirer_cles == "1"
    comptes.changer_mot_de_passe(compte["id"], nouveau, retirer_cles=retirer)
    securite.noter("mot_de_passe", request, f"changé sur la page Compte ({compte['identifiant']})"
                   + (", empreintes et visages retirés" if retirer else ""), alerte=(
        "Le mot de passe du site vient d'être changé. Si ce n'est pas toi : sur la VM, "
        "docker compose exec web python -m claunote.auth reinitialiser"))
    r = templates.TemplateResponse(request, "compte.html", _contexte_compte(
        request, message="Mot de passe changé. Les autres appareils devront se reconnecter."
                         + (" Empreintes et visages retirés : rajoute les tiens plus haut." if retirer else "")))
    _cookie_session(request, r, compte)
    return r


@app.post("/compte/export")
def exporter_donnees(request: Request, mot_de_passe: str = Form(""), originaux: str = Form("")):
    """Toutes SES données en un zip (formats ouverts, voir export.py) : pour ne jamais être captif. Mot de passe
    retapé (et cadenas pour un admin : préfixe /compte), jamais pendant « Voir en tant que », jamais en cache,
    noté au journal de sécurité avec une notification : un PC resté ouvert ne doit pas vider un compte en silence."""
    if apercu_en_cours():
        return _refus_apercu(request, apercu_en_cours())
    compte = db.compte(moi()["id"])
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    if limiteur.bloque(ip) or not auth.verifier_compte(compte, mot_de_passe):
        limiteur.echec(ip)
        securite.echec("connexion_echec", request, "mot de passe faux (export des données)")
        return RedirectResponse("/tes-donnees?" + urlencode({"erreur_export": "Mot de passe incorrect : rien n'a été exporté."})
                                + "#export", status_code=303)
    donnees = export.collecter(compte["id"])
    avec_originaux = bool(originaux)
    kd = None
    if avec_originaux:
        try:
            kd = KDrive.from_env()
        except (KeyError, OSError):   # stockage pas réglé : l'export part sans les originaux (noté dans LISEZMOI)
            kd = None
    alerte = ("Toutes les données de ton compte viennent d'être téléchargées. Si ce n'est pas toi : change le mot "
              "de passe et déconnecte tes autres appareils.")
    detail = f"par {compte['identifiant']}" + (" (avec les fichiers d'origine)" if avec_originaux else "")
    # Admin : l'alerte de sécurité arrive sur ses appareils. Autre compte : noté au journal, et la notification
    # va sur SES appareils à lui (pas une alerte chez l'admin pour une demande normale)
    securite.noter("export_donnees", request, detail, alerte=alerte if comptes.est_admin(compte) else False)
    if not comptes.est_admin(compte):
        threading.Thread(target=lambda: notifications.envoyer_a_tous(
            "🔒 Tes données ont été téléchargées", alerte, "/compte", "export-donnees", compte_id=compte["id"]),
            daemon=True).start()
    nom = export.nom_dossier(donnees) + ".zip"
    return StreamingResponse(
        export.flux_zip(donnees, kd, avec_originaux, lire_piece=kdrive_seul.contenu_piece),
        media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{nom}"',
            "Cache-Control": "no-store, max-age=0", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"})


@app.get("/reglages/installation", response_class=HTMLResponse)
def reglages_installation(request: Request, message: str = ""):
    return _page_installation(request, None, message=message)


@app.post("/reglages/installation/pronote-rythme")
def reglage_rythme_pronote(request: Request, minutes: int = Form(...)):
    """Temps entre deux relectures de Pronote (chaque compte, en cascade). 30 min au moins."""
    if minutes not in pronote.VERIF_CHOIX:
        raise HTTPException(400, "durée invalide")
    db.etat_ecrire(pronote.CLE_VERIF, str(minutes))
    _noter_reglage(request, f"relecture de Pronote toutes les {minutes} min")
    return RedirectResponse(f"/reglages/installation?message={quote('Relecture de Pronote : toutes les ' + _duree_min(minutes) + '.')}#pronote", status_code=303)


@app.post("/reglages/installation/pannes")
async def reglage_pannes(request: Request):
    """Accès gratuits du suivi des pannes : jeton Cloudflare Radar, compte Bluesky (mot de passe d'application).
    Secret vide = gardé ; « Tout retirer » efface les trois."""
    f = await request.form()
    compte_id = moi()["id"]
    if f.get("effacer") == "1":
        for cle in ("CLOUDFLARE_RADAR_TOKEN", "BLUESKY_IDENTIFIANT", "BLUESKY_MOT_DE_PASSE"):
            await run_in_threadpool(reglages.ecrire, cle, None, compte_id)
        _noter_reglage(request, "suivi des pannes : accès retirés")
        return RedirectResponse(f"/reglages/installation?message={quote('Accès du suivi des pannes retirés.')}#pannes",
                                status_code=303)
    ident = (f.get("bsky_id") or "").strip().lstrip("@")
    if ident and not re.fullmatch(r"[A-Za-z0-9.\-]{3,253}|did:plc:[a-z0-9]{24}", ident):
        raise HTTPException(400, "identifiant Bluesky invalide")
    await run_in_threadpool(reglages.ecrire, "BLUESKY_IDENTIFIANT", ident, compte_id)
    for champ_f, cle in (("radar_jeton", "CLOUDFLARE_RADAR_TOKEN"), ("bsky_mdp", "BLUESKY_MOT_DE_PASSE")):
        saisi = (f.get(champ_f) or "").strip()
        if saisi:
            if len(saisi) > 300 or any(ch.isspace() for ch in saisi):
                raise HTTPException(400, "valeur invalide")
            await run_in_threadpool(reglages.ecrire, cle, saisi, compte_id)
    _noter_reglage(request, "suivi des pannes : accès enregistrés")
    return RedirectResponse(f"/reglages/installation?message={quote('Suivi des pannes enregistré.')}#pannes",
                            status_code=303)


# --- Fonctionnalités du site : l'admin allume ou coupe Actualités, Scolarité, Cours, Notes, Révisions -------------

@app.get("/reglages/fonctionnalites", response_class=HTMLResponse)
def page_fonctionnalites(request: Request, message: str = ""):
    choisies = fonctions.coupees_choisies()
    return templates.TemplateResponse(request, "fonctionnalites.html", {
        "fonctions": fonctions.FONCTIONS, "choisies": choisies, "coupees": fonctions.coupees(),
        "depend_de": fonctions.DEPEND_DE, "message": message})


@app.post("/reglages/fonctionnalites")
async def enregistrer_fonctionnalites(request: Request):
    """Cases cochées = allumées. Rien n'est effacé : couper cache la fonctionnalité partout, rallumer la remet."""
    f = await request.form()
    avant = fonctions.coupees_choisies()
    actives = {x for x in f.getlist("actives") if x in fonctions.FONCTIONS}
    for fonction, dep in fonctions.DEPEND_DE.items():
        if dep not in actives:   # case grisée (pas envoyée) : son choix d'avant est gardé pour quand on rallume
            (actives.discard if fonction in avant else actives.add)(fonction)
    coupe = set(fonctions.enregistrer(actives))
    if coupe != avant:
        noms = lambda xs: ", ".join(fonctions.FONCTIONS[x][0] for x in sorted(xs)) or "aucune"   # noqa: E731
        _noter_reglage(request, f"fonctionnalités coupées : {noms(coupe)}")
    comptes.oublier()
    return RedirectResponse("/reglages/fonctionnalites?message=" + quote("C'est enregistré. Aucune donnée n'a été effacée."),
                            status_code=303)


@app.get("/reglages/telephone", response_class=HTMLResponse)
def page_telephone(request: Request):
    """Ce qui se règle sur le téléphone, au même endroit ; chaque ligne ouvre la page qui existait déjà."""
    return templates.TemplateResponse(request, "telephone.html", {})


# --- Conditions d'utilisation, mentions légales, « Mes données » (pages publiques) -------

@app.get("/conditions", response_class=HTMLResponse)
def page_conditions(request: Request):
    compte = getattr(request.state, "compte", None)
    return templates.TemplateResponse(request, "conditions.html", {
        "version": comptes.CONDITIONS_VERSION, "a_accepter": comptes.doit_accepter(compte), "compte": compte,
        "sans_nav": comptes.doit_accepter(compte) or not compte})


@app.post("/conditions")
def accepter_conditions(request: Request, accepte: str = Form("")):
    compte = getattr(request.state, "compte", None)
    if not compte:
        return RedirectResponse("/connexion", status_code=303)
    if accepte != "1":
        return RedirectResponse("/conditions", status_code=303)
    db.maj_compte(compte["id"], conditions_version=comptes.CONDITIONS_VERSION,
                  conditions_le=dt.datetime.now(dt.timezone.utc))
    comptes.oublier(compte["id"])
    securite.noter("conditions", request, f"« {compte['identifiant']} » accepte la version {comptes.CONDITIONS_VERSION}")
    return RedirectResponse("/", status_code=303)


@app.get("/tes-donnees", response_class=HTMLResponse)
def page_tes_donnees(request: Request, erreur_export: str = ""):
    compte = getattr(request.state, "compte", None)
    return templates.TemplateResponse(request, "tes_donnees.html", {
        "compte": compte, "sans_nav": not compte or comptes.doit_accepter(compte), "droits": comptes.DROITS,
        "version": comptes.CONDITIONS_VERSION, "erreur_export": erreur_export[:200],
        "public_apres_suppression": comptes.PUBLIC_APRES_SUPPRESSION, "copie_kdrive": reglages.stockage() == "les_deux",
        "utilisateur": (compte or {}).get("identifiant", "")})


@app.get("/reglages/apparence", response_class=HTMLResponse)
def page_apparence(request: Request, message: str = ""):
    return templates.TemplateResponse(request, "apparence.html", {
        "ap": apparence.lire(moi()), "modes": apparence.MODES, "styles": apparence.STYLES, "message": message,
        "saisons": apparence.SAISONS, "icones": apparence.ICONES, "saison_du_jour": apparence.saison_du_jour(),
        "permises": [k for k, r in apparence.RUBRIQUES.items() if comptes.peut(moi(), r[2])]})


@app.post("/reglages/navigation")
async def enregistrer_navigation(request: Request):
    """Onglets gardés, leur ordre (position 1 à 4) et la page d'accueil du compte."""
    f = await request.form()
    def position(k):
        try:
            return int(f.get(f"ordre_{k}") or 9)
        except ValueError:
            return 9
    gardes = sorted((k for k in apparence.ORDRE if f.get(f"onglet_{k}")),
                    key=lambda k: (position(k), apparence.ORDRE.index(k)))
    if moi():
        apparence.enregistrer_navigation(moi(), gardes, str(f.get("accueil") or ""))
    return RedirectResponse("/reglages/apparence?message=" + quote("Onglets et page d'accueil enregistrés."),
                            status_code=303)


@app.post("/reglages/apparence")
def enregistrer_apparence(mode: str = Form("auto"), style: str = Form("claunote"), suite: str = Form(""),
                          saison: str | None = Form(None), icone: str | None = Form(None),
                          habillage: str | None = Form(None)):
    if habillage is not None:   # choix unique « Thème » de Réglages → Apparence : Claunote, une saison ou Vigie
        style, saison = ("vigie", None) if habillage == "vigie" else (
            "claunote", "aucune" if habillage == "claunote" else habillage)
    if moi():
        apparence.enregistrer(moi(), mode, style, saison, icone)
    if suite == "/actualites/vigie":
        return RedirectResponse(suite, status_code=303)
    return RedirectResponse("/reglages/apparence?message=" + quote("Apparence enregistrée."), status_code=303)


@app.get("/reglages/profil", response_class=HTMLResponse)
def page_profil(request: Request, message: str = ""):
    compte_id = (moi() or {}).get("id") or 1
    p = profil.lire(compte_id)
    return templates.TemplateResponse(request, "profil.html", {
        "p": p, "message": message, "explications": profil.EXPLICATIONS, "detail": profil.DETAIL,
        "alternance": profil.ALTERNANCE, "fiche_forme": profil.FICHE_FORME, "quiz_nb": profil.QUIZ_NB,
        "cartes_nb": profil.CARTES_NB, "nouvelles_jour": profil.NOUVELLES_JOUR, "longueurs": {k: v[0] for k, v in profil.TEXTES.items()},
        "formation_matieres": profil.formation(compte_id, {**p, "formation": ""}),
        "parcours": profil.parcours(compte_id), "bloc": profil.bloc(compte_id),
        "formations_cursus": cursus.toutes_les_formations()})


@app.post("/reglages/profil")
def enregistrer_profil(formation: str = Form(""), alternance: str = Form(""), entreprise: str = Form(""),
                       objectif: str = Form(""), explications: str = Form("normal"), detail: str = Form("equilibre"),
                       exemples: str = Form(""), difficultes: str = Form(""), libre: str = Form(""),
                       fiche_forme: str = Form("synthese"), quiz_nb: str = Form("10"), cartes_nb: str = Form("20"),
                       nouvelles_jour: str = Form("0")):
    compte_id = (moi() or {}).get("id") or 1
    profil.enregistrer(compte_id, {"formation": formation, "alternance": alternance, "entreprise": entreprise,
                                   "objectif": objectif, "explications": explications, "detail": detail,
                                   "exemples": exemples, "difficultes": difficultes, "libre": libre,
                                   "fiche_forme": fiche_forme, "quiz_nb": quiz_nb, "cartes_nb": cartes_nb,
                                   "nouvelles_jour": nouvelles_jour})
    return RedirectResponse("/reglages/profil?message=" + quote("Profil enregistré : l'IA en tient compte dès maintenant."),
                            status_code=303)


# --- Ma mémoire IA (memoire.py) : ce que l'IA retient de toi, à voir, corriger, effacer ------------------------

def _mon_id() -> int:
    return (moi() or {}).get("id") or 1


@app.get("/reglages/memoire", response_class=HTMLResponse)
def page_memoire(request: Request, message: str = ""):
    compte_id = _mon_id()
    souvenirs = memoire.liste(compte_id)
    par_genre = {g: [s for s in souvenirs if s["genre"] == g] for g in memoire.GENRES}
    return templates.TemplateResponse(request, "memoire.html", {
        "message": message, "reglage": memoire.reglage(compte_id), "par_genre": par_genre, "nb": len(souvenirs),
        "genres": memoire.GENRES, "pluriels": memoire.PLURIELS, "sources": memoire.SOURCES, "texte_max": memoire.TEXTE_MAX,
        "lus": {s["id"] for s in memoire.choisir(souvenirs)}, "bloc": memoire.bloc(compte_id)})


def _retour_memoire(message: str):
    return RedirectResponse("/reglages/memoire?message=" + quote(message), status_code=303)


@app.post("/reglages/memoire/ajouter")
def memoire_ajouter(texte: str = Form(""), genre: str = Form("preference")):
    if not memoire.active(_mon_id()):
        return _retour_memoire("Mémoire coupée : rallume-la pour ajouter quelque chose.")
    ok = memoire.ajouter(_mon_id(), texte[:1000], genre)
    return _retour_memoire("C'est retenu : l'IA en tient compte dès maintenant." if ok else "Rien à retenir.")


@app.post("/reglages/memoire/{souvenir_id}/oublier")
def memoire_oublier(souvenir_id: int):
    memoire.oublier(_mon_id(), souvenir_id)
    return _retour_memoire("Oublié : l'IA ne le lira plus et ne le réapprendra pas.")


@app.post("/reglages/memoire/{souvenir_id}/epingler")
def memoire_epingler(souvenir_id: int, oui: str = Form("1")):
    memoire.epingler(_mon_id(), souvenir_id, oui == "1")
    return _retour_memoire("Épinglé : toujours lu par l'IA." if oui == "1" else "Désépinglé.")


@app.post("/reglages/memoire/activer")
def memoire_activer(active: str = Form("1")):
    memoire.regler(_mon_id(), active=active == "1")
    return _retour_memoire("Mémoire allumée : l'IA apprend de tes révisions." if active == "1"
                           else "Mémoire coupée : l'IA n'apprend plus rien et ne lit plus ce qu'elle sait.")


@app.post("/reglages/memoire/effacer")
def memoire_effacer(confirmer: str = Form("")):
    if confirmer != "oui":
        raise HTTPException(400, "confirmation manquante")
    n = memoire.tout_effacer(_mon_id())
    return _retour_memoire(f"Mémoire effacée ({n} élément{'s' if n > 1 else ''}) : rien d'avant ne sera réappris.")


def _resume_serveur() -> dict:
    """Une ligne pour l'entrée « Serveur » des Réglages : le plus urgent d'abord (panne, disque, pause)."""
    panne = _sans_erreur(bandeau_service)
    pause = _sans_erreur(lambda: db.etat_valeur("analyses_pause") == "oui", False)
    dq = _sans_erreur(disque.etat)
    if panne:
        return {"phrase": panne[0], "badge": "!", "alerte": True}
    if dq and dq["niveau"] in ("attention", "critique"):
        return {"phrase": f"Peu de place : {dq['libre_go']:.1f} Go libres", "badge": "!", "alerte": True}
    if pause:
        return {"phrase": "Analyses en pause", "badge": "pause", "alerte": True}
    libre = f" · {dq['libre_go']:.0f} Go libres" if dq else ""
    return {"phrase": f"Tout tourne{libre}", "badge": 0, "alerte": False}


def _resume_cursus() -> str:
    """« Collège, Lycée général et technologique, BTS · 9 années » (Réglages › Administration)."""
    fs = cursus.lire()["formations"]
    noms = ", ".join(f["nom"] for f in fs[:3]) + ("…" if len(fs) > 3 else "")
    n = sum(len(f["annees"]) for f in fs)
    return f"{noms} · {n} année{'s' if n > 1 else ''}"


@app.get("/reglages", response_class=HTMLResponse)
def page_reglages(request: Request):
    """Point d'entrée unique : « Moi » pour tout le monde, « Administration » pour l'admin, avec l'état de chaque page."""
    moi_ = getattr(request.state, "compte", None) or {}
    admin = comptes.est_admin(moi_)
    ctx = {"abonnes": len(_sans_erreur(db.abonnements, []) or []), "admin": admin,
           "profil_rempli": _sans_erreur(lambda: profil.rempli(profil.lire(moi_.get("id") or 1)), 0),
           "nb_souvenirs": len(_sans_erreur(lambda: memoire.liste(moi_.get("id") or 1), []) or []),
           "memoire_active": _sans_erreur(lambda: memoire.active(moi_.get("id") or 1), True),
           "nb_supprimes": _sans_erreur(supprimes.nombre, 0) or 0}
    if admin:
        ctx.update({
            "nb_comptes": len([k for k in _sans_erreur(db.comptes, []) or [] if not k.get("supprime_le")]),
            "alertes": _sans_erreur(securite.nb_nouvelles_alertes, 0),
            "serveur": _resume_serveur(),
            "nb_maj": _sans_erreur(maj.disponibles, 0) or 0,
            "inst_a_faire": _sans_erreur(installation.a_faire, False),
            "nb_demandes": demandes_ia.nb_en_attente(),
            "cursus_resume": _resume_cursus(),
            "fonctions_coupees": [fonctions.FONCTIONS[x][0] for x in fonctions.FONCTIONS if x in fonctions.coupees()],
        })
    return templates.TemplateResponse(request, "reglages.html", ctx)


@app.get("/notifications", response_class=HTMLResponse)
def page_notifications(request: Request, message: str = ""):
    # Seuls les réglages qui vont avec ses droits : sans « Scolarité », rien sur Pronote
    permis = notifications.reglages_permis(moi())
    p = notifications.preferences()
    return templates.TemplateResponse(request, "notifications.html", {
        "p": p, "appareils": db.abonnements(), "permis": permis,
        "admin": comptes.est_admin(moi()), "pronote_a_moi": permis["pronote"],
        "edt": emploi_du_temps.resume(dt.datetime.now(pronote.PARIS), notifications._heure(p["heure"]),
                                      notifications._avec_edt(p)),
        "recentes": db.notifications_recentes(8), "cle": notifications.cle_publique(),
        "attente": notifications.raison_attente(dt.datetime.now(pronote.PARIS)),
        "worker_a_jour": version.worker_a_jour(etat_service()),
        "message": message, "adresse": adresse_https()})


@app.post("/notifications/abonnement")
async def abonner(request: Request):
    try:
        d = await request.json()
        if not await run_in_threadpool(notifications.adresse_push_sure, d["endpoint"]):
            raise HTTPException(400, "adresse d'abonnement refusée")
        db.enregistrer_abonnement(d["endpoint"], d["keys"]["p256dh"], d["keys"]["auth"],
                                  str(d.get("appareil") or "")[:80])
    except (KeyError, TypeError, ValueError):   # ValueError : corps qui n'est pas du JSON
        raise HTTPException(400, "abonnement incomplet")
    return {"ok": True}


@app.post("/notifications/desabonnement")
async def desabonner(request: Request):
    try:
        endpoint = str((await request.json()).get("endpoint") or "")
    except (AttributeError, ValueError):
        raise HTTPException(400, "abonnement incomplet")
    db.retirer_abonnement(endpoint)
    return {"ok": True}


@app.post("/notifications/retirer")
def retirer_appareil(endpoint: str = Form(...)):
    db.retirer_abonnement(endpoint)
    return RedirectResponse("/notifications", status_code=303)


@app.post("/notifications/test", response_class=HTMLResponse)
def tester_notification():
    if not db.abonnements():
        return "Aucun appareil abonné : active d'abord les notifications sur ton téléphone."
    envoyes, erreurs = notifications.envoyer_a_tous("Claunote", "Les notifications marchent 🎉", "/notifications",
                                                     "test")
    if erreurs and not envoyes:
        return f"Échec de l'envoi : {html.escape(erreurs[0])}. La VM a-t-elle accès à Internet ?"
    return f"Envoyée sur {envoyes} appareil{'s' if envoyes > 1 else ''}."


@app.post("/notifications/test-verrouille", response_class=HTMLResponse)
def tester_ecran_verrouille():
    """Test envoyé par le worker dans 1 min, comme une alerte : on verrouille l'iPhone et on regarde s'il arrive.
    « Envoyer un test » part du site pendant que le téléphone est réveillé : il arrive toujours, ça ne prouve rien
    pour une alerte qui part quand le téléphone dort."""
    if not db.abonnements():
        return "Aucun appareil abonné : active d'abord les notifications sur ton téléphone."
    maintenant = dt.datetime.now(pronote.PARIS)
    db.notifier(f"test-verrouille:{maintenant:%Y%m%d%H%M%S}", "🔒 Test écran verrouillé",
                f"Programmé à {maintenant:%H:%M:%S}, parti une minute plus tard comme une alerte.", "/notifications",
                dans=60)
    return ("Programmé : <strong>verrouille ton téléphone maintenant</strong>. Il part dans 1 min par le même chemin "
            "que les alertes. S'il n'arrive pas avant que tu rallumes l'écran, c'est le téléphone qui le retient (Android : vérifie l'économie de batterie).")


@app.post("/notifications/reglages")
def regler_notifications(heure: str = Form("18:00"), silence_debut: str = Form("22:00"),
                         silence_fin: str = Form("07:30"), rappel: bool = Form(False), pronote_: bool = Form(False,
                         alias="pronote"), revisions: bool = Form(False),
                         actualites_: bool = Form(False, alias="actualites"), edt: bool = Form(False),
                         alertes_nuit: bool = Form(False)):
    for h in (heure, silence_debut, silence_fin):
        try:
            dt.time.fromisoformat(h)
        except ValueError:
            raise HTTPException(400, "heure invalide")
    avant = notifications.preferences()
    permis = notifications.reglages_permis(moi())
    envoye = {"rappel": rappel, "pronote": pronote_, "revisions": revisions, "actualites": actualites_, "edt": edt,
              "alertes_nuit": alertes_nuit}
    # Un réglage caché (pas le droit) garde sa valeur : il revient tel quel si l'admin rend le droit
    notifications.enregistrer_preferences({**avant, "heure": heure, "silence_debut": silence_debut,
                                           "silence_fin": silence_fin,
                                           **{k: v if permis[k] else avant[k] for k, v in envoye.items()}})
    return RedirectResponse("/notifications?message=Réglages+enregistrés", status_code=303)


# --- Récemment supprimés (supprimes.py) : 30 jours pour changer d'avis -------------------

@app.get("/supprimes", response_class=HTMLResponse)
def page_supprimes(request: Request, erreur: str = ""):
    return templates.TemplateResponse(request, "supprimes.html", {
        "elements": supprimes.liste(), "garde": supprimes.GARDE_JOURS, "erreur": erreur[:200]})


@app.post("/supprimes/{sid}/restaurer")
def restaurer_supprime(sid: int):
    try:
        lien = supprimes.restaurer(sid)
    except LookupError:
        return RedirectResponse("/supprimes?" + urlencode({"erreur": "Déjà restauré, ou plus gardé."}), status_code=303)
    except supprimes.RestaurationImpossible as e:
        return RedirectResponse("/supprimes?" + urlencode({"erreur": f"Impossible de le remettre : {e}."}),
                                status_code=303)
    return _fait(RedirectResponse(lien, status_code=303), "Restauré : tout est revenu")


@app.post("/supprimes/{sid}/effacer")
def effacer_supprime(sid: int):
    if not supprimes.effacer(sid):
        raise HTTPException(404)
    return _fait(RedirectResponse("/supprimes", status_code=303), "Supprimé pour de bon")
