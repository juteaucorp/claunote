"""Accès : connexion, cadenas admin, clés d'accès, appareils, invitations, raccourcis iOS.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import base64
import datetime as dt
import hmac
import httpx
import json
import os
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode
from fastapi import Body, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FichierRecu
from claunote import apercu, appareils, auth, cles, comptes, db, journee, raccourci, reglages, securite, turnstile, verrou
from claunote.jsonrapide import ReponseJSON as JSONResponse

from claunote.main import (EXTRAIT_MAX, GROS_FICHIER, _appareil_valable, _cle_sessions, _contexte_compte, _cookie_session, _echec_code, _envoyer_inbox, _https, _moi, _origine, _page_verrou, _refus_verrou, _retour_comptes, _suite_sure, adresse_https, apercu_en_cours, app, matiere_lisible, moi, templates)


def _longueur_annoncee(request: Request) -> int:
    """Content-Length annoncé (0 s'il manque ; illisible : compté comme énorme, pas une erreur 500)."""
    try:
        return max(0, int(request.headers.get("content-length") or 0))
    except ValueError:
        return 1 << 62


class CorpsTropGros(HTTPException):
    def __init__(self, texte: str):
        super().__init__(413, texte)


def borner_corps(request: Request, maximum: int, texte: str):
    """Le corps de CETTE requête ne sera pas lu au-delà de `maximum` octets, même sans Content-Length (envoi
    « chunked ») : request.form() et request.body() lèvent alors une erreur 413 au lieu de tout écrire sur le disque."""
    recevoir, lu = request._receive, 0

    async def borne():
        nonlocal lu
        message = await recevoir()
        if message.get("type") == "http.request":
            lu += len(message.get("body") or b"")
            if lu > maximum:
                raise CorpsTropGros(texte)
        return message
    request._receive = borne


def _face_id(request: Request) -> bool:
    """Bouton Face ID sur la page de connexion : adresse compatible et au moins un appareil ajouté."""
    try:
        return not cles.possible(request.headers.get("host", ""), _https(request)) and bool(db.cles_acces())
    except Exception:
        return False


@app.get("/connexion", response_class=HTMLResponse)
def page_connexion(request: Request, suite: str = "/"):
    return templates.TemplateResponse(request, "connexion.html", {"suite": _suite_sure(suite), "sans_nav": True,
                                                                  "face_id": _face_id(request)})


@app.post("/connexion", response_class=HTMLResponse)
def connexion(request: Request, utilisateur: str = Form(...), mot_de_passe: str = Form(...), suite: str = Form("/"),
              captcha: str = Form("", alias=turnstile.CHAMP)):
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    attente = limiteur.bloque(ip) or _verrou_internet(request)
    refus_robot = None if attente else _captcha(request, captcha, "connexion")
    cible = "compte:" + utilisateur
    if refus_robot:
        return _page_connexion(request, suite, refus_robot, 403)
    compte = db.compte_par_identifiant(utilisateur) if not attente else None
    ok = not attente and auth.verifier_compte(compte, mot_de_passe)   # toujours un scrypt : même durée
    if ok and not comptes.utilisable(compte):
        securite.echec("connexion_echec", request, f"compte désactivé « {utilisateur.strip()[:40]} »")
        return _page_connexion(request, suite, "Ce compte est désactivé : vois avec l'admin.", 403)
    refus = _refus_internet(request, compte if ok else None, mot_de_passe)
    if refus:
        return _page_connexion(request, suite, refus, 403)
    if not ok:
        if not attente:
            limiteur.echec(ip, cible)
            securite.echec("connexion_echec", request, f"identifiant « {utilisateur.strip()[:40]} »", cible=cible)
        attente = attente or limiteur.bloque(ip)
        erreur = (f"Trop d'essais : réessaie dans {attente // 60 + 1} min." if attente
                  else "Identifiant ou mot de passe incorrect.")
        return _page_connexion(request, suite, erreur, 401)
    limiteur.reussite(ip, cible)   # seulement les échecs sur CE compte (pas ceux tapés pour un autre)
    if verrou.a_la_connexion(compte):   # double authentification : le code avant la session
        return _vers_code(request, compte, _suite_sure(suite))
    securite.reussite(request, f"mot de passe ({compte['identifiant']})", cible=cible)
    r = RedirectResponse(_suite_sure(suite), status_code=303)
    _cookie_session(request, r, compte)
    return r


# --- Connexion, 2e temps : code de l'appli 2FA (verrou.py) -----------------------------------

def _vers_code(request: Request, compte: dict, suite: str) -> Response:
    """Mot de passe accepté (tapé, ou choisi avec le lien de l'admin) : pas de session avant le code."""
    r = RedirectResponse("/connexion/code?" + urlencode({"suite": suite}), status_code=303)
    r.set_cookie(verrou.COOKIE_ATTENTE, auth.creer_attente(_cle_sessions(request.app), db.compte(compte["id"]) or compte,
                                                          verrou.ATTENTE),
                 max_age=verrou.ATTENTE, httponly=True, samesite="lax", secure=_https(request), path="/connexion")
    return r


def _en_attente(request: Request) -> dict | None:
    """Le compte dont le mot de passe vient d'être accepté (cookie de 5 min), encore utilisable."""
    compte = auth.lire_attente(_cle_sessions(request.app), request.cookies.get(verrou.COOKIE_ATTENTE), db.compte)
    return compte if compte and comptes.utilisable(compte) else None


def _page_code_connexion(request: Request, compte: dict, suite: str, statut: int = 200, erreur: str | None = None):
    actif = verrou.actif(compte["id"])
    plus: dict = {}
    if not actif:   # code exigé mais pas encore configuré : le QR code tout de suite (verrou.preparer le fige au 1er code)
        secret = verrou.secret_a_confirmer(compte["id"]) or verrou.preparer(compte["id"])
        if secret:
            plus = {"totp_secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                    "totp_qr": verrou.qr_svg(verrou.lien(secret, compte["identifiant"]))}
    r = templates.TemplateResponse(request, "verrou.html", {
        "suite": suite, "connexion": True, "sans_nav": True, "face_id": False, "a_un_code": actif,
        "bloque": verrou.bloque(compte["id"]) if actif else 0, "identifiant": compte["identifiant"], "erreur": erreur,
        **plus}, status_code=statut)
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/connexion/code", response_class=HTMLResponse)
def page_code_connexion(request: Request, suite: str = "/"):
    compte = _en_attente(request)
    if not compte:
        return RedirectResponse("/connexion?" + urlencode({"suite": _suite_sure(suite)}), status_code=303)
    try:
        return _page_code_connexion(request, compte, _suite_sure(suite))
    except reglages.CleIndisponible:
        # Clé de chiffrement absente : impossible de garder un code. Ne pas enfermer le compte dehors.
        securite.noter("code_2fa", request, f"{compte['identifiant']} : code 2FA impossible (clé de chiffrement absente)",
                       alerte="Connexion sans code 2FA : la clé de chiffrement /secrets/claunote.key est absente.")
        return _connexion_finie(request, compte, _suite_sure(suite), "mot de passe, code 2FA impossible")


def _connexion_finie(request: Request, compte: dict, suite: str, comment: str, json_: bool = False) -> Response:
    securite.reussite(request, f"{comment} ({compte['identifiant']})", cible="compte:" + compte["identifiant"])
    r = JSONResponse({"suite": suite}) if json_ else RedirectResponse(suite, status_code=303)
    _cookie_session(request, r, compte)
    r.delete_cookie(verrou.COOKIE_ATTENTE, path="/connexion")
    return r


@app.post("/connexion/code")
async def code_connexion(request: Request):
    form = await request.form()
    suite = _suite_sure(str(form.get("suite") or "/"))
    code = str(form.get("totp") or form.get("code") or "").strip().replace(" ", "")
    json_ = "application/json" in (request.headers.get("accept") or "")
    compte = _en_attente(request)

    def refus(erreur: str, statut: int = 400, **plus):
        if json_:
            return JSONResponse({"erreur": erreur, "bloque": plus.get("bloque", 0), **(
                {"suite": plus["vers"]} if plus.get("vers") else {})}, status_code=statut)
        if plus.get("vers") or not compte:
            return RedirectResponse(plus.get("vers") or "/connexion", status_code=303)
        return _page_code_connexion(request, compte, suite, statut, erreur)

    if not compte:
        return refus("Trop long : reconnecte-toi avec ton mot de passe.", 401,
                     vers="/connexion?" + urlencode({"suite": suite}))
    limiteur, ip = request.app.state.limiteur, appareils.ip_client(request)
    cible = "2fa:" + compte["identifiant"]
    attente = limiteur.bloque(ip) or _verrou_internet(request)
    if attente:
        return refus(f"Trop d'essais : réessaie dans {attente // 60 + 1} min.", 429, bloque=attente)
    try:
        if not verrou.actif(compte["id"]):   # 1re fois : le code confirme le QR code qui vient d'être scanné
            if not await run_in_threadpool(verrou.confirmer, compte["id"], code):
                limiteur.echec(ip, cible)
                securite.echec("code_2fa_echec", request, f"{compte['identifiant']} : 1er code refusé", cible=cible)
                return refus("Code refusé : tape le code à 6 chiffres affiché par l'appli (l'heure du téléphone doit être juste).")
            securite.noter("code_2fa", request, f"double authentification de {compte['identifiant']} configurée à la connexion",
                           alerte=f"Double authentification de {compte['identifiant']} configurée à la connexion. "
                                  "Si ce n'est pas toi : réinitialise-la (Comptes ou VM).")
            return _connexion_finie(request, compte, suite, "mot de passe + code 2FA configuré", json_)
    except reglages.CleIndisponible:
        return _connexion_finie(request, compte, suite, "mot de passe, code 2FA impossible", json_)
    res = await run_in_threadpool(verrou.verifier, compte["id"], code)
    if res["ok"]:
        limiteur.reussite(ip, cible)
        return _connexion_finie(request, compte, suite, "mot de passe + code 2FA", json_)
    if res["tente"]:
        limiteur.echec(ip, cible)
    erreur, deconnecte = _echec_code(request, compte, res, "code_2fa")
    return refus(erreur, bloque=res["bloque"], vers="/connexion" if deconnecte else None)


def _page_connexion(request: Request, suite: str, erreur: str, statut: int) -> HTMLResponse:
    return templates.TemplateResponse(request, "connexion.html", {"suite": _suite_sure(suite), "erreur": erreur,
                                                                   "sans_nav": True, "face_id": _face_id(request)},
                                      status_code=statut)


def _captcha(request: Request, jeton: str, action: str) -> str | None:
    """Captcha Turnstile (par Internet, clés saisies) : None si passé, sinon le message ; jamais par le VPN."""
    refus = turnstile.verifier(request, jeton, action)
    if refus:
        securite.noter("captcha", request, f"{action} : {refus}")
    return refus


def _verrou_internet(request: Request) -> int:
    """Secondes de fermeture des connexions par Internet (trop d'échecs) ; jamais par le VPN."""
    return securite.verrouille() if appareils.par_tunnel(request.headers) else 0


def _refus_internet(request: Request, compte: dict | None = None, mot_de_passe: str = "") -> str | None:
    """Par Internet, le mot de passe par défaut ne suffit pas : n'importe qui le connaît (quel que soit le compte)."""
    if appareils.par_tunnel(request.headers) and compte and (
            compte.get("mdp_defaut") or hmac.compare_digest(mot_de_passe.encode(), auth.DEFAUT_MOT_DE_PASSE.encode())):
        securite.noter("mot_de_passe_defaut", request, "connexion refusée", alerte=(
            "Connexion par Internet refusée : le mot de passe est encore admin / claunote. "
            "Change-le par le VPN (Réglages → Compte)."))
        return ("Par Internet, le mot de passe par défaut est refusé. Change-le d'abord par le VPN "
                "(Réglages → Compte).")
    return None


# --- Appareils approuvés pour l'accès par Internet (Cloudflare Tunnel) -------

@app.get("/appareil", response_class=HTMLResponse)
def page_appareil(request: Request, suite: str = "/"):
    return templates.TemplateResponse(request, "appareil.html", {"suite": _suite_sure(suite), "sans_nav": True})


@app.post("/appareil", response_class=HTMLResponse)
def approuver_appareil(request: Request, code: str = Form(...), nom: str = Form("Appareil"), suite: str = Form("/"),
                       captcha: str = Form("", alias=turnstile.CHAMP)):
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    attente = limiteur.bloque(ip) or _verrou_internet(request)
    refus_robot = None if attente else _captcha(request, captcha, "appareil")
    if refus_robot:
        return templates.TemplateResponse(request, "appareil.html", {"suite": _suite_sure(suite), "sans_nav": True,
                                                                     "erreur": refus_robot, "nom": nom}, status_code=403)
    valeur = None if attente else appareils.utiliser_code(code, nom)
    if not valeur:
        if not attente:
            limiteur.echec(ip)
            securite.echec("code_echec", request, f"nom donné « {nom.strip()[:60]} »")
        attente = attente or limiteur.bloque(ip)
        erreur = (f"Trop d'essais : réessaie dans {attente // 60 + 1} min." if attente
                  else "Code inconnu ou expiré : crée-en un nouveau (Réglages → Compte).")
        return templates.TemplateResponse(request, "appareil.html", {"suite": _suite_sure(suite), "sans_nav": True,
                                                                     "erreur": erreur, "nom": nom}, status_code=403)
    _noter_appareil_ajoute(request, appareils.reconnu(valeur))
    r = RedirectResponse(_suite_sure(suite), status_code=303)
    r.set_cookie(appareils.COOKIE, valeur, max_age=appareils.DUREE, httponly=True, samesite="lax", secure=True)
    return r


def _noter_appareil_ajoute(request: Request, a: dict | None, comment: str = "code d'appareil"):
    """Nouvel appareil par Internet : journal et alerte aux admins, avec le compte auquel il est relié."""
    if not a:
        return
    k = comptes.trouver(a["compte_id"]) or {}
    qui = f"@{k.get('identifiant', '?')}"
    securite.noter("appareil_ajoute", request, f"« {a['nom']} » relié à {qui} ({comment})", alerte=(
        f"« {a['nom']} » ({qui}) peut maintenant ouvrir le site par Internet. Si ce n'est pas prévu : "
        "Réglages → Comptes → Appareils → Retirer."))


@app.post("/appareils/code", response_class=HTMLResponse)
def creer_code_appareil(request: Request):
    """Chacun ajoute lui-même un appareil à SON compte (déjà connecté, depuis un appareil approuvé ou le VPN).
    Un invité : un seul en plus de son appareil par défaut."""
    admin = comptes.est_admin(moi())
    pris = appareils.perso(moi()["id"])
    if not admin and len(pris) >= appareils.PERSO_MAX:
        return templates.TemplateResponse(request, "compte.html", _contexte_compte(
            request, erreur_appareil=f"Ton emplacement libre est pris par « {pris[0]['nom']} » : retire-le d'abord."),
            status_code=400)
    securite.noter("code_cree", request, f"code valable 15 min pour @{moi()['identifiant']}")
    return templates.TemplateResponse(request, "compte.html", _contexte_compte(
        request, code_appareil=appareils.nouveau_code(moi()["id"], limite=not admin)))


@app.post("/appareils/{ident}/retirer")
def retirer_appareil(request: Request, ident: str, suite: str = Form("")):
    """Son propre appareil ; l'admin, ceux de tout le monde (page Comptes)."""
    a = next((a for a in appareils.liste() if a["id"] == ident), None)
    admin = comptes.est_admin(moi())
    if not a or (a["compte_id"] != moi()["id"] and not admin):
        raise HTTPException(404, "appareil inconnu")
    if not admin and appareils.par_defaut(a):
        raise HTTPException(403, "appareil par défaut : seul l'admin peut le retirer")
    if a["compte_id"] != moi()["id"] and verrou.ACTIF and not request.state.verrou_restant:
        return _refus_verrou(request, moi())   # l'appareil d'un autre : de l'administration, donc sous cadenas
    appareils.retirer(ident)
    k = comptes.trouver(a["compte_id"]) or {}
    securite.noter("appareil_retire", request, f"« {a['nom']} » de @{k.get('identifiant', '?')}")
    if suite == "comptes" and comptes.est_admin(moi()):
        return _retour_comptes(f"« {a['nom']} » ne peut plus ouvrir le site par Internet.", a["compte_id"])
    return RedirectResponse("/compte#appareils", status_code=303)


# --- Face ID / Touch ID (clés d'accès, voir cles.py) ---------------------------

COOKIE_DEFI = "claunote_defi"


def _reponse_options(jeton: str, options: str) -> Response:
    r = Response(options, media_type="application/json")
    r.set_cookie(COOKIE_DEFI, jeton, max_age=cles.DUREE_DEFI, httponly=True, samesite="strict")
    return r


@app.post("/cles/inscription/options")
def cles_inscription_options(request: Request, mot_de_passe: str = Body("", embed=True)):
    """Mot de passe retapé : une clé ouvre le compte pour longtemps et sans code 2FA, une session laissée ouverte ne
    doit pas suffire à en ajouter une."""
    host = request.headers.get("host", "")
    if cles.possible(host, _https(request)):
        raise HTTPException(400, "La connexion par empreinte ou visage demande un nom de site en HTTPS (voir Réglages → Compte)")
    compte = db.compte(moi()["id"])
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    if limiteur.bloque(ip) or not auth.verifier_compte(compte, mot_de_passe):
        limiteur.echec(ip)
        securite.echec("connexion_echec", request, "mot de passe faux (ajout d'une empreinte ou d'un visage)")
        return JSONResponse({"erreur": "Mot de passe incorrect."}, status_code=403)
    return _reponse_options(*cles.options_inscription(host, compte["identifiant"],
                                                      [k["id"] for k in db.cles_du_compte(compte["id"])], compte["id"]))


@app.post("/cles/inscription")
async def cles_inscription(request: Request):
    corps = cles.lire(await request.body())
    try:
        cle = cles.verifier_inscription(request.cookies.get(COOKIE_DEFI), cles.reponse(corps),
                                        request.headers.get("host", ""), _origine(request), moi()["id"])
    except cles.CleRefusee as e:
        return JSONResponse({"erreur": str(e)}, status_code=400)
    nom = str(corps.get("nom") or "Appareil").strip()[:60]
    db.ajouter_cle(cle, nom)
    securite.noter("cle_ajoutee", request, f"« {nom} »", alerte=(
        f"Clé de connexion (empreinte ou visage) « {nom} » ajoutée : elle permet de se connecter sans mot de passe. "
        "Si ce n'est pas toi : Réglages → Compte → Supprimer."))
    return {"ok": True}


@app.post("/cles/{cle_id}/supprimer")
def cles_supprimer(request: Request, cle_id: str):
    db.supprimer_cle(cle_id, moi()["id"])
    securite.noter("cle_supprimee", request, f"clé {cle_id[:12]}…")
    return RedirectResponse("/compte#cles", status_code=303)


@app.post("/cles/connexion/options")
def cles_connexion_options(request: Request):
    host = request.headers.get("host", "")
    if cles.possible(host, _https(request)):
        raise HTTPException(400, "Connexion par empreinte ou visage indisponible à cette adresse")
    return _reponse_options(*cles.options_connexion(host))


@app.post("/cles/connexion")
async def cles_connexion(request: Request):
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    if limiteur.bloque(ip) or _verrou_internet(request):
        return JSONResponse({"erreur": "Trop d'essais : réessaie dans quelques minutes."}, status_code=429)
    corps = cles.lire(await request.body())
    try:
        reponse = cles.reponse(corps)
        cle = db.cle_acces(cles.identifiant(reponse))
        if cle is None:
            raise cles.CleRefusee("clé inconnue : ajoute cet appareil depuis Réglages → Compte")
        compteur = cles.verifier_connexion(request.cookies.get(COOKIE_DEFI), reponse, cle,
                                           request.headers.get("host", ""), _origine(request))
        compte = db.compte(cle.get("compte_id") or 1)
        if not comptes.utilisable(compte):
            raise cles.CleRefusee("ce compte est désactivé : vois avec l'admin")
    except cles.CleRefusee as e:
        limiteur.echec(ip)
        securite.echec("faceid_echec", request, str(e)[:200])
        return JSONResponse({"erreur": str(e)}, status_code=400)
    db.cle_utilisee(cle["id"], compteur)
    securite.reussite(request, f"Empreinte ou visage « {cle.get('nom') or 'clé'} »")
    r = JSONResponse({"suite": _suite_sure(str(corps.get("suite") or "/"))})
    _cookie_session(request, r, compte)
    r.delete_cookie(COOKIE_DEFI)
    return r


# --- Écran du code admin (verrou.py) ------------------------------------------------

def _cookie_verrou(request: Request, r: Response, jeton: str):
    r.set_cookie(verrou.COOKIE, jeton, httponly=True, samesite="strict", secure=_https(request), path="/")


@app.get("/verrou", response_class=HTMLResponse)
def page_verrou(request: Request, suite: str = "/reglages"):
    compte = moi()
    if not comptes.est_admin(compte) or apercu_en_cours():
        return RedirectResponse("/", status_code=303)
    return _page_verrou(request, compte, _suite_sure(suite))


@app.post("/verrou/fermer")
def verrou_fermer(request: Request, suite: str = Form("/")):
    """Clic sur le cadenas ouvert : refermé tout de suite."""
    verrou.fermer(request.cookies.get(verrou.COOKIE))
    if request.headers.get("HX-Request") or "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ferme": True})
    return RedirectResponse(_suite_sure(suite), status_code=303)


@app.post("/verrou/code")
async def verrou_code(request: Request):
    compte = moi()
    if not comptes.est_admin(compte):
        raise HTTPException(403, "Réservé à l'admin.")
    form = await request.form()
    suite = _suite_sure(str(form.get("suite") or "/reglages"))
    json_ = "application/json" in (request.headers.get("accept") or "")
    res = await run_in_threadpool(verrou.verifier, compte["id"], str(form.get("totp") or form.get("code") or "").strip())
    if res["ok"]:
        r = JSONResponse({"suite": suite}) if json_ else RedirectResponse(suite, status_code=303)
        _cookie_verrou(request, r, verrou.ouvrir(compte["id"], request.cookies.get(verrou.COOKIE)))
        return r
    erreur, deconnecte = _echec_code(request, compte, res, "code_admin")
    if deconnecte:
        suite = "/connexion"
    if json_:
        return JSONResponse({"erreur": erreur, "bloque": res["bloque"], "restant": res["restant"],
                             **({"suite": suite} if deconnecte else {})}, status_code=400)
    return _page_verrou(request, compte, suite, statut=400, erreur=erreur)   # repli sans JavaScript


@app.post("/verrou/cle/options")
def verrou_cle_options(request: Request):
    compte = moi()
    host = request.headers.get("host", "")
    if not comptes.est_admin(compte) or cles.possible(host, _https(request)):
        raise HTTPException(400, "Connexion par empreinte ou visage indisponible ici")
    ids = [k["id"] for k in db.cles_du_compte(compte["id"])]
    if not ids:
        raise HTTPException(400, "Aucun appareil avec empreinte ou visage sur ce compte")
    return _reponse_options(*cles.options_connexion(host, ids))


@app.post("/verrou/cle")
async def verrou_cle(request: Request):
    compte = moi()
    if not comptes.est_admin(compte):
        raise HTTPException(403, "Réservé à l'admin.")
    corps = cles.lire(await request.body())
    try:
        reponse = cles.reponse(corps)
        cle = db.cle_acces(cles.identifiant(reponse))
        if cle is None or cle.get("compte_id") != compte["id"]:
            raise cles.CleRefusee("cet appareil n'est pas une clé de connexion de ton compte")
        compteur = cles.verifier_connexion(request.cookies.get(COOKIE_DEFI), reponse, cle,
                                           request.headers.get("host", ""), _origine(request))
    except cles.CleRefusee as e:
        securite.echec("code_admin_echec", request, f"{compte['identifiant']} : empreinte/visage refusé ({str(e)[:150]})")
        return JSONResponse({"erreur": str(e)}, status_code=400)
    db.cle_utilisee(cle["id"], compteur)
    r = JSONResponse({"suite": _suite_sure(str(corps.get("suite") or "/reglages"))})
    _cookie_verrou(request, r, verrou.ouvrir(compte["id"], request.cookies.get(verrou.COOKIE)))
    r.delete_cookie(COOKIE_DEFI)
    return r


# --- Invitation : créer son compte avec le jeton de l'admin (page publique) ---------------

def _page_invitation(request: Request, jeton: str = "", statut: int = 200, **plus):
    inv = comptes.invitation(jeton) if jeton else None
    cible = db.compte(inv["compte_id"]) if inv and inv.get("compte_id") else None
    return templates.TemplateResponse(request, "invitation.html", {
        "jeton": comptes.normaliser_jeton(jeton) if inv else "", "inv": inv, "cible": cible, "sans_nav": True,
        "mdp_min": comptes.MDP_MIN, "version": comptes.CONDITIONS_VERSION,
        "par_internet": appareils.par_tunnel(request.headers) and appareils.actif() and not _appareil_valable(request),
        **plus}, status_code=statut)


@app.get("/invitation", response_class=HTMLResponse)
def page_invitation(request: Request, jeton: str = ""):
    erreur = "Jeton inconnu, déjà utilisé ou expiré : demande-en un nouveau à l'admin." \
        if jeton and not comptes.invitation(jeton) else None
    return _page_invitation(request, jeton, erreur=erreur)


@app.post("/invitation", response_class=HTMLResponse)
def utiliser_invitation(request: Request, jeton: str = Form(...), identifiant: str = Form(""), nom: str = Form(""),
                        mot_de_passe: str = Form(""), confirmation: str = Form(""), accepte: str = Form(""),
                        captcha: str = Form("", alias=turnstile.CHAMP)):
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    attente = limiteur.bloque(ip) or _verrou_internet(request)
    if attente:
        return _page_invitation(request, "", 429, erreur=f"Trop d'essais : réessaie dans {attente // 60 + 1} min.")
    refus_robot = _captcha(request, captcha, "invitation")
    if refus_robot:   # le jeton reste dans la page : la personne n'a qu'à réessayer
        jeton_ok = jeton if comptes.invitation(jeton) else ""
        return _page_invitation(request, jeton_ok, 403, erreur=refus_robot, identifiant=identifiant, nom=nom)
    inv = comptes.invitation(jeton)
    if not inv:
        limiteur.echec(ip, "invitation")
        securite.echec("invitation_echec", request, "jeton inconnu ou expiré", cible="invitation")
        return _page_invitation(request, "", 403, erreur="Jeton inconnu, déjà utilisé ou expiré : demande-en un "
                                                         "nouveau à l'admin.")
    sans_appareil = (appareils.par_tunnel(request.headers) and appareils.actif()
                     and not _appareil_valable(request))
    if inv["genre"] == "mot_de_passe" and sans_appareil:
        return _page_invitation(request, "", 403, erreur="Par Internet, ce lien s'ouvre depuis un appareil déjà approuvé. "
                                                         "Nouvel appareil : demande un code d'appareil à l'admin.")
    if inv["genre"] == "mot_de_passe":
        cible = db.compte(inv["compte_id"])
        erreur = comptes.verifier_mot_de_passe(mot_de_passe, confirmation, (cible or {}).get("identifiant", ""))
        if erreur:
            return _page_invitation(request, jeton, 400, erreur=erreur)
        if not comptes.utiliser_lien_mot_de_passe(inv, mot_de_passe):
            return _page_invitation(request, "", 403, erreur="Ce lien vient d'être utilisé ou a expiré.")
        securite.noter("mot_de_passe", request, f"nouveau mot de passe de « {cible['identifiant']} » (lien de l'admin)")
        if verrou.a_la_connexion(cible):   # le lien remplace le mot de passe, pas le téléphone
            return _vers_code(request, cible, "/")
        r = RedirectResponse("/", status_code=303)
        _cookie_session(request, r, cible)
        return r
    identifiant = identifiant.strip().lower()
    erreur = (comptes.verifier_identifiant(identifiant)
              or comptes.verifier_mot_de_passe(mot_de_passe, confirmation, identifiant)
              or (None if accepte == "1" else "Il faut lire et accepter les conditions d'utilisation pour créer ton compte."))
    if erreur:
        return _page_invitation(request, jeton, 400, erreur=erreur, identifiant=identifiant, nom=nom)
    compte_id = comptes.utiliser_invitation(inv, identifiant, mot_de_passe, nom)
    if not compte_id:
        return _page_invitation(request, "", 409, erreur="Ce jeton vient d'être utilisé, ou l'identifiant est pris.")
    limiteur.reussite(ip, "invitation")
    securite.noter("compte_cree", request, f"« {identifiant} » ({comptes.ROLES.get(inv['role'])}), conditions "
                   f"{comptes.CONDITIONS_VERSION} acceptées", alerte=f"Nouveau compte « {identifiant} » créé avec "
                   "une invitation. Si ce n'est pas prévu : Réglages → Comptes → Supprimer.")
    r = RedirectResponse("/", status_code=303)
    _cookie_session(request, r, db.compte(compte_id))
    if sans_appareil:   # par Internet : le lien approuve aussi cet appareil, relié au nouveau compte
        valeur = appareils.approuver_par_invitation(inv.get("appareil") or f"Appareil de {identifiant}", compte_id)
        _noter_appareil_ajoute(request, appareils.reconnu(valeur), "lien d'invitation")
        r.set_cookie(appareils.COOKIE, valeur, max_age=appareils.DUREE, httponly=True, samesite="lax", secure=True)
    return r


@app.post("/deconnexion")
def deconnexion():
    r = RedirectResponse("/connexion", status_code=303)
    r.delete_cookie(auth.COOKIE)
    r.delete_cookie(apercu.COOKIE)
    return r


# --- Scanner avec Apple : raccourci iOS « Envoyer à Claunote » (raccourci.py) ---------------

SCAN_MAX = 200 * 1024 * 1024    # un scan de 200 Mo : déjà des centaines de pages


@app.get("/raccourci", response_class=HTMLResponse)
def page_raccourci(request: Request):
    return templates.TemplateResponse(request, "raccourci.html", _contexte_raccourci(request))


def _contexte_raccourci(request: Request, jeton: str | None = None) -> dict:
    return {"racc": raccourci.etat(moi()["id"]), "a_refaire": raccourci.a_refaire(moi()["id"]), "jeton": jeton, "nom": raccourci.NOM, "origine": _origine(request),
            "adresse": _origine(request) + "/raccourci/envoi", "par_internet": appareils.par_tunnel(request.headers)}


@app.post("/raccourci/jeton", response_class=HTMLResponse)
def raccourci_jeton(request: Request):
    """Nouveau jeton pour le raccourci (l'ancien ne marche plus) : montré une seule fois."""
    jeton = raccourci.creer(moi()["id"])
    securite.noter("raccourci_cree", request, f"compte {moi()['identifiant']}", alerte=(
        f"Jeton du raccourci iOS « {raccourci.NOM} » créé pour {moi()['identifiant']}. "
        "Si ce n'est pas toi : Réglages → Téléphone → Scanner avec Apple → « Retirer »."))
    return templates.TemplateResponse(request, "raccourci.html", _contexte_raccourci(request, jeton))


@app.post("/raccourci/retirer")
def raccourci_retirer(request: Request):
    raccourci.retirer(moi()["id"])
    securite.noter("raccourci_retire", request, f"compte {moi()['identifiant']}")
    return RedirectResponse("/raccourci", status_code=303)


def _refus_raccourci(request: Request, texte: str, statut: int, detail: str = "") -> Response:
    if detail:
        request.app.state.limiteur.echec(appareils.ip_client(request), "raccourci")
        securite.echec("raccourci_echec", request, detail, cible="raccourci")
    return Response(texte, status_code=statut, media_type="text/plain; charset=utf-8")


@app.post("/raccourci/envoi")
async def raccourci_envoi(request: Request, nom: str = ""):
    """Reçoit un scan du raccourci iOS : corps brut (« Fichier ») ou formulaire (un ou plusieurs fichiers).

    Réponse en texte court : le raccourci l'affiche tel quel (« Afficher le résultat »)."""
    ip = appareils.ip_client(request)
    if request.app.state.limiteur.bloque(ip) or _verrou_internet(request):
        return _refus_raccourci(request, "Trop d'essais refusés : réessaie plus tard.", 429)
    jeton = raccourci.lire_entete(request.headers.get("authorization"))
    compte_id = await run_in_threadpool(raccourci.verifier, jeton) if jeton else None
    compte = comptes.trouver(compte_id) if compte_id else None
    if not compte or not comptes.utilisable(compte):
        return _refus_raccourci(request, "Jeton du raccourci refusé : recrée-le dans Claunote (Déposer → "
                                         "scanner depuis Notes).", 401,
                                "jeton absent" if not jeton else f"jeton refusé ({jeton[:4]}…)")
    if not comptes.peut(compte, "deposer"):
        return _refus_raccourci(request, "Ton compte n'a pas le droit « Déposer ».", 403)
    if _longueur_annoncee(request) > SCAN_MAX:
        return _refus_raccourci(request, "Fichier trop gros (200 Mo au plus).", 413)
    fichiers: list[FichierRecu] = []
    if (request.headers.get("content-type") or "").lower().startswith("multipart/form-data"):
        borner_corps(request, SCAN_MAX + 1024 * 1024, "Fichier trop gros (200 Mo au plus).")
        formulaire = await request.form(max_files=100)
        fichiers = [f for _, f in formulaire.multi_items() if isinstance(f, FichierRecu)]
    else:   # « Corps de la requête : Fichier » : le fichier lui-même
        tampon = tempfile.SpooledTemporaryFile(max_size=GROS_FICHIER)
        taille = 0
        async for morceau in request.stream():
            taille += len(morceau)
            if taille > SCAN_MAX:
                return _refus_raccourci(request, "Fichier trop gros (200 Mo au plus).", 413)
            tampon.write(morceau)
        tampon.seek(0)
        if taille:
            fichiers = [UploadFile(tampon, size=taille, filename=nom)]
    maintenant = dt.datetime.now()
    for f in fichiers:   # nom absent (corps brut) ou sans extension : d'après le type du fichier
        f.filename = raccourci.nom_du_scan(PurePosixPath((f.filename or nom).replace("\\", "/")).name,
                                          f.content_type if f.headers else request.headers.get("content-type"),
                                          maintenant)
    if not fichiers:
        return _refus_raccourci(request, "Rien reçu : partage un scan ou une photo vers le raccourci.", 400)

    def deposer_pour_le_compte():
        jeton_moi = _moi.set(compte)
        try:
            with comptes.pour(compte["id"]):
                envoyes, ignores = _envoyer_inbox(fichiers, "", "", compte["id"])
                raccourci.noter_usage(compte["id"], len(envoyes))
                return envoyes, ignores
        finally:
            _moi.reset(jeton_moi)

    request.app.state.limiteur.reussite(ip, "raccourci")
    envoyes, ignores = await run_in_threadpool(deposer_pour_le_compte)
    if not envoyes:
        return _refus_raccourci(request, "Format non lu par Claunote : envoie un PDF ou une photo.", 415)
    n = len(envoyes)
    return Response(f"✅ {n} scan{'s' if n > 1 else ''} envoyé{'s' if n > 1 else ''} à Claunote : analyse en cours.",
                    media_type="text/plain; charset=utf-8")


async def _compte_du_raccourci(request: Request) -> tuple[dict | None, Response | None]:
    """Le compte du jeton « Authorization: Bearer … » (Siri, widget, scan), ou la réponse de refus à renvoyer."""
    ip = appareils.ip_client(request)
    if request.app.state.limiteur.bloque(ip) or _verrou_internet(request):
        return None, _refus_raccourci(request, "Trop d'essais refusés : réessaie plus tard.", 429)
    jeton = raccourci.lire_entete(request.headers.get("authorization"))
    compte_id = await run_in_threadpool(raccourci.verifier, jeton) if jeton else None
    compte = comptes.trouver(compte_id) if compte_id else None
    if not compte or not comptes.utilisable(compte):
        return None, _refus_raccourci(request, "Jeton refusé : recrée-le dans Claunote (Déposer → Scanner avec Apple).",
                                      401, "jeton absent" if not jeton else f"jeton refusé ({jeton[:4]}…)")
    if not comptes.peut(compte, "deposer"):   # le jeton se crée et se retire sur Déposer : sans ce droit, plus rien
        return None, _refus_raccourci(request, "Ton compte n'a pas le droit « Déposer ».", 403)
    request.app.state.limiteur.reussite(ip, "raccourci")
    return compte, None


def _pour_le_compte(compte: dict, fonction):
    jeton_moi = _moi.set(compte)
    try:
        with comptes.pour(compte["id"]):
            return fonction()
    finally:
        _moi.reset(jeton_moi)


@app.get("/raccourci/jour")
async def raccourci_jour(request: Request, quand: str = "auto", format: str = "texte"):
    """« Ma journée » pour Siri (phrase) ou le widget (JSON) : cours, contrôles, devoirs, cartes à revoir (journee.py)."""
    compte, refus = await _compte_du_raccourci(request)
    if refus:
        return refus
    quand = quand if quand in ("auto", "aujourdhui", "demain") else "auto"
    r = await run_in_threadpool(_pour_le_compte, compte, lambda: journee.resume(
        dt.datetime.now(journee.PARIS), quand, matiere_lisible, compte["id"]))
    if format == "json":
        return JSONResponse(r, headers={"Cache-Control": "no-store"})
    return Response(r["phrase"], media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.post("/raccourci/note")
async def raccourci_note(request: Request):
    """« Dis Siri, note dans Claunote… » : le texte dicté s'ajoute à la note « Notes dictées » du compte."""
    compte, refus = await _compte_du_raccourci(request)
    if refus:
        return refus
    if not comptes.peut(compte, "notes"):
        return _refus_raccourci(request, "Ton compte n'a pas le droit « Notes ».", 403)
    if _longueur_annoncee(request) > 100_000:
        return _refus_raccourci(request, "Texte trop long.", 413)
    borner_corps(request, 100_000, "Texte trop long.")
    genre = (request.headers.get("content-type") or "").lower()
    if genre.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):   # « Formulaire » de Raccourcis
        champ = (await request.form(max_files=0)).get("texte")
        texte = champ if isinstance(champ, str) else ""
    else:
        texte = (await request.body())[:20_000].decode("utf-8", "replace")
        if genre.startswith("application/json"):   # « JSON » : {"texte": "…"}
            try:
                texte = str(json.loads(texte).get("texte") or "")
            except (ValueError, AttributeError):
                texte = ""
    texte = " ".join(texte.split())[:EXTRAIT_MAX]
    if not texte:
        return _refus_raccourci(request, "Rien à noter : dicte une phrase après « Note dans Claunote ».", 400)
    await run_in_threadpool(_pour_le_compte, compte, lambda: db.ajouter_a_note_titree(
        journee.NOTE_DICTEE, journee.morceau_dicte(texte, dt.datetime.now(journee.PARIS))))
    return Response(f"✅ Noté dans « {journee.NOTE_DICTEE} ».", media_type="text/plain; charset=utf-8")


# --- Installation sur le téléphone et notifications --------------------------

# Certificat racine de Caddy : demandé à Caddy sur le réseau Docker (port 8081, ce fichier seulement). Le site ne
# monte plus le volume de Caddy : il y lisait aussi la CLÉ PRIVÉE de l'autorité, en qui l'iPhone a toute confiance
# (une faille du site aurait suffi pour intercepter tout le HTTPS du téléphone). CLAUNOTE_CA : fichier, si besoin.
CA = Path(os.environ.get("CLAUNOTE_CA", "/caddy/caddy/pki/authorities/local/root.crt"))
CA_URL = os.environ.get("CLAUNOTE_CA_URL", "http://caddy:8081/root.crt")
_ca_cache: dict = {"pem": None, "le": float("-inf")}


def certificat_pem() -> str | None:
    """Le certificat racine (PEM), ou None si Caddy ne l'a pas encore créé ou ne répond pas."""
    if _ca_cache["pem"] and time.monotonic() - _ca_cache["le"] < 3600:
        return _ca_cache["pem"]
    pem = None
    try:
        if CA.is_file():
            pem = CA.read_text()
        else:
            r = httpx.get(CA_URL, timeout=3)
            pem = r.text if r.status_code == 200 else None
    except (OSError, httpx.HTTPError):
        pem = None
    if not pem or "BEGIN CERTIFICATE" not in pem or "PRIVATE KEY" in pem:
        return None
    _ca_cache.update(pem=pem, le=time.monotonic())
    return pem


@app.get("/installer", response_class=HTMLResponse)
def installer(request: Request):
    """Pas à pas pour iPhone et Android ; ouvert sans connexion (on y arrive avant d'avoir le certificat).
    Par Cloudflare (adresse Internet), le site a déjà un vrai certificat : les étapes du certificat sont retirées."""
    tunnel = appareils.par_tunnel(request.headers)
    https = tunnel or request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https"
    return templates.TemplateResponse(request, "installer.html", {
        "sans_nav": True, "https": https, "par_tunnel": tunnel, "adresse": adresse_https(),
        "certificat": not tunnel and bool(certificat_pem())})


@app.get("/certificat.crt")
def certificat(request: Request):
    """Certificat racine de l'autorité locale de Caddy (format DER, installable sur iPhone et Android).
    Seulement par le VPN/réseau local : par Cloudflare il ne sert à rien, on ne le propose pas."""
    if appareils.par_tunnel(request.headers):
        raise HTTPException(404, "inutile par l'adresse Internet : Cloudflare fournit déjà le HTTPS")
    pem = certificat_pem()
    if not pem:
        raise HTTPException(404, "certificat introuvable : le service caddy a-t-il démarré ?")
    der = base64.b64decode("".join(l for l in pem.splitlines() if l and not l.startswith("-----")))
    return Response(der, media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": 'attachment; filename="claunote.crt"'})
