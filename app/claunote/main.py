import contextvars
from contextlib import nullcontext
import functools
import hashlib
import datetime as dt
import html
import json
import mimetypes
import re
import os
import tempfile
import unicodedata
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlencode, urlsplit

import markdown
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.background import BackgroundTask
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

from claunote import recherche as recherche_globale
from claunote import (balises, erreurs, fonctions, temps_reel, nombres, code_couleur, mesure, sante, agent, apercu, apparence, appareils, auth, carte_mentale, cles, cloudflare, comptes, connexions, db, demandes_ia, disque, formules, hors_ligne, importation, installation, kdrive_seul, local, maj, matieres, modeles, notes, notifications, pronote, profil, reglages, rendus, revision, schemas, securite, stockage_local, turnstile, verrou)
from claunote.agent import NIVEAUX
from claunote.kdrive import FichierDisparu, KDrive, KDriveIndisponible, ou_disparu
from claunote.jsonrapide import ReponseJSON as JSONResponse   # dates en ISO (voir jsonrapide.py)

INBOX_ID = int(os.environ.get("KDRIVE_INBOX_ID") or 0)   # vide dans .env.example : à régler sur le site
ETUDES_ID = int(os.environ.get("KDRIVE_ETUDES_ID") or 0)



@asynccontextmanager
async def lifespan(app):
    db.init()
    app.state.secret = os.environ.get("CLAUNOTE_SECRET") or db.secret_session()
    # « Déconnecter partout » change la génération : toutes les signatures de session changent
    app.state.limiteur = auth.Limiteur()
    comptes.migrer()   # installation d'avant les comptes : son identifiant et son mot de passe font l'admin
    installation.detecter()   # installation neuve : l'assistant s'ouvre ; installation existante : rien d'imposé
    if reglages.stockage() != "kdrive":
        _appliquer_reglages()   # fichiers sur la VM : numéros des dossiers Inbox et Etudes
    agent.journal = _noter_appel  # les appels faits par le site (Demander, matières) vont sur la page État
    if (db.compte(1) or {}).get("mdp_defaut"):
        print("ATTENTION : mot de passe par défaut (admin / claunote), "
              "change-le sur la page Compte du site", flush=True)
    yield


def _cle_sessions(app) -> bytes:
    return (app.state.secret + (db.etat_valeur("session_generation") or "")).encode()


def _noter_appel(**appel):
    try:
        db.journal_ia(**appel)
    except Exception as e:
        print(f"appel à Claude non noté : {e}", flush=True)


# Pas de documentation automatique de l'API (/docs, /openapi.json) : rien à montrer à un curieux
app = FastAPI(title="Claunote", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Pages ouvertes sans connexion : chemins EXACTS (un préfixe « /appareil » ouvrait aussi « /appareils/code »
# et « /appareils/…/retirer », qui doivent rester réservés au compte), plus les fichiers statiques.
PUBLIC = frozenset({"/appareil", "/connexion", "/connexion/code", "/cles/connexion", "/cles/connexion/options", "/manifest.webmanifest",
                    "/sw.js", "/hors-ligne", "/installer", "/certificat.crt", "/invitation", "/conditions",
                    "/tes-donnees", "/raccourci/envoi", "/raccourci/jour", "/raccourci/note", "/vivant"})
# Connecté mais conditions d'utilisation pas encore acceptées (ou changées) : seulement ces pages
AVANT_CONDITIONS = frozenset({"/conditions", "/tes-donnees", "/deconnexion"})
_moi: contextvars.ContextVar[dict | None] = contextvars.ContextVar("moi", default=None)
# « Voir en tant que » en cours (apercu.py) : {"admin": l'admin, "compte": le compte regardé, "fin": instant}
_apercu: contextvars.ContextVar[dict | None] = contextvars.ContextVar("apercu", default=None)


def moi() -> dict | None:
    """Le compte connecté de la requête en cours (None sur une page publique)."""
    return _moi.get()


def _session(request: Request) -> dict | None:
    compte = auth.lire_session(_cle_sessions(request.app), request.cookies.get(auth.COOKIE), comptes.trouver)
    return compte if comptes.utilisable(compte) else None


def apercu_en_cours() -> dict | None:
    """L'aperçu « Voir en tant que » de la requête en cours, ou None."""
    return _apercu.get()


def _apercu_de(request: Request, admin: dict) -> dict | None:
    """Le compte que cet admin regarde (cookie « Voir en tant que » valable), ou None."""
    if not comptes.est_admin(admin):
        return None
    lu = apercu.lire(_cle_sessions(request.app), request.cookies.get(apercu.COOKIE), admin)
    cible = comptes.trouver(lu[0]) if lu else None
    if not cible:
        return None
    return {"admin": admin, "compte": cible, "fin": dt.datetime.fromtimestamp(lu[1], dt.timezone.utc)}


def _refus_apercu(request: Request, apercu_: dict) -> Response:
    """Pendant l'aperçu, rien n'est fait au nom du compte regardé."""
    nom = apercu_["compte"].get("nom") or apercu_["compte"]["identifiant"]
    texte = (f"Aperçu en lecture seule : rien n'est fait au nom de {nom}. "
             "Reviens à ton compte (bandeau en haut) pour agir.")
    if request.headers.get("HX-Request") or request.query_params.get("paquet"):
        return Response(texte, status_code=403)
    # Repli sans JavaScript (le bandeau bloque d'habitude le bouton avant) : une page au style claunote
    return HTMLResponse(_PAGE_REFUS_APERCU.replace("{logo}", logo()).replace("{texte}", html.escape(texte)), status_code=403)


_PAGE_REFUS_APERCU = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Lecture seule · Claunote</title><link rel="icon" href="{logo}" type="image/svg+xml">
<style>
  :root { --fond: #faf9f5; --carte: #fff; --texte: #1f1e1d; --doux: #6f6b63; --bord: #ebe7de; --accent: #d97757; color-scheme: light dark; }
  @media (prefers-color-scheme: dark) { :root { --fond: #1c1b1a; --carte: #262523; --texte: #eeebe4; --doux: #a7a299;
    --bord: #38362f; --accent: #e08a6d; } }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 16px; box-sizing: border-box;
    background: var(--fond); color: var(--texte); font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; }
  .carte { max-width: 440px; background: var(--carte); border: 2px solid var(--accent); border-radius: 18px; padding: 24px; text-align: center; }
  img { width: 56px; height: 56px; border-radius: 14px; border: 1px solid var(--bord); background: #fff; }
  h1 { font-size: 1.3rem; margin: 12px 0 6px; } p { color: var(--doux); margin: 0 0 18px; }
  a { display: inline-block; background: var(--accent); color: #fff; text-decoration: none; font-weight: 600; padding: 10px 18px; border-radius: 12px; }
</style></head><body><div class="carte"><img src="{logo}" alt="">
<h1>👁 Lecture seule</h1><p>{texte}</p><a href="javascript:history.back()">Retour</a></div></body></html>"""


PUBLIC_PREFIXES = ("/static/",)


def _public(chemin: str) -> bool:
    return chemin in PUBLIC or chemin.startswith(PUBLIC_PREFIXES)


async def _servir_compte(request: Request, call_next, compte: dict, droit: str | None):
    if comptes.peut(compte, droit):
        return await call_next(request)
    if fonctions.droit_coupe(droit):
        # Fonctionnalité coupée par l'admin (Réglages › Fonctionnalités) : la page n'existe plus, pour personne
        if request.headers.get("HX-Request") or request.method != "GET":
            return Response("Fonctionnalité désactivée sur ce site.", status_code=404)
        return templates.TemplateResponse(request, "refuse.html", {"coupee": True}, status_code=404)
    texte = f"Ton compte n'a pas le droit « {comptes.DROITS[droit][0]} »." if droit in comptes.DROITS \
        else "Réservé à l'admin."
    if request.method != "GET" and droit == "claude":
        texte = ("Ton compte n'a pas accès au forfait Claude de l'admin : les fiches, quiz et programmes demandent "
                 "Claude. Vois avec l'admin.")
    if request.headers.get("HX-Request") or request.method != "GET":
        return Response(texte, status_code=403)
    return templates.TemplateResponse(request, "refuse.html", {"droit": comptes.DROITS.get(droit)}, status_code=403)


# Les contrôles de chaque requête (connexion, appareil, pays, CSRF, en-têtes…) sont des étages, le dernier déclaré étant
# le premier exécuté, comme avec @app.middleware("http"). Un seul middleware les appelle l'un dans l'autre (tous_les_etages,
# plus bas) : posés chacun comme middleware, Starlette recopiait la réponse neuf fois, par neuf tâches (~2 ms par requête).
ETAGES: list = []


def etage(f):
    ETAGES.append(f)
    return f


# Déclaré avant exiger_connexion, donc appelé APRÈS lui : le compte est déjà connu (voir mesure.py)
@etage
async def profiler_page(request: Request, call_next):
    compte = getattr(request.state, "compte", None)
    if not mesure.demande(request) or not comptes.est_admin(compte) \
            or getattr(request.state, "session_id", None) != compte["id"]:   # pas en « Voir en tant que »
        return await call_next(request)
    return HTMLResponse(await mesure.mesurer(request, call_next), headers={"Cache-Control": "no-store"})


@etage
async def exiger_connexion(request: Request, call_next):
    chemin = request.url.path
    compte = _session(request)
    vu = _apercu_de(request, compte) if compte else None
    if vu:   # « Voir en tant que » : la requête est servie comme pour ce compte, sans rien écrire
        if request.method not in METHODES_SURES and chemin not in apercu.SORTIES:
            return _refus_apercu(request, vu)
        compte = vu["compte"]
    if compte:
        request.state.session_id = (vu["admin"] if vu else compte)["id"]
        request.state.compte = compte
        if vu:
            pass   # l'admin regarde : pas d'arrêt sur les conditions ni sur l'assistant d'installation
        elif comptes.doit_accepter(compte) and chemin not in AVANT_CONDITIONS and not chemin.startswith("/static/"):
            if request.method != "GET" or request.headers.get("HX-Request"):
                return Response("conditions d'utilisation à accepter", status_code=403,
                                headers={"HX-Redirect": "/conditions"})
            return RedirectResponse("/conditions", status_code=303)
        if chemin == "/" and comptes.est_admin(compte) and installation.a_faire():
            return RedirectResponse("/installation", status_code=303)   # installation neuve : l'assistant d'abord
        droit = comptes.droit_requis(chemin, request.method)
        if comptes.peut(compte, droit) and (comptes.besoin_claude(chemin, request.method) or (
                comptes.creation_ia(chemin, request.method) and comptes.niveau_forfait(compte) == "aucun")):
            droit = "claude"   # refusé : pas de forfait en autonomie (ou « Aucun » pour une fiche, un quiz…)
        if not vu and not chemin.startswith("/static/") and not request.headers.get(hors_ligne.ENTETE_PRECHARGE):
            connexions.noter_activite(compte["id"], request)   # l'aperçu de l'admin ne compte pas
        jeton, jeton_apercu = _moi.set(compte), _apercu.set(vu)
        # La base ne montre que les données de ce compte (« Tout voir » : l'admin voit tout), refus compris
        try:
            with comptes.pour(compte["id"], comptes.tout_voir(compte, chemin)), \
                    (db.partages() if comptes.lit_les_partages(compte, chemin, request.method) else nullcontext()), \
                    (db.lecture_seule() if vu else nullcontext()), \
                    (db.memoire_requete() if request.method == "GET" and chemin != "/evenements" else nullcontext()):
                bloque_ = None if vu else _verrou_admin(request, compte)
                r = bloque_ or await _servir_compte(request, call_next, compte, droit)
                if not vu and _sous_verrou(request, compte):
                    r.headers["Cache-Control"] = "no-store"   # ni cache ni retour arrière qui remontre la page
            # Hors ligne (hors_ligne.py) : sw.js vide ce qu'il garde si le compte change ; il ne garde que ces pages,
            # et jamais pendant « Voir en tant que »
            r.headers[hors_ligne.ENTETE_COMPTE] = hors_ligne.empreinte_compte(request.app.state.secret, request.state.session_id)
            if not vu and request.method == "GET" and r.status_code == 200 and hors_ligne.gardable(chemin):
                r.headers[hors_ligne.ENTETE_GARDER] = "1"
            return r
        finally:
            _moi.reset(jeton)
            _apercu.reset(jeton_apercu)
    if _public(chemin):
        return await call_next(request)
    if request.headers.get("HX-Request"):
        return Response(status_code=401, headers={"HX-Redirect": "/connexion"})
    if request.method != "GET":
        return Response("connexion requise", status_code=401)
    suite = chemin + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/connexion?{urlencode({'suite': suite})}", status_code=303)


# --- Cadenas de l'administration : ouvert 2 min par le code admin (verrou.py) --------------

def _sous_verrou(request: Request, compte: dict) -> bool:
    chemin = request.url.path
    if not verrou.ACTIF or not comptes.est_admin(compte):
        return False
    # Toute route réservée à l'admin (droit « admin » dans comptes.PAGES) passe aussi sous cadenas, même hors des
    # pages listées dans verrou.py : avant, « Réessayer » (/claude/reessayer), /scan ou /actualites/defaut
    # passaient cadenas fermé
    if not verrou.protege(chemin) and comptes.droit_requis(chemin, request.method) != "admin":
        return False
    if verrou.page_du_compte(chemin):
        # Mon compte : sous cadenas dès qu'il y a de quoi l'ouvrir (code 2FA ou Face ID), sinon on ne pourrait
        # plus y configurer le code
        return verrou.actif(compte["id"]) or bool(db.cles_du_compte(compte["id"]))
    # Installation neuve : l'assistant passe avant (le code s'y choisit justement)
    return not (installation.a_faire() and (chemin == "/installation" or chemin.startswith("/installation/")))


def _retour_verrou(request: Request) -> str:
    """Page à rouvrir après le code : celle d'où vient le bouton (même site), sinon l'adresse demandée."""
    ref = urlsplit(request.headers.get("referer") or "")
    if ref.netloc == request.headers.get("host") and ref.path:
        return _suite_sure(ref.path + (f"?{ref.query}" if ref.query else ""))
    return _suite_sure(request.url.path)


def _verrou_admin(request: Request, compte: dict) -> Response | None:
    """None : la requête passe (cadenas ouvert). Sinon l'écran du code (ouverture d'une page) ou un refus."""
    if comptes.est_admin(compte) and verrou.ACTIF:   # pour le cadenas de l'en-tête (base.html), sur toutes les pages
        request.state.verrou_restant = verrou.restant(request.cookies.get(verrou.COOKIE), compte["id"])
    if not _sous_verrou(request, compte):
        return None
    if request.state.verrou_restant:
        request.state.verrou_page = True   # base.html recharge la page quand le cadenas se referme
        return None
    return _refus_verrou(request, compte)


def _refus_verrou(request: Request, compte: dict) -> Response:
    """Cadenas fermé : l'écran du code (ouverture d'une page) ou un refus qui y mène (bouton, script)."""
    if verrou.navigation(request):
        suite = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return _page_verrou(request, compte, suite)
    retour = f"/verrou?{urlencode({'suite': _retour_verrou(request)})}"
    texte = "Cadenas refermé : ouvre-le avec l'empreinte, le visage ou ton code admin."
    if request.headers.get("HX-Request"):
        return Response(texte, status_code=403, headers={"HX-Redirect": retour})
    if request.method == "GET" or (request.headers.get("content-type") or "").startswith("application/json"):
        return JSONResponse({"erreur": texte, "verrou": retour}, status_code=403)
    return RedirectResponse(retour, status_code=303)


VERROU_NOMS = (("/compte", "Mon compte"), ("/comptes", "Comptes"), ("/demandes", "Demandes IA"), ("/securite", "Sécurité"),
               ("/etat", "Serveur"), ("/analyses", "Serveur"), ("/mise-a-jour", "Mise à jour"),
               ("/installation", "Configuration du site"), ("/reglages/installation", "Configuration du site"))


def _page_verrou(request: Request, compte: dict, suite: str, statut: int = 200, erreur: str | None = None):
    chemin = urlsplit(suite).path
    nom = next((n for p, n in VERROU_NOMS if chemin == p or chemin.startswith(p + "/")), "l'administration")
    face_id = not cles.possible(request.headers.get("host", ""), _https(request)) \
        and bool(db.cles_du_compte(compte["id"]))
    r = templates.TemplateResponse(request, "verrou.html", {
        "suite": suite, "nom": nom, "face_id": face_id, "a_un_code": verrou.actif(compte["id"]),
        "bloque": verrou.bloque(compte["id"]), "commande": verrou.COMMANDE, "identifiant": compte["identifiant"],
        "erreur": erreur}, status_code=statut)
    r.headers["Cache-Control"] = "no-store"
    return r


def _appareil_valable(request: Request) -> dict | None:
    """Appareil approuvé, et son compte encore utilisable (désactivé, expiré, supprimé : l'appareil ne passe plus)."""
    a = appareils.reconnu(request.cookies.get(appareils.COOKIE))
    return a if a and comptes.utilisable(comptes.trouver(a["compte_id"])) else None


# Sans appareil approuvé, par Internet : créer son compte avec le lien de l'admin (le lien approuve l'appareil),
# et lire les conditions qu'il faut accepter pour ça. Le lien de nouveau mot de passe, lui, demande un appareil.
SANS_APPAREIL = frozenset({"/conditions", "/tes-donnees"})


def _passe_sans_appareil(request: Request) -> bool:
    chemin = request.url.path
    if chemin in SANS_APPAREIL:
        return request.method == "GET"
    if chemin == "/raccourci/envoi":
        return request.method == "POST"   # raccourci iOS : son jeton tient lieu d'appareil (vérifié par la route)
    if chemin in ("/raccourci/jour", "/raccourci/note"):
        return True   # Siri et widget : même jeton que le raccourci de scan, vérifié par la route
    if chemin != "/invitation":
        return False
    if request.method == "POST":
        return True   # jeton, captcha et blocage par adresse vérifiés par la page elle-même
    inv = comptes.invitation(request.query_params.get("jeton", ""))
    return bool(inv) and inv["genre"] == "compte"


# Déclaré après exiger_connexion, donc exécuté avant : par Internet, l'appareil passe avant le mot de passe
@etage
async def appareil_approuve(request: Request, call_next):
    """Par Cloudflare Tunnel, seuls les appareils approuvés atteignent le site (voir appareils.py)."""
    chemin = request.url.path
    if (not appareils.par_tunnel(request.headers) or not appareils.actif() or chemin == "/appareil"
            or chemin.startswith("/static/") or _appareil_valable(request) or _passe_sans_appareil(request)):
        return await call_next(request)
    securite.appareil_inconnu(request)
    if securite.bannie(appareils.ip_client(request)):
        return Response("accès refusé", status_code=403)
    if request.headers.get("HX-Request"):
        return Response(status_code=403, headers={"HX-Redirect": "/appareil"})
    if request.method != "GET":
        return Response("appareil non approuvé", status_code=403)
    suite = chemin + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/appareil?{urlencode({'suite': suite})}", status_code=303)


# Avant les appareils : par Internet, un pays non autorisé ou une adresse bannie ne voit rien du tout
@etage
async def garde_internet(request: Request, call_next):
    if appareils.cloudflared_sans_entete(request):
        return Response("accès refusé", status_code=403)
    if appareils.par_tunnel(request.headers):
        if request.headers.get("cf-connecting-ip") and not appareils.source_cloudflare(request):
            _entete_falsifie(request)
        raison = securite.refus_internet(request)
        if raison:
            return Response(f"accès refusé ({raison})", status_code=403)
        if appareils.source_cloudflare(request):
            appareils.noter_worker(request)
    return await call_next(request)


_falsifies: dict[str, float] = {}


def _entete_falsifie(request: Request):
    """Quelqu'un du réseau local (ou du VPN) se fait passer pour Cloudflare : noté une fois par heure."""
    ip = request.client.host if request.client else "?"
    if time.time() - _falsifies.get(ip, 0) < 3600:
        return
    _falsifies[ip] = time.time()
    securite.noter("entete_falsifie", request, f"cf-connecting-ip={request.headers.get('cf-connecting-ip')!r} "
                   "envoyé par une machine qui n'est pas cloudflared (ou CLAUNOTE_CLOUDFLARED à régler)", ip=ip,
                   alerte=f"La machine {ip} (réseau local ou VPN) envoie de faux en-têtes Cloudflare.")


METHODES_SURES = {"GET", "HEAD", "OPTIONS"}


def _navigation_interne(request: Request) -> bool:
    """Page ouverte depuis Claunote, un favori ou l'écran d'accueil, pas par un lien d'un autre site : une page GET
    qui marque des alertes « vues » ne doit pas pouvoir être déclenchée par un lien piégé (CSRF en GET)."""
    return request.headers.get("sec-fetch-site") in (None, "same-origin", "none")


def _meme_origine(request: Request) -> bool:
    """Un formulaire ou un script d'un autre site (même un autre sous-domaine) ne peut rien changer ici."""
    site = request.headers.get("sec-fetch-site")
    if site in ("cross-site", "same-site"):
        return False
    origine = request.headers.get("origin")
    if origine == "null":
        return site == "same-origin"
    if origine:
        host = request.headers.get("host", "")
        return urlsplit(origine).netloc.lower() == host.lower()
    return True   # ni Origin ni Sec-Fetch-Site : pas un navigateur (curl…), donc pas une attaque CSRF


@etage
async def anti_csrf(request: Request, call_next):
    if request.method not in METHODES_SURES and not _meme_origine(request):
        securite.noter("csrf", request, f"{request.method} {request.url.path} depuis "
                       f"{request.headers.get('origin') or request.headers.get('sec-fetch-site')}",
                       alerte=f"Une page d'un autre site a essayé d'agir sur Claunote ({request.url.path}) : refusé.")
        return Response("requête refusée : elle ne vient pas de ce site", status_code=403)
    return await call_next(request)


# Pages ouvertes sans connexion (connexion, invitation, code d'appareil…) : de petits formulaires. Sans cette borne,
# n'importe qui (par Internet : jusqu'à 100 Mo par Cloudflare) faisait lire un corps énorme au site avant tout contrôle.
# Les raccourcis iOS (jeton vérifié avant de lire le corps) ont leurs propres bornes, dans leurs routes.
CORPS_PUBLIC_MAX = 1024 * 1024
SANS_BORNE_PUBLIQUE = frozenset({"/raccourci/envoi", "/raccourci/note", "/raccourci/jour"})


def _corps_public_refuse(request: Request) -> Response | None:
    if request.method in METHODES_SURES or not _public(request.url.path) or request.url.path in SANS_BORNE_PUBLIQUE:
        return None
    longueur = request.headers.get("content-length")
    if longueur is None:
        return Response("taille du formulaire requise", status_code=411) \
            if "chunked" in request.headers.get("transfer-encoding", "").lower() else None
    try:
        trop = int(longueur) > CORPS_PUBLIC_MAX
    except ValueError:
        trop = True
    return Response("formulaire trop gros", status_code=413) if trop else None


@etage
async def borne_corps_public(request: Request, call_next):
    return _corps_public_refuse(request) or await call_next(request)


# Pas de script ni d'image venus d'ailleurs, pas d'envoi de données ailleurs, pas d'affichage dans un autre site
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob: https:; "
       "frame-src 'self' blob:; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; "
       "form-action 'self'; frame-ancestors 'self'")
# Captcha Turnstile allumé : son script et son iframe viennent de challenges.cloudflare.com (et rien d'autre)
CSP_TURNSTILE = CSP.replace("script-src 'self'", f"script-src 'self' {turnstile.ORIGINE}").replace(
    "frame-src 'self'", f"frame-src 'self' {turnstile.ORIGINE}")
EN_TETES = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
            "Referrer-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(self), microphone=(), geolocation=(), payment=(), usb=(), "
                                  "interest-cohort=()",
            # « Cette réponse vient bien de Claunote » : le Worker Cloudflare de maintenance laisse passer un
            # 503 du site (kDrive en panne…) et ne remplace que les erreurs du tunnel (infra/maintenance)
            "X-Claunote-App": "1"}


# Déclaré en dernier, donc exécuté en premier : en-têtes sur toutes les réponses, même les refus
@etage
async def en_tetes_securite(request: Request, call_next):
    try:
        r = await call_next(request)
    except Exception as e:
        securite.erreur_serveur(request, f"{type(e).__name__}: {e}"[:300])
        erreurs.noter(e, "site", f"{request.method} {request.url.path}"[:300])   # page Serveur › Erreurs
        r = Response("Erreur du serveur : réessaie dans un instant.", status_code=500)
    else:
        if r.status_code == 500:
            securite.erreur_serveur(request, f"réponse 500 sur {request.url.path}")
    for nom, valeur in EN_TETES.items():
        r.headers.setdefault(nom, valeur)
    if turnstile.actif() and r.headers.get("content-security-policy") == CSP:
        r.headers["content-security-policy"] = CSP_TURNSTILE
    if request.url.path.startswith("/static/") and r.status_code == 200:
        # Fichiers fixes : sans durée, le navigateur redemandait chaque script à chaque page (un aller-retour de plus
        # par fichier, sensible par Internet). Adresse versionnée par statique() (?v=empreinte) : gardée un an, la
        # prochaine version a une autre adresse ; les autres (logo, icônes) : une heure. Une version qui n'est pas celle
        # servie (page ouverte avant une mise à jour) n'est pas gardée : au retour arrière, cette adresse redevient la
        # bonne, et le navigateur ou Cloudflare y auraient gardé un an le fichier de l'autre version.
        v = request.query_params.get("v")
        r.headers["Cache-Control"] = ("public, max-age=3600" if not v else "public, max-age=31536000, immutable"
                                      if v == _version_statique(request.url.path[8:]) else "no-store")
    elif request.url.path.startswith("/static/") and r.status_code >= 400:
        r.headers["Cache-Control"] = "no-store"   # refus ou absence : jamais gardé à la place du style de toutes les pages
    if appareils.par_tunnel(request.headers):   # nom de domaine Cloudflare : HTTPS obligatoire pendant 1 an
        r.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return r


# Retour visible après chaque action : un formulaire envoyé ramène sur une page, et un petit message dit ce qui
# vient de se passer (« Note supprimée · Annuler », « Archivé »…). Passé par un cookie lisible par la page suivante
# (static/controle.js le lit, l'affiche puis l'efface) : rien à changer aux pages, ni à leurs adresses.
COOKIE_FAIT = "claunote_fait"
# Action (dernier morceau de l'adresse) → message par défaut. Les routes qui disent mieux posent le leur (_fait).
MESSAGES_FAIT = {
    "archiver": "Archivé", "restaurer": "Restauré", "epingler": "Épinglé", "detacher": "Détaché",
    "dupliquer": "Copie créée", "renommer": "Renommé", "deplacer": "Déplacé",
    "fusionner": "Fusionné", "reglages": "Enregistré", "options": "Enregistré", "profil": "Enregistré",
    "apparence": "Enregistré", "alertes": "Enregistré", "navigation": "Enregistré", "retirer": "Retiré",
    "supprimer": "Supprimé", "tout-lu": "Tout est marqué comme lu", "fait": "Marqué comme fait",
    "garder": "Gardé", "classer": "Classé", "lier": "Lié", "relancer": "Relancé : ça arrive",
    "reessayer": "Relancé", "ajouter": "Ajouté", "modifier": "Demande envoyée : ça arrive",
}


def _fait(reponse: Response, texte: str, annuler: str | None = None) -> Response:
    """Le message à montrer sur la page suivante ; `annuler` : adresse (POST) qui défait l'action."""
    reponse.set_cookie(COOKIE_FAIT, quote(json.dumps({"t": texte, "a": annuler}, ensure_ascii=False), safe=""),
                       max_age=60, path="/", samesite="strict")
    return reponse


@etage
async def message_apres_action(request: Request, call_next):
    reponse = await call_next(request)
    if (request.method == "POST" and reponse.status_code == 303 and "hx-request" not in request.headers
            and request.headers.get("sec-fetch-mode", "navigate") == "navigate"):
        lieu = reponse.headers.get("location", "")
        deja = any(v.startswith(COOKIE_FAIT.encode() + b"=") for k, v in reponse.raw_headers if k == b"set-cookie")
        texte = MESSAGES_FAIT.get(request.url.path.rstrip("/").rsplit("/", 1)[-1])
        # Une page qui affiche déjà son propre message (?message=…, ?erreur=…) n'en reçoit pas un deuxième
        if texte and not deja and "?" not in lieu and not lieu.startswith(("/connexion", "/appareil")):
            _fait(reponse, texte)
    return reponse


# Temps de chaque page côté serveur (État → Santé, alerte « Actualités lente ») : déclaré juste avant la compression,
# donc à l'extérieur de tous les autres (connexion, appareils, comptes compris). Route plutôt qu'adresse réelle :
# « /cours/{doc_id} », jamais un identifiant ou une recherche.
CHRONO = sante.Chrono()


@etage
async def chronometrer(request: Request, call_next):
    debut = time.perf_counter()
    reponse = await call_next(request)
    chemin = request.url.path
    if sante.a_mesurer(chemin, request.method) and 200 <= reponse.status_code < 300:
        route = request.scope.get("route")
        CHRONO.noter(getattr(route, "path", None) or chemin, (time.perf_counter() - debut) * 1000)
    return reponse


@app.middleware("http")
async def tous_les_etages(request: Request, call_next):
    suivant = call_next
    for f in ETAGES:   # le premier déclaré est le plus près de la page
        suivant = functools.partial(f, call_next=suivant)
    return await suivant(request)


# Compression des réponses (HTML, JSON, CSS, JS, SVG) : par le tunnel Cloudflare, elles sortaient de la VM sans
# compression (Caddy, qui compresse, n'est que sur le chemin du VPN) ; une page de 60 à 100 Ko passe à
# ~15 Ko sur la connexion montante de la VM. Ajoutée après tous les autres : la plus à l'extérieur, elle compresse
# la réponse finale. Déjà compressé (Caddy reçoit Content-Encoding) ou petit (< 1 Ko) : rien ne change.
# PDF et fichiers téléchargés exclus : peu compressibles, et la lecture par morceaux (Range) des PDF doit rester
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5,
                   exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/pdf", "application/octet-stream", "application/zip"))


@app.exception_handler(KDriveIndisponible)
def kdrive_indisponible(request: Request, e: KDriveIndisponible):
    """kDrive en panne pendant une page qui en a besoin (ouvrir un scan, déposer) : explication claire."""
    texte = f"kDrive ne répond pas pour l'instant ({e}). Réessaie dans quelques minutes : rien n'est perdu."
    if request.headers.get("HX-Request") or request.query_params.get("paquet"):
        return JSONResponse({"erreur": texte}, status_code=503)
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        f"<body style='font-family:system-ui;margin:24px'><p>{html.escape(texte)}</p>"
                        f"<p><a href='javascript:history.back()'>Retour</a>"
                        + (" · <a href='/etat'>État du service</a>" if comptes.est_admin(moi()) else "") + "</p>",
                        status_code=503)


@app.exception_handler(FichierDisparu)
def fichier_disparu(request: Request, e: FichierDisparu):
    """Fichier supprimé ou déplacé à la main (kDrive ou VM) alors que Claunote le connaît encore : on le dit, au lieu
    d'une erreur du serveur. Levée seulement pour le fichier lui-même (kdrive.ou_disparu) : un dossier introuvable reste une panne."""
    texte = "Ce fichier n'est plus à sa place : il a été supprimé ou déplacé en dehors de Claunote."
    if request.headers.get("HX-Request") or request.query_params.get("paquet"):
        return JSONResponse({"erreur": texte}, status_code=404)
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        f"<body style='font-family:system-ui;margin:24px'><p>{html.escape(texte)}</p>"
                        f"<p><a href='/bibliotheque'>Mes cours</a></p>", status_code=404)


def _instant(iso: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(iso).astimezone(pronote.PARIS) if iso else None
    except ValueError:
        return None


def _heure_fr(d: dt.datetime) -> str:
    """« 19 h 05 », ou « lun. 27/10 à 9 h 00 » si ce n'est pas aujourd'hui."""
    heure = f"{d:%H} h {d:%M}"
    return heure if d.date() == dt.datetime.now(pronote.PARIS).date() else \
        f"{notifications.JOURS[d.weekday()]} {d:%d/%m} à {heure}"


WORKER_MUET = dt.timedelta(minutes=3)  # le worker publie son état toutes les 30 s


def etat_service() -> dict:
    """État du worker, de Claude et de kDrive, publié par le worker (voir worker.publier)."""
    try:
        s = json.loads(db.etat_valeur("service") or "{}")
    except ValueError:
        s = {}
    vu = _instant(s.get("vu"))
    for nom in ("claude", "kdrive"):
        service = s.get(nom) or {"etat": "ok"}
        service["jusqu_a"] = _instant(service.get("jusqu_a"))
        service["depuis"] = _instant(service.get("depuis"))
        s[nom] = service
    s["vu"], s["demarre"] = vu, _instant(s.get("demarre"))
    s.setdefault("en_cours", [])
    s.setdefault("local", {})
    s["vivant"] = bool(vu) and dt.datetime.now(pronote.PARIS) - vu < WORKER_MUET
    s["connu"] = vu is not None
    return s


def bandeau_service() -> tuple[str, str, bool] | None:
    """Une phrase en haut de chaque page quand quelque chose bloque : (texte, détail, bouton Réessayer Claude)."""
    s = etat_service()
    if not s["connu"]:
        return None
    if not s["vivant"]:
        if maj.action_en_cours():   # il redémarre pendant la mise à jour : surtout pas de commande à lancer
            return ("Mise à jour en cours : le worker redémarre.",
                    "N'exécute aucune commande sur la VM pendant ce temps : la page se remettra à jour seule.", False)
        return (f"Le worker ne répond plus depuis {_heure_fr(s['vu'])} : scans et révisions attendent.",
                "Sur la VM, si aucune mise à jour n'est en cours : docker compose up -d", False)
    if s.get("arret"):
        return "Le worker redémarre : il termine le travail en cours.", "", False
    c, k = s["claude"], s["kdrive"]
    sans_claude = local.reglages()["mode"] != "jamais"
    if c["etat"] == "limite":
        quand = f" vers {_heure_fr(c['jusqu_a'])}" if c["jusqu_a"] else " dans un moment"
        return (f"Limite de ton forfait Claude atteinte : l'IA reprend{quand}.",
                "Les scans continuent d'être lus sur la VM, sans Claude (plus lentement)." if sans_claude
                else "Rien n'est perdu : la file attend et repart toute seule.", True)
    if c["etat"] == "connexion":
        return ("Claude refuse le jeton du forfait : l'IA est en pause.",
                "Sur la VM : claude setup-token, puis mets le jeton dans .env (CLAUDE_CODE_OAUTH_TOKEN).", False)
    if c["etat"] == "panne":
        return (f"Claude ne répond pas, nouvel essai à {_heure_fr(c['jusqu_a'])}." if c["jusqu_a"]
                else "Claude ne répond pas.", "Rien n'est perdu : la file attend.", True)
    if k["etat"] != "ok":
        return (f"kDrive ne répond pas, nouvel essai à {_heure_fr(k['jusqu_a'])}." if k["jusqu_a"]
                else "kDrive ne répond pas.", "Les analyses et les rangements reprendront tout seuls.", False)
    return None


def bandeau_compte() -> dict | None:
    """Bandeau de panne en haut de chaque page (base.html). L'admin : le détail, le lien vers Serveur et le bouton
    « Réessayer ». Les autres comptes : une phrase neutre, sans lien vers les pages d'administration, sans bouton,
    sans commande à taper sur la VM ni état du forfait de l'admin."""
    panne = bandeau_service()
    if not panne:
        return None
    if comptes.est_admin(moi()):
        return {"texte": panne[0], "detail": panne[1], "reessayer": panne[2], "lien": "/etat"}
    return {"texte": "L'IA est en pause pour le moment.", "detail": "Rien n'est perdu : tes demandes repartiront toutes seules.",
            "reessayer": False, "lien": None}


templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
# Aucun modèle n'a de variables globales à lui : ils partagent la table commune. Jinja leur en faisait une vue
# (ChainMap) recopiée en Python à chaque include et chaque import, donc 30 fois sur une liste de 30 articles.
_globales_jinja = templates.env.make_globals
templates.env.make_globals = lambda d: _globales_jinja(d) if d else templates.env.globals
_attribut_jinja = templates.env.getattr
_METHODES_DICT = frozenset(dir(dict))


def _attribut(obj, nom: str):
    """`a.titre` sur une ligne de la base (dict) : la clé directement. Jinja essaie d'abord un attribut, attrape
    l'erreur, puis lit la clé : la moitié du temps d'une longue liste. Même résultat (`.get`, `.items` restent des
    méthodes, une clé absente reste « undefined »)."""
    if type(obj) is dict and nom in obj and nom not in _METHODES_DICT:
        return obj[nom]
    return _attribut_jinja(obj, nom)


templates.env.getattr = _attribut
# Les modèles ne changent pas sous un site en marche (image refaite, puis redémarrage) : inutile de regarder la date du
# fichier à chaque include. CLAUNOTE_DEV=1 : relus dès qu'ils changent (poste de développement).
templates.env.auto_reload = os.environ.get("CLAUNOTE_DEV", "") == "1"
templates.env.globals["bandeau_compte"] = bandeau_compte


def bandeau_mise_a_jour() -> dict | None:
    """Bandeau de tous les comptes (invités compris) pendant une mise à jour lancée par l'admin : ce qui se passe et
    le temps restant estimé. La fin estimée est aussi retenue sur l'appareil pour la page de maintenance."""
    m = maj.en_cours_pour_tous()
    if not m:
        return None
    texte = "Claunote redémarre" if m["redemarrage"] else "Mise à jour de Claunote en cours"
    if m["reste"] is None:
        detail = "Le site peut se couper un instant : rien n'est perdu, la page revient toute seule."
    elif m["reste"] == 0:
        detail = "Presque fini : un peu plus long que d'habitude. Rien n'est perdu."
    else:
        fin = _heure_fr(m["fin"].astimezone(pronote.PARIS))
        detail = (f"Encore environ {m['reste']} min (fin vers {fin}). Le site peut se couper un instant : "
                  "rien n'est perdu, la page revient toute seule.")
    return {"texte": texte, "detail": detail, "fin": m["fin"].isoformat() if m["fin"] else ""}


templates.env.globals["bandeau_mise_a_jour"] = bandeau_mise_a_jour


# Fichiers statiques versionnés (« /static/animations.js?v=… ») : après une mise à jour, le navigateur et Cloudflare
# prennent le nouveau fichier au lieu de garder l'ancien en cache (ancien script + nouvelle bibliothèque = animations cassées)
_VERSIONS_STATIQUES: dict[str, str] = {}


def statique(chemin: str) -> str:
    v = _VERSIONS_STATIQUES.get(chemin)
    if v is None:
        try:
            v = hashlib.sha1((Path(__file__).parent / "static" / chemin).read_bytes(), usedforsecurity=False).hexdigest()[:10]
        except OSError:
            v = ""
        _VERSIONS_STATIQUES[chemin] = v
    return f"/static/{chemin}" + (f"?v={v}" if v else "")


templates.env.globals["statique"] = statique


def _version_statique(chemin: str) -> str | None:
    """Version servie à cette adresse (/static/<chemin>), ou None."""
    if m := re.fullmatch(r"style-([a-z]+)\.css", chemin):
        return _style(m[1])[1] if m[1] in VARIANTES_STYLE else None
    if ".." in chemin or str(PurePosixPath(chemin)) != chemin:   # autre écriture d'un même fichier : rien à retenir
        return None
    return statique(chemin).rpartition("?v=")[2]


# Style commun à toutes les pages (templates/_style_commun.html), une variante par thème enregistré : servi à part et
# gardé un an par le navigateur, au lieu de ~48 Ko renvoyés dans chaque page. Le thème Clair, Sombre ou Auto n'y change
# rien (data-theme sur <html>) : aucune donnée d'un compte ici.
_STYLES: dict[str, tuple[str, str]] = {}   # variante → (texte, version)


def _style(variante: str) -> tuple[str, str]:
    if variante not in _STYLES:
        saison = variante if variante in apparence.SAISONS else ""
        texte = templates.env.get_template("_style_commun.html").render(
            ap={"style": "claunote" if saison else variante, "saison_active": saison},
            saison=templates.env.get_template("_saison.html").module)
        _STYLES[variante] = (texte, hashlib.sha1(texte.encode(), usedforsecurity=False).hexdigest()[:10])
    return _STYLES[variante]


VARIANTES_STYLE = (*apparence.STYLES, *(s for s in apparence.SAISONS if s not in ("aucune", "auto")))


def style_commun(ap: dict) -> str:
    """Adresse du style commun pour cette apparence (Vigie gagne sur la saison, comme apparence.lire)."""
    variante = "vigie" if ap.get("style") == "vigie" else ap.get("saison_active") or "claunote"
    return f"/static/style-{variante}.css?v={_style(variante)[1]}"


templates.env.globals["style_commun"] = style_commun


@app.get("/static/style-{variante}.css")
def servir_style(variante: str):
    if variante not in VARIANTES_STYLE:
        raise HTTPException(404)
    return Response(_style(variante)[0], media_type="text/css")


def logo_theme(ap: dict | None = None) -> str:
    """Nom du logo du thème actif du compte : logo-vigie.svg, logo-<saison>.svg ou logo.svg (Claunote)."""
    ap = ap if ap is not None else apparence.lire(moi())
    if ap.get("style") == "vigie":
        return "logo-vigie.svg"
    return f"logo-{ap['saison_active']}.svg" if ap.get("saison_active") else "logo.svg"


def logo(nom: str | None = None, quand: dt.datetime | None = None) -> str:
    """Adresse d'un logo du papillon (logo.svg, logo-<saison>.svg, logo-vigie.svg). Sans nom : celui du thème actif
    du compte (en-tête, page Déposer, connexion…), jamais un papillon orange codé en dur. En décembre (heure de
    Paris), sa version avec un petit chapeau de Noël (logo-…-noel.svg), sur tous les thèmes. Les PDF, l'icône de
    l'appli et la page hors ligne (mise en cache par sw.js) gardent le logo d'origine."""
    nom = nom or logo_theme()
    if (quand or dt.datetime.now(pronote.PARIS)).month == 12:
        nom = nom.removesuffix(".svg") + "-noel.svg"
    return statique(nom)


templates.env.globals["logo"] = logo
templates.env.globals["logo_theme"] = logo_theme
# Pastilles des onglets abrégées à partir de 1000 (1281 → 1,2k), nombre exact au survol
templates.env.globals["pastille"] = nombres.pastille
templates.env.filters["abrege"] = nombres.abrege
# Empreinte du contenu d'une page : le rafraîchissement invisible ne touche à la page que si elle a changé
templates.env.filters["empreinte"] = lambda html_: hashlib.sha1(str(html_).encode(), usedforsecurity=False).hexdigest()[:16]


def precharger_pastilles() -> str:
    """Les compteurs du menu lus ensemble (base.html, juste avant de les afficher). En cas de souci, chacun est lu seul."""
    compte = moi()
    if compte:
        try:
            db.precharger_pastilles(compte["id"], profil.nouvelles_max(compte["id"]), comptes.est_admin(compte),
                                    db.etat_valeur("securite_vu") if comptes.est_admin(compte) else None)
        except Exception as e:
            print(f"pastilles du menu lues une par une : {type(e).__name__}: {e}", flush=True)
    return ""


templates.env.globals["precharger_pastilles"] = precharger_pastilles
templates.env.globals["nb_a_verifier"] = lambda: db.nb_a_verifier()
templates.env.globals["nb_import_a_confirmer"] = lambda: db.nb_import_a_confirmer()
templates.env.globals["nb_evaluations_proches"] = lambda: db.nb_evaluations_proches()
templates.env.globals["nb_cartes_a_revoir"] = lambda: db.nb_cartes_a_revoir(nouvelles_max=profil.nouvelles_max((moi() or {}).get("id")))
templates.env.globals["installation_a_faire"] = installation.a_faire
templates.env.globals["turnstile_requis"] = turnstile.requis   # captcha par Internet (_turnstile.html)
templates.env.globals["turnstile_cle"] = turnstile.cle_site
templates.env.globals["mdp_par_defaut"] = lambda: bool((moi() or {}).get("mdp_defaut"))
templates.env.globals["moi"] = moi
templates.env.globals["generations_actives"] = lambda: db.generations(moi()["id"]) if moi() else {}
templates.env.globals["voir_en_tant_que"] = apercu_en_cours   # « Voir en tant que » en cours (bandeau de base.html)
templates.env.globals["apparence"] = lambda: apparence.lire(moi())   # thème et style du compte (base.html)
templates.env.globals["rubriques"] = apparence.RUBRIQUES
templates.env.globals["apparence_icone"] = apparence.icone_png
templates.env.globals["mon_profil"] = lambda: profil.lire((moi() or {}).get("id"))   # préférences de révision
templates.env.globals["peut"] = lambda droit: comptes.peut(moi(), droit)
templates.env.globals["peut_chercher"] = lambda: bool(recherche_globale.rubriques(moi()))   # loupe de l'en-tête
templates.env.globals["fonction_active"] = fonctions.active   # fonctionnalité allumée par l'admin (fonctions.py)
# Boutons Public / Privé : seulement s'il y a d'autres comptes, et sur ses propres éléments
templates.env.globals["partage_possible"] = lambda: bool(moi()) and db.plusieurs_comptes()
templates.env.globals["a_moi"] = lambda element: bool(moi()) and element.get("compte_id", moi()["id"]) == moi()["id"]
templates.env.globals["est_admin"] = lambda: comptes.est_admin(moi())
templates.env.globals["paris_tz"] = pronote.PARIS
templates.env.globals["contact"] = (os.environ.get("CLAUNOTE_CONTACT") or "").strip()   # mentions légales
templates.env.globals["disque_admin"] = lambda: disque.etat() if comptes.est_admin(moi()) else None
templates.env.globals["disque_alerte"] = lambda: (disque.etat() or {}).get("niveau") in ("attention", "critique")
templates.env.globals["nb_mises_a_jour"] = maj.disponibles
templates.env.globals["nb_erreurs_nouvelles"] = lambda: (_sans_erreur(db.erreurs_compter) or {}).get("nouveaux", 0) \
    if comptes.est_admin(moi()) else 0
templates.env.globals["nb_actualites"] = lambda: db.nb_actualites_nouvelles()


def alerte_urgente() -> dict | None:
    """Pop-up sur les autres pages (base.html) : l'alerte « ! » la plus récente pas encore vue, et combien d'autres.
    Les reprises d'un même événement comptent pour une. Une panne de base ne casse jamais la page."""
    try:
        liste = db.alertes_a_montrer()
    except Exception as e:
        print(f"alerte urgente : {e}", flush=True)
        return None
    if not liste:
        return None
    a = liste[0]
    histoires = {x["evenement"] or f"#{x['id']}" for x in liste}
    d = a["publie_le"].astimezone(pronote.PARIS)
    jour = (dt.datetime.now(pronote.PARIS).date() - d.date()).days
    return {"id": a["id"], "ids": [x["id"] for x in liste], "titre": a["titre_ia"] or a["titre"],
            "resume": a["pourquoi"] or "", "source": a["source"] or "",
            "quand": ("hier à " if jour == 1 else "" if jour <= 0 else d.strftime("%d/%m à ")) + d.strftime("%H:%M"),
            "autres": len(histoires) - 1, "url": f"/actualites?article={a['id']}#a{a['id']}"}


templates.env.globals["alerte_urgente"] = alerte_urgente
templates.env.globals["nb_alertes_securite"] = securite.nb_nouvelles_alertes
templates.env.globals["nb_demandes_ia"] = lambda: demandes_ia.nb_en_attente() if comptes.est_admin(moi()) else 0
templates.env.globals["nb_duels_a_jouer"] = lambda: db.nb_duels_a_jouer(moi()["id"]) if moi() and db.plusieurs_comptes() else 0
# Page d'une révision ou d'une campagne : la demande d'un compte sans forfait attend-elle l'admin ?
templates.env.globals["attend_admin"] = lambda e: demandes_ia.attend_admin(e, comptes.peut_claude((e or {}).get("compte_id")))
templates.env.filters["note"] = pronote.libelle_note
_matieres_cours: dict[tuple, tuple[float, list[str]]] = {}   # contexte du compte → (instant, ses matières)


def matiere_lisible(nom_pronote: str | None) -> str:
    """« ADMINISTRATION DES SYSTEMES ET DES RESEAUX » → « Réseaux » (nom de tes cours), sinon en minuscules."""
    if not nom_pronote:
        return ""
    pour = db.contexte_compte()   # db.matieres() dépend du compte : jamais les matières d'un autre
    le, noms = _matieres_cours.get(pour, (None, []))
    if le is None or time.monotonic() - le > 60:
        noms = db.matieres()
        _matieres_cours[pour] = (time.monotonic(), noms)
    trouve = pronote.trouver_matiere(nom_pronote, noms)
    if trouve:
        return trouve
    return nom_pronote[:1] + nom_pronote[1:].lower() if nom_pronote.isupper() else nom_pronote


templates.env.filters["matiere"] = matiere_lisible


def quand(iso: str | None) -> str:
    """« 2026-10-26T11:25+01:00 » → « aujourd'hui à 11 h 25 » ou « lun. 26/10 à 11 h 25 »."""
    try:
        d = dt.datetime.fromisoformat(iso) if iso else None
    except ValueError:
        d = None
    if d is None:
        return iso or ""
    d = d.replace(tzinfo=pronote.PARIS) if d.tzinfo is None else d.astimezone(pronote.PARIS)  # sans fuseau : Paris
    heure = _heure_fr(d)
    return f"aujourd'hui à {heure}" if " à " not in heure else heure


templates.env.filters["quand"] = quand
templates.env.globals["appareil_par_defaut"] = appareils.par_defaut
templates.env.filters["depuis"] = connexions.depuis
templates.env.globals["en_ligne"] = connexions.en_ligne
templates.env.globals["derniere_fois"] = connexions.derniere_fois
templates.env.filters["paris"] = lambda d: d.astimezone(pronote.PARIS).strftime("%d/%m/%Y %H:%M") if d else ""
templates.env.filters["jour_iso"] = dt.date.fromisoformat
templates.env.filters["instant_iso"] = dt.datetime.fromisoformat
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
EXTENSIONS = importation.DOCUMENTS


def surligner(extrait: str | None) -> Markup:
    """Échappe l'extrait de recherche puis rétablit seulement les <b> de ts_headline."""
    # Sans la mise en forme Markdown du cours (« ## Titre », puces) : un extrait se lit d'une traite
    # En début de ligne seulement, avant de recoller les lignes : « Réforme de 2024. » et « a - b » restent entiers
    texte = re.sub(r"^\s*(?:(?:#{1,6}|[-*+>]|\d{1,2}\.)\s+)+", "", extrait or "", flags=re.M)
    texte = html.escape(re.sub(r"\s+", " ", texte).strip())
    return Markup(texte.replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>"))


templates.env.filters["surligner"] = surligner
# Extraits des passages : les mots trouvés sont entre ** (ts_headline), rendus en gras
templates.env.filters["surligner_md"] = lambda extrait: surligner(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", extrait or ""))


@rendus.garde(16 * 1024 * 1024)   # ne dépend que du texte : rendus.py
def rendu_markdown(texte: str | None) -> str:
    # Formules mises à l'abri du Markdown, puis rendues par KaTeX dans le navigateur (voir formules.py)
    # Schémas (blocs ```dot / ```svg) dessinés ici en SVG, les mêmes que dans le PDF (voir schemas.py)
    # Listes et tableaux collés au texte décollés (sinon une ligne qui suit un tableau en devient une rangée)
    texte, figures = schemas.proteger(revision.aerer_listes(texte or ""))
    texte, maths = formules.proteger(texte)
    # Le HTML brut éventuel de la transcription est neutralisé avant le rendu
    texte = texte.replace("&", "&amp;").replace("<", "&lt;")
    rendu = formules.restaurer(markdown.markdown(texte, **balises.OPTIONS_MARKDOWN), maths)
    rendu = balises.restaurer(rendu)   # <br> dans une case de tableau, <u> souligné, <sub>/<sup> (seules balises permises)
    rendu = schemas.code_lisible(rendu)   # « a < b » dans du code : affiché tel quel, pas « &lt; »
    rendu = code_couleur.colorer(rendu)   # ```bash, ```cisco… en couleur (Pygments, voir code_couleur.py)
    return schemas.restaurer(liens_surs(rendu), figures)


SCHEMA_URL = re.compile(r"^\s*([a-z][a-z0-9+.\-]*)\s*:", re.I)
ATTRIBUT_URL = re.compile(r'\b(href|src)="([^"]*)"', re.I)


def liens_surs(rendu: str) -> str:
    """Liens du Markdown (écrit par l'IA à partir des scans) : http(s), mailto ou relatifs, jamais javascript:."""
    def sur(m):
        brut = html.unescape(m.group(2))
        brut = "".join(c for c in brut if ord(c) > 32)   # « java\tscript: » est lu « javascript: » par le navigateur
        schema = SCHEMA_URL.match(brut)
        if schema and schema.group(1).lower() not in ("http", "https", "mailto"):
            return f'{m.group(1)}="#"'
        return m.group(0)
    return ATTRIBUT_URL.sub(sur, rendu)


# Texte simple (questions de quiz, flashcards) avec des formules $…$
templates.env.filters["maths"] = formules.en_ligne
templates.env.filters["schema"] = schemas.figure


def avec_sources(rendu: str, reperes: dict, web: list[dict] | None = None) -> Markup:
    """Transforme les repères [D1] du texte en liens vers le cours d'origine, [W1] vers la page web,
    et [IA] (ajouté par l'IA, pas dans les cours) en étiquette visible."""
    pages = {w["repere"]: w["url"] for w in web or []}

    def lien(m):
        if m.group(1).startswith("W"):
            url = pages.get(m.group(1))
            return (f'<a class="web" href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">'
                    f'[{m.group(1)}]</a>') if url else m.group(0)
        doc_id = reperes.get(m.group(1))
        if doc_id and not _ouvrable(int(doc_id)):   # sans le droit « Cours » (ou « Notes ») : le repère, sans lien qui refuse
            return m.group(0)
        if doc_id and int(doc_id) < 0:   # une note de l'élève (notes.comme_passage), pas un cours
            return f'<a href="/notes/{-int(doc_id)}" class="repere-note">[{m.group(1)}]</a>'
        return f'<a href="/doc/{doc_id}">[{m.group(1)}]</a>' if doc_id else m.group(0)
    rendu = re.sub(r"\[([DW]\d+)\]", lien, rendu)
    return Markup(re.sub(r"\[IA\]", HORS_COURS, rendu))


def _ouvrable(source_id: int) -> bool:
    """Le compte connecté peut-il ouvrir cette source ? (cours, ou note si négatif)"""
    return moi() is None or comptes.peut(moi(), "notes" if source_id < 0 else "bibliotheque")


def lien_source(source_id) -> str:
    """Lien d'un repère [Dn] : le cours, ou la note (identifiant négatif) ; vide : il n'a pas le droit de l'ouvrir."""
    i = int(source_id)
    if not _ouvrable(i):
        return ""
    return f"/notes/{-i}" if i < 0 else f"/doc/{i}"


templates.env.filters["lien_source"] = lien_source
HORS_COURS = '<span class="ajout-ia" title="Ajouté par l\'IA : ce n\'est pas dans tes cours">pas dans tes cours</span>'
templates.env.globals["HORS_COURS"] = Markup(HORS_COURS)


# --- Connexion --------------------------------------------------------------

def _suite_sure(suite: str) -> str:
    # Uniquement un chemin du site : pas de redirection vers un autre domaine
    # (ni caractère de contrôle : le navigateur retire tabulations et retours, « /\t/x.fr » deviendrait « //x.fr »)
    return suite if (suite.startswith("/") and not suite.startswith("//") and "\\" not in suite
                     and not any(ord(c) < 32 or ord(c) == 127 for c in suite)) else "/"


def _echec_code(request: Request, compte: dict, res: dict, type_: str) -> tuple[str, bool]:
    """Message d'un code 2FA refusé (cadenas admin ou connexion) ; noté, alerte et déconnexion au besoin."""
    quoi = "admin" if type_ == "code_admin" else "2FA"
    if res.get("sans_code"):
        return "Double authentification pas encore configurée : Réglages → Compte.", False
    if res.get("illisible"):
        securite.noter(type_ + "_echec", request, f"{compte['identifiant']} : secret 2FA illisible (clé de chiffrement "
                                                  "/secrets/claunote.key perdue ou changée)")
        return ("Ton code ne peut plus être vérifié : la clé de chiffrement du site a changé. "
                + (f"Sur la VM : {verrou.COMMANDE} {compte['identifiant']}" if comptes.est_admin(compte)
                   else "Demande à l'admin de réinitialiser ta double authentification.")), False
    if not res["tente"]:
        return f"Code bloqué après trop d'erreurs : réessaie dans {(res['bloque'] + 59) // 60} min.", False
    securite.echec(type_ + "_echec", request, f"{compte['identifiant']} : {res['echecs']} erreur(s) d'affilée")
    if res["deconnecte"]:
        db.deconnecter_compte(compte["id"])
        comptes.oublier(compte["id"])
        securite.noter(type_ + "_bloque", request, f"{compte['identifiant']} : {res['echecs']} erreurs, déconnecté",
                       alerte=f"{res['echecs']} mauvais codes {quoi} d'affilée sur {compte['identifiant']} : "
                              "compte déconnecté de tous ses appareils. Si ce n'est pas toi, change ton mot de passe.")
        return "Trop d'erreurs : ce compte est déconnecté de tous ses appareils.", True
    if res["bloque"]:
        securite.noter(type_ + "_bloque", request, f"{compte['identifiant']} : {res['echecs']} erreurs",
                       alerte=f"{verrou.ESSAIS} mauvais codes {quoi} d'affilée sur {compte['identifiant']} : "
                              f"code bloqué {verrou.BLOCAGE // 60} min. Si ce n'est pas toi, quelqu'un a ton mot de passe"
                              + (" ou est devant ton PC." if quoi == "admin" else "."))
        return f"Code bloqué {verrou.BLOCAGE // 60} min après {verrou.ESSAIS} erreurs.", False
    return f"Code incorrect · encore {res['restant']} essai{'s' if res['restant'] > 1 else ''} avant blocage.", False


def _cookie_session(request: Request, reponse: Response, compte: dict):
    comptes.oublier(compte["id"])
    compte = db.compte(compte["id"]) or compte   # génération et mot de passe à jour
    reponse.set_cookie(auth.COOKIE, auth.creer_session(_cle_sessions(request.app), compte), max_age=auth.DUREE,
                       httponly=True, samesite="lax", secure=_https(request))
    appareil = request.cookies.get(appareils.COOKIE)
    if appareils.par_tunnel(request.headers) and appareils.reconnu(appareil):
        # Cookie d'appareil (400 jours, maximum des navigateurs) reposé à chaque connexion : un appareil dont on se
        # sert ne redemande jamais de code
        reponse.set_cookie(appareils.COOKIE, appareil, max_age=appareils.DUREE, httponly=True, samesite="lax", secure=True)
    try:
        connexions.noter_connexion(compte["id"], request)
    except Exception:
        pass


def _https(request: Request) -> bool:
    return (request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https"
            or appareils.par_tunnel(request.headers))   # Cloudflare sert toujours le site en HTTPS


def _origine(request: Request) -> str:
    return f"{'https' if _https(request) else request.url.scheme}://{request.headers.get('host', '')}"


def _contexte_compte(request: Request, **plus) -> dict:
    host = request.headers.get("host", "")
    return {"utilisateur": (moi() or {}).get("identifiant", ""), "mdp_min": comptes.MDP_MIN,
            "cles": db.cles_du_compte(moi()["id"]) if moi() else [],   # les siennes, même avec « Tout voir »
            "cles_impossible": cles.possible(host, _https(request)), "nom_sslip": cles.nom_sslip(host),
            "hote": cles.hote(host), "appareils": appareils.du_compte(moi()["id"]),
            "code_expire": appareils.code_en_cours(moi()["id"]), "perso_max": appareils.PERSO_MAX,
            "par_tunnel": appareils.par_tunnel(request.headers), "droits_noms": {d: v[0] for d, v in comptes.DROITS.items()},
            "appareil_ici": appareils.reconnu(request.cookies.get(appareils.COOKIE)), **_double_auth(), **plus}


def _double_auth() -> dict:
    """Carte « Double authentification » de la page Compte (tous les comptes, voir verrou.py)."""
    compte = moi()
    if not compte or apercu_en_cours():
        return {"double_auth": None}
    etat_ = verrou.etat(compte["id"])
    plus: dict = {"double_auth": etat_ or "aucune", "commande_totp": verrou.COMMANDE,
                  "double_auth_admin": comptes.est_admin(compte), "double_auth_exigee": verrou.exigee(compte)}
    if etat_ == "a_confirmer":
        try:
            secret = verrou.secret_a_confirmer(compte["id"])
        except reglages.CleIndisponible:
            secret = None
        if secret:
            plus.update(totp_secret=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                        totp_qr=verrou.qr_svg(verrou.lien(secret, compte["identifiant"])))
    return plus


# --- Installation : assistant pas à pas, puis Réglages → Configuration du site (installation.py, reglages.py) -------

def _appliquer_reglages():
    """Le site prend les nouveaux réglages tout de suite ; le worker voit « reglages_version » et redémarre."""
    global INBOX_ID, ETUDES_ID
    try:
        ETUDES_ID, INBOX_ID = reglages.dossiers()
    except OSError as e:   # dossier des fichiers de la VM pas monté
        print(f"dossiers du stockage illisibles : {e}", flush=True)
    agent.rafraichir_env()


def _json_ou_rien(texte):
    try:
        return json.loads(texte) if texte else None
    except ValueError:
        return None


def _page_installation(request: Request, etape: str | None, statut: int = 200, **plus):
    return templates.TemplateResponse(request, "installation.html", {
        "etape": etape, "etapes": installation.ETAPES, "noms": installation.NOMS,
        "precedente": installation.precedente(etape) if etape else None,
        "r": reglages.etat(), "stockages": reglages.STOCKAGES, "stockage": reglages.stockage(),
        "kdrive_ok": reglages.stockage_pret(), "fichiers_dir": str(stockage_local.dossier()),
        "copie_kdrive": _json_ou_rien(db.etat_valeur("copie_kdrive")), "sauvegarde_kdrive": kdrive_seul.etat_sauvegarde(), "disque": disque.etat(), "besoins": disque.BESOINS,
        "besoin_total": disque.BESOIN_INSTALLATION, "tunnel_actif": maj.tunnel_actif(), "tunnel_env": maj.tunnel_par_env(), "maj_present": maj.present(),
        "analyse": local.reglages(), "compte_admin": db.compte(moi()["id"]), "a_faire": installation.a_faire(),
        "turnstile_actif": turnstile.actif(), "supervision_active": cloudflare.actif(),
        "hote_public": cles.hote(request.headers.get("host", "")) if appareils.par_tunnel(request.headers) else None,
        "pronote_rythme": _sans_erreur(pronote.intervalle_verification, 30),
        "pronote_choix": [(m, _duree_min(m)) for m in pronote.VERIF_CHOIX],
        **plus}, status_code=statut)


def _duree_min(m: int) -> str:
    return f"{m} min" if m < 60 else (f"{m // 60} h" if m % 60 == 0 else f"{m // 60} h {m % 60:02d}")


def _noter_reglage(request: Request, quoi: str):
    securite.noter("reglage", request, quoi, alerte=f"Réglage de l'installation changé sur le site : {quoi}.")


def _retour_comptes(message: str, compte_id: int | None = None) -> RedirectResponse:
    """Retour à la liste, ou à la page du compte concerné."""
    return RedirectResponse(f"/comptes{'/' + str(compte_id) if compte_id else ''}?" + urlencode({"message": message}),
                            status_code=303)


# --- Bibliothèque ----------------------------------------------------------

def _premiere_page(compte: dict | None) -> str:
    """Page d'arrivée (plus de page « Aujourd'hui ») : celle choisie dans Apparence, sinon Actualités, sinon la
    première rubrique permise."""
    if choisie := _sans_erreur(lambda: apparence.accueil(compte, comptes.peut), None):
        return choisie
    for url, droit in (("/actualites", "actualites"), ("/bibliotheque", "bibliotheque"), ("/reviser", "reviser"),
                       ("/agenda", "agenda"), ("/notes", "notes")):
        if comptes.peut(compte, droit):
            return url
    return "/reglages"


@app.get("/")
def accueil(request: Request):
    return RedirectResponse(_premiere_page(getattr(request.state, "compte", None)), status_code=303)


def _nb_cours_total() -> int:
    try:
        return db.nb_documents()
    except Exception:
        return 0


templates.env.globals["nb_cours_total"] = _nb_cours_total


# --- Réglages : une seule page qui mène à tout -----------------------------------

def _sans_erreur(f, defaut=None):
    try:
        return f()
    except Exception:
        return defaut


def _page_carte_mentale(request: Request, texte: str, titre: str, retour: str) -> HTMLResponse:
    racine, branches = carte_mentale.arbre(texte, titre)
    return templates.TemplateResponse(request, "carte_mentale.html", {
        "racine": racine, "branches": branches, "titre": titre, "retour": retour})


APERCUS = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image", ".gif": "image",
           ".txt": "texte", ".md": "texte"}


def genre_apercu(nom: str | None) -> str | None:
    """pdf, image ou texte si le navigateur sait l'afficher ; None pour Word, PowerPoint, Excel, HEIC…"""
    return APERCUS.get(PurePosixPath(nom or "").suffix.lower())


def _servir(kdrive_id: int, nom: str) -> FileResponse:
    """Affiché dans le navigateur s'il sait le lire ; sinon téléchargé (jamais ouvert de force dans la page)."""
    with ou_disparu(nom):
        return _reponse_fichier(kdrive_id, nom)


def _reponse_fichier(kdrive_id: int, nom: str) -> FileResponse:
    kd = KDrive.from_env()
    media = mimetypes.guess_type(nom)[0] or "application/octet-stream"
    if genre_apercu(nom) == "texte":
        media = "text/plain; charset=utf-8"
    disposition = {"media_type": media, "content_disposition_type": "inline" if genre_apercu(nom) else "attachment",
                   "filename": PurePosixPath(nom).name}
    if kdrive_seul.actif() and isinstance(kd, KDrive):
        # « kDrive seul » : un cours déjà ouvert est relu sur la VM (kDrive vérifie seulement qu'il n'a pas changé)
        return FileResponse(kdrive_seul.en_cache(kd, kdrive_id, nom), **disposition)
    tmp = Path(tempfile.mkdtemp())
    try:
        chemin = kd.download(kdrive_id, tmp / PurePosixPath(nom).name)
    except BaseException:   # rien à servir : le dossier temporaire ne doit pas s'accumuler
        _nettoyer(tmp)
        raise
    return FileResponse(chemin, **disposition, background=BackgroundTask(lambda: _nettoyer(tmp)))


def _nettoyer(dossier: Path):
    for f in dossier.iterdir():
        f.unlink()
    dossier.rmdir()


GROS_FICHIER = 32 * 1024 * 1024


def _envoyer_inbox(fichiers: list[UploadFile], niveau: str, matiere: str, compte_id: int) -> tuple[list, list]:
    """Fichiers dans l'inbox (sous-dossiers gardés), notés au compte qui dépose ; (envoyés, ignorés)."""
    kd = KDrive.from_env()
    dossiers_kdrive: dict[tuple, int] = {}
    envoyes, ignores = [], []
    for f in fichiers:
        parts = [p for p in PurePosixPath((f.filename or "").replace("\\", "/")).parts if p not in ("", ".", "..", "/")]
        if not parts:
            continue
        chemin = ([niveau] if niveau else []) + ([matiere] if matiere else []) + parts
        if (PurePosixPath(parts[-1]).suffix.lower() not in EXTENSIONS
                or any(p.lower() in importation.DOSSIERS_INUTILES for p in parts[:-1])
                or parts[-1].lower() in importation.SYSTEME_NOMS or parts[-1].startswith(("~$", "._"))):
            ignores.append("/".join(parts))
            continue
        dossiers = tuple(chemin[:-1])
        if dossiers not in dossiers_kdrive:
            dossiers_kdrive[dossiers] = kd.ensure_path(INBOX_ID, list(dossiers))
        f.file.seek(0, 2)
        taille = f.file.tell()
        f.file.seek(0)
        if taille > GROS_FICHIER:  # scan d'une année entière : envoyé par morceaux, pas en mémoire
            envoi = kd.upload_flux(dossiers_kdrive[dossiers], chemin[-1], f.file, taille)
        else:
            envoi = kd.upload(dossiers_kdrive[dossiers], chemin[-1], f.file.read(), conflict="rename")
        if isinstance(envoi, dict) and envoi.get("id"):   # le worker donnera le document à ce compte
            db.noter_depot(envoi["id"], compte_id, parts[-1])
        envoyes.append("/".join(chemin))
    if envoyes:
        db.demander_scan()
    return envoyes, ignores


ERREURS = [  # motif dans le message technique → explication et conseil
    (r"limit|429", "La limite de ton forfait Claude était atteinte.", "Réessaie plus tard : ça repartira tout seul."),
    (r"trop long", "L'analyse a pris plus de 30 minutes.",
     "Document très long ? Découpe le PDF en plusieurs fichiers, ou classe-le à la main."),
    (r"illisible|zip|aucun texte", "Le fichier est abîmé, protégé ou vide.",
     "Ouvre-le pour vérifier ; s'il est inutile, supprime-le, sinon classe-le à la main."),
    (r"JSON|pas de JSON", "Claude n'a pas réussi à lire le document.",
     "Scan flou, page blanche ou photo de travers ? Réessaie, ou classe-le à la main."),
]


def explication_erreur(message: str | None) -> tuple[str, str]:
    for motif, explication, conseil in ERREURS:
        if re.search(motif, message or "", re.I):
            return explication, conseil
    return "L'analyse a échoué.", "Réessaie ; si ça recommence, classe-le à la main ou mets-le hors cours."


templates.env.filters["explication_erreur"] = explication_erreur


def _supprimer(doc_id: int) -> bool:
    """Oubli en base tout de suite ; le worker envoie scan et transcription à la corbeille kDrive
    (récupérables 30 jours), et réessaie si kDrive est en panne : aucun fichier n'est oublié."""
    doc = db.document(doc_id)
    if doc is None:
        return False
    db.mettre_a_la_corbeille([f for f in (doc["kdrive_id"], doc["kdrive_md_id"], doc.get("variante_kdrive_id")) if f])
    db.depot_supprime(doc["kdrive_id"])   # jamais rangé (lecture impossible) : il serait revenu « en attente d'analyse »
    db.supprimer(doc_id)
    return True


MAX_PIECES = 8                      # fichiers joints à une révision ou une campagne
MAX_PIECE = 20 * 1024 * 1024        # par fichier
templates.env.globals.update(max_pieces=MAX_PIECES, max_mo=MAX_PIECE // 1024 // 1024)


def _notes_citees(reperes: dict) -> list[tuple[str, dict]]:
    """(repère, note) des notes lues par une révision : les siennes et les publiques des autres."""
    ids = {r: -int(i) for r, i in (reperes or {}).items() if int(i) < 0}
    par_id = {n["id"]: n for n in db.notes_lisibles(list(ids.values()))} if ids else {}
    return [(r, par_id[i]) for r, i in ids.items() if i in par_id]


def _pdf(contenu: bytes, nom: str, telecharger: bool) -> Response:
    mode = "attachment" if telecharger else "inline"
    return Response(contenu, media_type="application/pdf", headers={
        "Content-Disposition": f"{mode}; filename*=UTF-8''{quote(nom)}", "Cache-Control": "private, max-age=60"})


# --- Campagnes ----------------------------------------------------------------

def _rang_niveau(niveau: str) -> int:
    return NIVEAUX.index(niveau) if niveau in NIVEAUX else -1


def _claude_en_pause() -> str | None:
    """Pourquoi l'IA ne peut pas répondre en ce moment (limite du forfait, jeton refusé), ou None."""
    c = etat_service()["claude"]
    if c["etat"] == "limite":
        quand = f" (reprise vers {_heure_fr(c['jusqu_a'])})" if c["jusqu_a"] else ""
        return f"limite de ton forfait Claude atteinte{quand}"
    if c["etat"] == "connexion":
        return "Claude refuse le jeton du forfait"
    return None


def _contexte_message(m: dict) -> dict:
    rendu = avec_sources(rendu_markdown(m["contenu"]), m["reperes"], m["sources_web"]) if m["contenu"] else ""
    return {"m": m, "rendu": rendu, "noms": modeles.NOMS}


templates.env.globals["contexte_message"] = _contexte_message


templates.env.globals["analyses_en_pause"] = lambda: db.etat_valeur("analyses_pause") == "oui"


# --- Matières en double (matieres.py) -----------------------------------------

def _propositions_matieres() -> tuple[list[dict], list[dict]]:
    comptes = db.matieres_par_annee()
    toutes: dict[str, int] = defaultdict(int)
    for r in comptes:
        toutes[r["matiere"]] += r["n"]
    return comptes, matieres.proposer(comptes, toutes, db.matieres_distinctes())


templates.env.globals["nb_matieres_en_double"] = lambda: len(_propositions_matieres()[1])


GARDER, AUTRE = "__garder__", "__autre__"


# --- PWA (appli installable) -------------------------------------------------

STATIC = Path(__file__).parent / "static"


@app.get("/vivant")
def vivant():
    """Le site répond et joint la base : vérifié par le service maj juste après une mise à jour (sinon, retour
    automatique à la version d'avant). Rien d'autre n'est dit : ni version, ni détail d'erreur."""
    try:
        with db.connect() as c:
            c.execute("SELECT 1")
    except Exception:
        return Response("base injoignable", status_code=503, media_type="text/plain")
    return Response("ok", media_type="text/plain")


@app.get("/manifest.webmanifest")
def manifeste():
    """Le manifeste, avec l'icône choisie par le compte (Réglages → Apparence). Propre à chacun : jamais gardé
    en cache partagé (Cloudflare)."""
    donnees = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    ap = _sans_erreur(lambda: apparence.lire(moi()), None)
    if ap and ap.get("icone", "claunote") != "claunote":
        for icone in donnees.get("icons", []):
            if icone.get("type") == "image/png" and icone.get("sizes") in ("192x192", "512x512"):
                icone["src"] = apparence.icone_png(ap, int(icone["sizes"].split("x")[0]))
        donnees["icons"] = [i for i in donnees["icons"] if i.get("type") == "image/png"]   # pas le papillon SVG d'origine
    return Response(json.dumps(donnees, ensure_ascii=False), media_type="application/manifest+json",
                    headers={"Cache-Control": "private, no-cache"})


@app.get("/sw.js")
def service_worker():
    # Servi à la racine pour contrôler tout le site
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


def adresse_https() -> str | None:
    hote = os.environ.get("CLAUNOTE_HOTE", "").strip()
    port = os.environ.get("HTTPS_PORT", "443").strip()
    return f"https://{hote}{'' if port == '443' else ':' + port}" if hote else None


def typo(texte: str | None) -> str:
    """Espace insécable là où le français l'exige : une ligne ne commence plus jamais par « : » ou « ? », et un guillemet
    ne reste pas seul. À l'affichage seulement (le texte gardé, cherché ou envoyé à l'IA n'est pas touché)."""
    return re.sub(r"(?<=«) | (?=[:;?!»%€](?:\W|$))", "\u00a0", texte or "")


templates.env.filters["typo"] = typo


def marquer(texte: str | None, q: str = "") -> Markup:
    """Échappe le texte et surligne (<mark>) les mots cherchés, sans tenir compte des accents ni de la casse."""
    texte = texte or ""
    if not q:   # le cas de toutes les listes sans recherche
        return Markup(html.escape(texte))
    mots = [m.strip('"') for m in re.findall(r'-?"[^"]+"|-?\S+', q or "")
            if not m.startswith("-") and m.lower() not in {"or", "ou"}]
    motifs = []
    for m in sorted({m for m in mots if len(m) >= 2}, key=len, reverse=True):
        base = "".join(c for c in unicodedata.normalize("NFD", m.lower()) if unicodedata.category(c) != "Mn")
        motifs.append("".join(VARIANTES.get(c, re.escape(c)) for c in base))
    if not motifs:
        return Markup(html.escape(texte))
    # Découpé AVANT d'échapper (sinon « am » coupait « &amp; ») : les morceaux impairs sont les mots trouvés
    morceaux = re.split("(" + "|".join(motifs) + ")", texte, flags=re.I)
    return Markup("".join(f"<mark>{html.escape(x)}</mark>" if i % 2 else html.escape(x) for i, x in enumerate(morceaux)))


VARIANTES = {"a": "[aàâäáã]", "c": "[cç]", "e": "[eéèêë]", "i": "[iîïíì]", "o": "[oôöóò]", "u": "[uùûüú]", "y": "[yÿý]",
             "n": "[nñ]"}
templates.env.filters["marquer"] = marquer


def _duree_txt(secondes: int | None) -> str:
    if not secondes:
        return ""
    h, m = divmod(round(secondes / 60), 60)
    return f"{h} h {m:02d}" if h else f"{max(m, 1)} min"


templates.env.filters["duree"] = _duree_txt


def _entier_ou_rien(v: str | None) -> int | None:
    """Un filtre vide (« Toutes », « Tous ») ou illisible = pas de filtre, jamais une erreur brute."""
    try:
        return int((v or "").strip()) or None
    except ValueError:
        return None


@app.get("/generations")
def generations_en_cours(suivies: str = ""):
    """Logo animé (base.html) : les créations IA du compte en cours, et parmi `suivies` celles finies depuis.
    Toujours le compte de la requête (« Voir en tant que » : celui qu'on regarde), jamais ceux des autres."""
    compte = moi()
    if not compte:
        return JSONResponse({"actives": [], "finies": [], "quoi": {}})
    cles = [c for c in suivies.split(",") if c][:50]
    return JSONResponse(db.generations(compte["id"], cles), headers={"Cache-Control": "no-store"})


@app.get("/evenements")
async def evenements(request: Request):
    """Flux SSE des pages ouvertes (temps_reel.py) : « maj » quand une création ou une analyse du compte change
    d'état. Toujours le compte de la requête (« Voir en tant que » : celui qu'on regarde)."""
    compte = moi()
    if not compte:
        return Response(status_code=204)   # 204 : le navigateur arrête de se reconnecter
    return StreamingResponse(temps_reel.flux(compte["id"], request.is_disconnected), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store, no-transform",   # no-transform : ni Cloudflare ni Caddy ne le
                                      "X-Accel-Buffering": "no"})                    # compressent (ce qui le retiendrait)


# --- Notes : prise de notes par matière, par cours, ou libres (notes.py) ------------------------------
# Privées par défaut ; seul l'auteur les modifie (même l'admin en « Tout voir » ne fait que les lire).

templates.env.filters["titre_note"] = notes.titre_affiche
templates.env.filters["extrait_note"] = notes.extrait
templates.env.filters["extrait_carte"] = notes.extrait_carte
templates.env.globals["nb_notes_archivees"] = lambda: (db.nb_notes() or {}).get("archivees", 0)


def date_note(d: dt.datetime | None) -> str:
    """« à 14:05 » aujourd'hui, « hier », sinon la date."""
    if not d:
        return ""
    d = d.astimezone(pronote.PARIS)
    jours = (dt.datetime.now(pronote.PARIS).date() - d.date()).days
    if jours == 0:
        return f"à {d:%H:%M}"
    if jours == 1:
        return "hier"
    return f"{d:%d/%m}" if d.year == dt.datetime.now(pronote.PARIS).year else f"{d:%d/%m/%Y}"


templates.env.filters["date_note"] = date_note


_JOURS_LONGS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MOIS_LONGS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
               "novembre", "décembre")


def jour_humain(d: dt.datetime) -> str:
    """« Aujourd'hui », « Hier », « lundi 7 décembre » (avec l'année si ce n'est pas celle-ci)."""
    d = d.astimezone(pronote.PARIS)
    auj = dt.datetime.now(pronote.PARIS).date()
    if d.date() == auj:
        return "Aujourd'hui"
    if (auj - d.date()).days == 1:
        return "Hier"
    texte = f"{_JOURS_LONGS[d.weekday()]} {d.day} {_MOIS_LONGS[d.month - 1]}"
    return texte if d.year == auj.year else f"{texte} {d.year}"


templates.env.globals["jour_humain"] = jour_humain


def rendu_note(texte: str | None, cochables: bool = False) -> Markup:
    return Markup(notes.cases_a_cocher(rendu_markdown(notes.marquer_cases(texte) if cochables else texte), cochables))
NOTES_PAR_GROUPE = 6   # au-delà, la section d'une matière se replie (« Voir les N autres »)
EXTRAIT_MAX = 5000


# --- Public ou privé : chacun choisit pour ses cours, matières, révisions, campagnes -----------
# Privé par défaut. Public : les autres comptes le lisent sur « Partagés », en lecture seule. « Tout voir » de
# l'admin ne change pas (il voit tout, privé compris) ; seul le propriétaire choisit, même pour l'admin.

VALEURS_VISIBILITE = {"public": True, "prive": False, "matiere": None}


ELEMENTS_VISIBILITE = {"documents": ("Ce cours", False), "notes": ("Cette note", True), "revisions": ("Cette révision", True),
                       "campagnes": ("Cette campagne", True)}   # (nom, féminin)


def message_visibilite(nom: str, public: bool, feminin: bool = True) -> str:
    """« Anglais est maintenant publique » : dit ce qui a changé et dans quel sens."""
    return f"{nom} est maintenant {('publique' if feminin else 'public') if public else ('privée' if feminin else 'privé')}"


def _visibilite(table: str, element_id: int, valeur: str, suite: str) -> RedirectResponse:
    if valeur not in VALEURS_VISIBILITE or (valeur == "matiere" and table != "documents"):
        raise HTTPException(400)
    if not db.changer_visibilite(table, element_id, VALEURS_VISIBILITE[valeur]):
        raise HTTPException(404)   # pas à ce compte (ou n'existe pas)
    nom, feminin = ELEMENTS_VISIBILITE[table]
    texte = (f"{nom} suit maintenant sa matière" if valeur == "matiere"
             else message_visibilite(nom, valeur == "public", feminin))
    return _fait(RedirectResponse(_suite_sure(suite), status_code=303), texte)


# Les pages, par onglet (A2) : importées ici pour enregistrer leurs routes sur `app`. En dernier : elles
# prennent dans ce module le socle défini plus haut (app, templates, moi()…).
from claunote.pages import (acces, actualites as _actualites, administration, agenda, cours, notes as _notes, ranger,  # noqa: E402,F401
                            reglages as _reglages, reviser)
