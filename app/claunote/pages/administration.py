"""Administration : comptes, demandes IA, sécurité, serveur (état, analyses, mise à jour), installation.

Routes découpées de main.py (A2). Le socle du site (app, templates, moi(), middlewares) reste dans main.py.
"""
import base64
import datetime as dt
import html
import os
from collections.abc import Callable
from urllib.parse import urlencode
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from claunote import apercu, appareils, auth, cloudflare, comptes, cursus, db, demandes_ia, disque, erreurs, fonctions, installation, kdrive_seul, local, main, maj, modeles, notifications, plafond, pronote, raccourci, reglages, ressources, restauration, resultats, sante, securite, stockage_local, turnstile, verrou
from claunote.kdrive import KDrive

from claunote.main import (_appliquer_reglages, _cle_sessions, _cookie_session, _heure_fr, _https, _instant, _navigation_interne, _noter_reglage, _origine, _page_installation, _premiere_page, _refus_apercu, _retour_comptes, _sans_erreur, _suite_sure, apercu_en_cours, app, etat_service, moi, templates)


@app.get("/installation")
def installation_debut():
    return RedirectResponse("/installation/disque", status_code=303)


@app.get("/installation/{etape}", response_class=HTMLResponse)
def installation_etape(request: Request, etape: str):
    if etape not in installation.NOMS:
        raise HTTPException(404)
    return _page_installation(request, etape)


def _etape_compte(request: Request, form: FormData) -> tuple[str | None, str | None]:
    """(message, erreur). Nouveau mot de passe obligatoire tant que c'est encore admin / claunote."""
    compte = db.compte(moi()["id"])
    identifiant = (form.get("identifiant") or compte["identifiant"]).strip().lower()
    mdp, confirmation = form.get("mot_de_passe") or "", form.get("confirmation") or ""
    if identifiant != compte["identifiant"]:
        erreur = comptes.verifier_identifiant(identifiant)
        if erreur:
            return None, erreur
    if mdp or compte.get("mdp_defaut"):
        erreur = comptes.verifier_mot_de_passe(mdp, confirmation, identifiant)
        if erreur:
            return None, erreur
    if identifiant != compte["identifiant"] and not db.renommer_compte(compte["id"], identifiant):
        return None, "Cet identifiant est déjà pris."
    db.maj_compte(compte["id"], nom=(form.get("nom") or "").strip()[:60] or None)
    if mdp:
        comptes.changer_mot_de_passe(compte["id"], mdp)
        securite.noter("mot_de_passe", request, f"choisi dans l'assistant d'installation ({identifiant})", alerte=True)
    comptes.oublier(compte["id"])
    reglages.ecrire("CLAUNOTE_CONTACT", (form.get("contact") or "").strip()[:200], compte["id"])
    return "Compte enregistré.", None


def _etape_stockage(request: Request, form: FormData, action: str) -> tuple[str | None, str | None, dict]:
    """kdrive : tout sur kDrive ; local : tout sur la VM ; les_deux : sur la VM + copie de Etudes/ sur kDrive."""
    choix = form.get("stockage") or "kdrive"
    if choix not in reglages.STOCKAGES:
        return None, "Choix de stockage inconnu.", {}
    if choix != reglages.stockage():
        with db.sans_compte():
            deja = db.nb_documents()
        if deja:   # leurs fichiers sont là où ils ont été rangés : changer les rendrait introuvables
            return None, (f"Il y a déjà {deja} document(s) rangé(s) avec « {reglages.STOCKAGES[reglages.stockage()]} » : "
                          "changer de stockage les rendrait introuvables. Ce choix se fait à l'installation."), {}
    compte_id = moi()["id"]
    if choix == "local":
        if action == "tester":
            d = disque.etat(str(stockage_local.dossier()))
            return (d["phrase"] if d else "Espace du dossier des fichiers inconnu."), None, {}
        try:
            stockage_local.Local.from_env()   # crée Inbox, Etudes et la corbeille
        except OSError as e:
            return None, f"Dossier des fichiers inutilisable ({stockage_local.dossier()}) : {e}", {}
        reglages.ecrire("STOCKAGE", choix, compte_id)
        _noter_reglage(request, "fichiers sur la VM")
        return f"Fichiers sur la VM, dans {stockage_local.dossier()}.", None, {}
    jeton = installation.secret_ou_garde("KDRIVE_TOKEN", form.get("kdrive_token"))
    ids = {}
    for cle, nom in (("KDRIVE_ID", "Numéro du kDrive"), ("KDRIVE_ETUDES_ID", "Dossier des cours"),
                     ("KDRIVE_INBOX_ID", "Dossier inbox")):
        ids[cle], erreur = installation.nombre(form.get(cle.lower()), nom)
        if erreur:
            return None, erreur, {}
    if choix == "les_deux":
        ids.pop("KDRIVE_INBOX_ID")   # les scans arrivent sur la VM : kDrive ne garde que la copie
    if not jeton or not ids["KDRIVE_ID"]:
        return None, "Il faut le jeton API et le numéro du kDrive.", {}
    if action == "creer_dossiers":
        try:
            etudes, inbox = reglages.creer_dossiers_kdrive(jeton, ids["KDRIVE_ID"])
        except Exception as e:
            return None, f"kDrive refuse : {str(e)[:200]}", {}
        ids["KDRIVE_ETUDES_ID"] = str(etudes)
        if "KDRIVE_INBOX_ID" in ids:
            ids["KDRIVE_INBOX_ID"] = str(inbox)
    elif action == "tester":
        ok, texte, racine = reglages.tester_kdrive(jeton, ids["KDRIVE_ID"], *(int(v) for k, v in ids.items()
                                                                               if k != "KDRIVE_ID" and v))
        return (texte, None, {"racine": racine, "saisi": ids}) if ok else (None, texte, {"saisi": ids})
    if not all(ids.values()):
        return None, ("Choisis le dossier de la copie (ou « Créer les dossiers »)." if choix == "les_deux"
                      else "Choisis les deux dossiers (ou « Créer les dossiers »)."), {"saisi": ids}
    ok, texte, _ = reglages.tester_kdrive(jeton, ids["KDRIVE_ID"], *(int(v) for k, v in ids.items() if k != "KDRIVE_ID"))
    if not ok:
        return None, texte + " Rien n'a été enregistré.", {"saisi": ids}
    if choix == "les_deux":
        try:
            stockage_local.Local.from_env()
        except OSError as e:
            return None, f"Dossier des fichiers inutilisable ({stockage_local.dossier()}) : {e}", {"saisi": ids}
    reglages.ecrire("STOCKAGE", choix, compte_id)
    if (form.get("kdrive_token") or "").strip():
        reglages.ecrire("KDRIVE_TOKEN", jeton, compte_id)
    for cle, valeur in ids.items():
        reglages.ecrire(cle, valeur, compte_id)
    _noter_reglage(request, "stockage " + reglages.STOCKAGES[choix])
    cree = " Dossiers Claunote/Etudes et Claunote/Inbox prêts." if action == "creer_dossiers" else ""
    quoi = "Fichiers sur la VM, copie de sauvegarde sur kDrive toutes les heures." if choix == "les_deux" else "kDrive enregistré."
    return f"{quoi}{cree} {texte}", None, {}


def _etape_claude(request: Request, form: FormData, action: str) -> tuple[str | None, str | None]:
    saisi = (form.get("claude_token") or "").strip()
    if action == "sans_claude":
        db.etat_ecrire("analyse_locale", "toujours")
        return ("Sans Claude : les scans sont lus par les modèles locaux de la VM. Les fiches, quiz et questions "
                "demandent Claude : tu pourras ajouter le jeton plus tard ici."), None
    jeton = saisi or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    if action == "tester":
        if not jeton:
            return None, "Colle d'abord le jeton."
        ok, texte = reglages.tester_claude(jeton)
        return (texte, None) if ok else (None, texte)
    if not saisi:
        return ("Jeton gardé tel quel." if jeton else None), (None if jeton else "Colle le jeton, ou choisis « Sans Claude ».")
    if not saisi.startswith("sk-ant-"):
        return None, "Ce n'est pas un jeton Claude (il commence par sk-ant-) : refais claude setup-token."
    reglages.ecrire("CLAUDE_CODE_OAUTH_TOKEN", saisi, moi()["id"])
    _noter_reglage(request, "jeton Claude")
    return "Jeton Claude enregistré (chiffré). « Tester » vérifie qu'il marche.", None


# Page « Accès par Internet » : chaque partie est d'abord vérifiée, et rend de quoi l'enregistrer. Rien n'est écrit
# tant que toutes n'ont pas été acceptées (sinon une erreur s'affichait alors que la moitié était enregistrée).
Verifie = tuple[str, str | None, Callable[[], str] | None]   # (message, erreur, enregistrer() → suite du message)


def _turnstile(request: Request, form: FormData, action: str) -> Verifie:
    """Clés du captcha Turnstile. Clé du site vide = captcha éteint."""
    cle_site = (form.get("turnstile_site") or "").strip()
    saisi = (form.get("turnstile_secret") or "").strip()
    secret = saisi or os.environ.get("TURNSTILE_SECRET_KEY", "")
    if cle_site and not turnstile.format_ok(cle_site):
        return "", "Clé du site Turnstile : elle ressemble à 0x4AAAA… (Turnstile → ton widget).", None
    if saisi and not turnstile.format_ok(saisi):
        return "", "Clé secrète Turnstile : elle ressemble à 0x4AAAA… (Turnstile → ton widget → Clé secrète).", None
    if cle_site and not secret:
        return "", "Pour allumer le captcha, colle aussi la clé secrète Turnstile.", None
    message = ""
    if saisi or (action == "tester" and secret):
        etat, message = turnstile.tester(secret)
        if etat == "refuse":
            return "", message, None
        message = " " + message
    if action == "tester":
        return (message.strip(), None, None) if secret else ("", "Colle d'abord la clé secrète Turnstile.", None)

    def enregistrer() -> str:
        avant = turnstile.actif()
        compte_id = moi()["id"]
        if saisi:
            reglages.ecrire("TURNSTILE_SECRET_KEY", saisi, compte_id)
        reglages.ecrire("TURNSTILE_SITE_KEY", cle_site, compte_id)
        if saisi or avant != turnstile.actif():
            _noter_reglage(request, "captcha Turnstile " + ("allumé" if turnstile.actif() else "éteint"))
        if not cle_site and turnstile.actif():
            return " Le captcha reste allumé : ses clés sont aussi dans le fichier .env de la VM."
        return ""
    return message, None, enregistrer


def _supervision(request: Request, form: FormData, action: str) -> Verifie:
    """Jeton API Cloudflare en lecture seule + identifiants. Jeton vide = garder l'ancien."""
    zone = (form.get("cf_zone") or "").strip().lower()
    compte = (form.get("cf_compte") or "").strip().lower()
    saisi = (form.get("cf_jeton") or "").strip()
    jeton = saisi or os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if zone and not cloudflare.id_ok(zone):
        return "", "Identifiant de zone Cloudflare : 32 caractères (ton domaine → Vue d'ensemble → colonne « API »).", None
    if compte and not cloudflare.id_ok(compte):
        return "", "Identifiant de compte Cloudflare : 32 caractères (même endroit que l'ID de zone).", None
    if saisi and (len(saisi) > 200 or not saisi.isascii() or any(c.isspace() for c in saisi)):
        return "", "Jeton API Cloudflare : colle-le tel quel (une seule ligne, sans espace).", None
    if action == "tester_cf":
        if not (jeton and zone):
            return "", "Pour tester la supervision : colle le jeton API et l'identifiant de zone.", None
        etat, message = cloudflare.tester(jeton, zone, compte)
        return (message, None, None) if etat == "ok" else ("", message, None)
    if action == "tester":
        return "", None, None
    message = ""
    if saisi and zone:
        etat, texte = cloudflare.tester(jeton, zone, compte)
        if etat == "refuse":
            return "", texte + " Rien n'a été enregistré.", None
        message = " " + texte

    def enregistrer() -> str:
        avant = cloudflare.actif()
        compte_id = moi()["id"]
        if saisi:
            reglages.ecrire("CLOUDFLARE_API_TOKEN", saisi, compte_id)
        reglages.ecrire("CLOUDFLARE_ZONE_ID", zone, compte_id)
        reglages.ecrire("CLOUDFLARE_ACCOUNT_ID", compte, compte_id)
        if saisi or avant != cloudflare.actif():
            _noter_reglage(request, "supervision Cloudflare " + ("allumée" if cloudflare.actif() else "éteinte"))
        return ""
    return message, None, enregistrer


def _etape_cloudflare(request: Request, form: FormData, action: str = "enregistrer") -> tuple[str | None, str | None]:
    pays, erreur = installation.pays(form.get("pays"))
    if erreur:
        return None, erreur
    message_supervision, erreur, ecrire_supervision = _supervision(request, form, action)
    if erreur:
        return None, erreur
    if action == "tester_cf":
        return message_supervision, None
    message_captcha, erreur, ecrire_captcha = _turnstile(request, form, action)
    if erreur:
        return None, erreur
    if action == "tester":
        return message_captcha, None
    compte_id = moi()["id"]
    saisi = (form.get("tunnel_token") or "").strip()
    actif = form.get("tunnel") == "1"
    if actif and not (saisi or os.environ.get("CLOUDFLARE_TUNNEL_TOKEN")):
        return None, "Pour allumer le tunnel, colle son jeton (Zero Trust → Réseaux → Tunnels)."
    if not actif and maj.tunnel_par_env():   # l'éteindre ici ne tiendrait que jusqu'à la prochaine mise à jour
        return None, ("Rien n'a été enregistré : le tunnel est allumé par le fichier .env de la VM. Pour le couper, mets un # "
                      "devant la ligne COMPOSE_PROFILES (ou retire « tunnel » de cette ligne), puis lance sur la VM : "
                      "docker compose --profile tunnel stop cloudflared")
    message_supervision += ecrire_supervision()
    message_captcha += ecrire_captcha()
    if saisi:
        reglages.ecrire("CLOUDFLARE_TUNNEL_TOKEN", saisi, compte_id)
    reglages.ecrire("CLAUNOTE_PAYS", pays, compte_id)
    suite = ""
    if saisi or actif != maj.tunnel_actif():
        suite = " " + maj.tunnel(actif)
        _noter_reglage(request, "tunnel Cloudflare " + ("allumé" if actif else "éteint"))
    return "Accès par Internet enregistré." + suite + message_captcha + message_supervision, None


@app.post("/installation/{etape}", response_class=HTMLResponse)
async def installation_enregistrer(request: Request, etape: str):
    if etape not in installation.NOMS:
        raise HTTPException(404)
    form = await request.form()
    action, depuis_reglages = form.get("action") or "enregistrer", form.get("retour") == "reglages"
    if action == "quitter":
        installation.terminer()
        return RedirectResponse("/", status_code=303)
    message = erreur = None
    plus: dict = {}
    if action != "passer":
        try:
            if etape == "compte":
                message, erreur = await run_in_threadpool(_etape_compte, request, form)
            elif etape == "stockage":
                message, erreur, plus = await run_in_threadpool(_etape_stockage, request, form, action)
            elif etape == "claude":
                message, erreur = await run_in_threadpool(_etape_claude, request, form, action)
            elif etape == "cloudflare":
                message, erreur = await run_in_threadpool(_etape_cloudflare, request, form, action)
            elif etape == "fin":
                installation.terminer()
                return RedirectResponse("/", status_code=303)
        except reglages.CleIndisponible as e:
            erreur = str(e)
        _appliquer_reglages()
    reponse_page = (lambda statut=200: _page_installation(request, None if depuis_reglages else etape, statut,
                                                          message=message, erreur=erreur, section=etape, **plus))
    if erreur:
        return reponse_page(400)
    if depuis_reglages or action in ("tester", "tester_cf", "creer_dossiers", "sans_claude"):
        r = reponse_page()
    else:
        r = RedirectResponse(f"/installation/{installation.suivante(etape)}", status_code=303)
    if etape == "compte" and action != "passer":
        _cookie_session(request, r, moi())   # nouveau mot de passe : nouvelle signature de session pour cet appareil
    return r


# --- Comptes : invitations, droits, données de chacun (voir comptes.py) --------------------

# Trois pages (#200, « menu Comptes trop bordélique ») :
#   /comptes          la liste d'abord (une ligne par compte, comme Réglages) + bouton Inviter
#   /comptes/inviter  le formulaire d'invitation (modèles de droits) + les jetons en cours
#   /comptes/{id}     un compte : En bref · Accès · Appareils · Sécurité du compte (actions risquées en bas)

def _contexte_comptes(**plus) -> dict:
    # Droits d'une fonctionnalité coupée (fonctions.py) : cachés ici, mais gardés sur chaque compte
    coupes = fonctions.droits_coupes()
    return {"droits": {d: comptes.DROITS[d] for d in comptes.DROITS_CASES if d not in coupes}, "forfaits": comptes.FORFAIT,
            "public_apres_suppression": comptes.PUBLIC_APRES_SUPPRESSION, "niveau_forfait": comptes.niveau_forfait, "roles": comptes.ROLES, "duree_min": comptes.DUREE_JETON // 60,
            "maintenant": dt.datetime.now(dt.timezone.utc), **plus}


def _page_comptes(request: Request, statut: int = 200, **plus):
    tous = db.comptes()
    return templates.TemplateResponse(request, "comptes.html", _contexte_comptes(
        comptes=[k for k in tous if not k.get("supprime_le")], supprimes=[k for k in tous if k.get("supprime_le")],
        appareils_internet=appareils.par_compte(), copie_kdrive=reglages.stockage() == "les_deux", **plus), status_code=statut)


# Modèles d'invitation : un choix au lieu de 8 cases (les cases restent sous « Personnaliser »)
MODELES_INVITATION = {
    "tout": ("Tout", "Toutes les rubriques, l'IA sur demande", comptes.DROITS_INVITE),
    "reviser": ("Réviser", "Ses cours, ses notes et les révisions, l'IA sur demande",
                ["bibliotheque", "deposer", "reviser", "notes", "claude_demande"]),
    "lecture": ("Lecture seule", "Voir les cours et les actualités, sans IA", ["bibliotheque", "actualites"]),
}


def _page_inviter(request: Request, statut: int = 200, **plus):
    maintenant = dt.datetime.now(dt.timezone.utc)
    jetons = db.invitations_recentes(15)
    return templates.TemplateResponse(request, "comptes_inviter.html", _contexte_comptes(
        droits_invite=comptes.DROITS_INVITE, forfait_invite=comptes.FORFAIT_INVITE,
        modeles={m: (nom, aide, [d for d in dr if d in comptes.DROITS_CASES], comptes.niveau_forfait({"droits": dr}))
                 for m, (nom, aide, dr) in MODELES_INVITATION.items()},
        en_cours=[i for i in jetons if not i["utilise_le"] and i["expire_le"] > maintenant],
        passes=[i for i in jetons if i["utilise_le"] or i["expire_le"] <= maintenant], **plus), status_code=statut)


def _page_compte(request: Request, compte_id: int, statut: int = 200, **plus):
    k = next((c for c in db.comptes() if c["id"] == compte_id and not c.get("supprime_le")), None)
    if not k:
        raise HTTPException(404, "compte inconnu")
    tous = [c for c in db.comptes() if not c.get("supprime_le")]
    return templates.TemplateResponse(request, "comptes_fiche.html", _contexte_comptes(
        k=k, autres=[c for c in tous if c["id"] != compte_id and c["actif"]], plusieurs=len(tous) > 1,
        ses_appareils=appareils.par_compte().get(compte_id, []), abonnes=db.nb_appareils_par_compte().get(compte_id, 0),
        tunnel=appareils.actif(), cles=db.cles_du_compte(compte_id), double_auth_k=verrou.etat(compte_id), **plus), status_code=statut)


def _lien_jeton(request: Request, jeton: str) -> str:
    return f"{_origine(request)}/invitation?{urlencode({'jeton': jeton})}"


@app.get("/comptes", response_class=HTMLResponse)
def page_comptes(request: Request, message: str = ""):
    return _page_comptes(request, message=message)


@app.get("/comptes/inviter", response_class=HTMLResponse)
def page_inviter(request: Request, message: str = ""):
    return _page_inviter(request, message=message)


@app.get("/comptes/{compte_id}", response_class=HTMLResponse)
def page_compte(request: Request, compte_id: int, message: str = ""):
    return _page_compte(request, compte_id, message=message)


@app.post("/comptes/inviter", response_class=HTMLResponse)
def inviter(request: Request, role: str = Form("invite"), droits: list[str] = Form([]), note: str = Form(""),
            forfait: str = Form(comptes.FORFAIT_INVITE), appareil: str = Form(""), modele: str = Form("")):
    appareil = " ".join(appareil.split())[:60]
    if not appareil:
        return _page_inviter(request, 400, erreur="Donne le nom de l'appareil de la personne (ex. « téléphone de Camille ») : "
                                                  "le lien d'invitation l'autorise à ouvrir le site par Internet.")
    # Fonctionnalités coupées : leurs cases sont cachées ; le compte reçoit quand même les droits du modèle choisi,
    # pour les avoir le jour où l'admin les rallume
    du_modele = MODELES_INVITATION.get(modele, (None, None, comptes.DROITS_INVITE))[2]
    droits = [d for d in droits if not fonctions.droit_coupe(d)] + [d for d in du_modele if fonctions.droit_coupe(d)]
    jeton, fin = comptes.inviter(moi()["id"], role, comptes.avec_forfait(droits, forfait), note, appareil)
    securite.noter("invitation", request, f"jeton créé ({comptes.ROLES.get(role, role)}, valable "
                   f"{comptes.DUREE_JETON // 60} min, appareil « {appareil} »)"
                   f"{' : ' + note.strip()[:60] if note.strip() else ''}")
    return _page_inviter(request, jeton={"valeur": jeton, "lien": _lien_jeton(request, jeton), "fin": fin,
                                         "genre": "compte", "appareil": appareil})


TEXTE_TEST = "Notification de test envoyée par l'admin 🔔"


@app.post("/comptes/notification-test", response_class=HTMLResponse)
def notification_test_comptes(request: Request, comptes_: list[int] = Form([], alias="comptes"),
                              texte: str = Form("")):
    """L'admin envoie une notification de test aux comptes choisis (sur tous leurs appareils abonnés)."""
    choisis = [k for k in db.comptes() if k["id"] in set(comptes_)]
    if not choisis:
        return _page_comptes(request, 400, erreur="Choisis au moins un compte pour envoyer la notification de test.")
    corps = " ".join(texte.split())[:200] or TEXTE_TEST
    resultats = []
    for k in choisis:
        with db.pour_compte(k["id"]):   # pastille de l'icône calculée pour ce compte
            envoyes, erreurs = notifications.envoyer_a_tous("Claunote", corps, "/notifications", "test-admin",
                                                            compte_id=k["id"])
        nom = k["nom"] or k["identifiant"]
        if envoyes:
            resultats.append(f"{nom} : reçue sur {envoyes} appareil{'s' if envoyes > 1 else ''}")
        elif erreurs:
            resultats.append(f"{nom} : échec ({erreurs[0][:80]})")
        else:
            resultats.append(f"{nom} : aucun appareil abonné")
    securite.noter("notification_test", request, f"vers {', '.join('@' + k['identifiant'] for k in choisis)}")
    return _retour_comptes("Notification de test : " + " ; ".join(resultats) + ".",
                           choisis[0]["id"] if len(choisis) == 1 else None)


def _cible(compte_id: int, supprime: bool = False) -> dict:
    """Le compte visé par une action de la page Comptes ; un compte supprimé n'accepte plus que l'effacement."""
    compte = db.compte(compte_id)
    if not compte or bool(compte.get("supprime_le")) != supprime:
        raise HTTPException(404, "compte inconnu" if not compte else
                            ("compte supprimé" if compte.get("supprime_le") else "compte pas supprimé"))
    return compte


@app.post("/comptes/{compte_id}/modifier", response_class=HTMLResponse)
def modifier_compte(request: Request, compte_id: int, role: str = Form("invite"), droits: list[str] = Form([]),
                    actif: str = Form(""), expire_le: str = Form(""), nom: str = Form(""),
                    forfait: str = Form(comptes.FORFAIT_INVITE)):
    cible = _cible(compte_id)
    role = role if role in comptes.ROLES else "invite"
    actif_ = actif == "1"
    try:
        fin = dt.datetime.combine(dt.date.fromisoformat(expire_le), dt.time(23, 59), pronote.PARIS) if expire_le else None
    except ValueError:
        return _page_compte(request, compte_id, 400, erreur="Date de fin d'accès illisible.")
    # Une nouvelle date de fin ferme aussi un admin dehors, tout de suite ou le jour venu
    nouvelle_fin = fin is not None and fin != cible.get("expire_le")
    perd_admin = cible["role"] == "admin" and (role != "admin" or not actif_ or nouvelle_fin)
    if perd_admin and (compte_id == moi()["id"] or db.nb_admins_actifs(sauf=compte_id) == 0):
        return _page_compte(request, compte_id, 400, erreur="Il faut toujours au moins un admin actif et sans fin d'accès, "
                                                             "et tu ne peux pas te retirer tes propres droits d'admin.")
    if compte_id == 1 and (role != "admin" or nouvelle_fin):
        return _page_compte(request, compte_id, 400, erreur="Le compte d'origine reste admin, sans fin d'accès.")
    # Cases des fonctionnalités coupées absentes du formulaire : ses droits d'avant restent tels quels
    droits = [d for d in droits if not fonctions.droit_coupe(d)] + [
        d for d in (cible.get("droits") or []) if fonctions.droit_coupe(d)]
    # La fiche d'un admin n'a pas de cases (il a tout) : ses droits d'invité restent gardés, pour le jour où il le redevient
    droits_ = list(cible.get("droits") or []) if comptes.est_admin(cible) else comptes.avec_forfait(droits, forfait)
    db.maj_compte(compte_id, role=role, droits=droits_, actif=actif_, expire_le=fin, nom=nom.strip()[:60] or None,
                  **({"tout_voir": False} if role != "admin" else {}))
    if not actif_:
        db.deconnecter_compte(compte_id)
    comptes.oublier(compte_id)
    securite.noter("compte_modifie", request, f"« {cible['identifiant']} » : {comptes.ROLES[role]}, "
                   f"{'actif' if actif_ else 'désactivé'}, droits {', '.join(droits_) or 'aucun'}"
                   + (f", jusqu'au {expire_le}" if expire_le else ""))
    return _retour_comptes(f"Compte « {cible['identifiant']} » enregistré.", compte_id)


@app.post("/comptes/{compte_id}/acces", response_class=HTMLResponse)
def acces_compte(request: Request, compte_id: int, actif: str = Form(""), expire_le: str = Form("")):
    """Carte « Sécurité du compte » : actif ou non, fin d'accès ; rôle, droits et forfait ne bougent pas."""
    k = _cible(compte_id)
    return modifier_compte(request, compte_id, role=k["role"], droits=list(k.get("droits") or []), actif=actif,
                           expire_le=expire_le, nom=k.get("nom") or "", forfait=comptes.niveau_forfait(k))


@app.post("/comptes/{compte_id}/double-auth")
def double_auth_compte(request: Request, compte_id: int, obligatoire: str = Form("")):
    """Admin : exiger (ou non) le code 2FA à la connexion de ce compte. Les admins l'ont toujours."""
    cible = _cible(compte_id)
    if comptes.est_admin(cible):
        return _retour_comptes("Les admins ont toujours la double authentification.", compte_id)
    oui = obligatoire == "1"
    db.maj_compte(compte_id, totp_obligatoire=oui)
    comptes.oublier(compte_id)
    securite.noter("code_2fa", request, f"double authentification {'exigée' if oui else 'facultative'} pour "
                                        f"« {cible['identifiant']} »")
    return _retour_comptes(f"Double authentification {'exigée' if oui else 'facultative'} pour "
                           f"« {cible['identifiant']} »" + (" : code demandé à sa prochaine connexion." if oui else "."),
                           compte_id)


@app.post("/comptes/{compte_id}/double-auth/reinitialiser")
def double_auth_reinitialiser(request: Request, compte_id: int):
    """Admin : téléphone perdu d'un invité. Un admin, lui, ne se réinitialise que sur la VM."""
    cible = _cible(compte_id)
    if comptes.est_admin(cible):
        raise HTTPException(403, f"Compte admin : réinitialisation seulement sur la VM ({verrou.COMMANDE}).")
    db.totp_effacer(compte_id)
    securite.noter("code_2fa", request, f"double authentification de « {cible['identifiant']} » réinitialisée par l'admin")
    return _retour_comptes(f"Double authentification de « {cible['identifiant']} » réinitialisée"
                           + (" : nouveau QR code à sa prochaine connexion." if cible.get("totp_obligatoire") else "."),
                           compte_id)


@app.post("/comptes/{compte_id}/deconnecter")
def deconnecter_compte(request: Request, compte_id: int):
    cible = _cible(compte_id)
    db.deconnecter_compte(compte_id)
    comptes.oublier(compte_id)
    securite.noter("compte_deconnecte", request, f"« {cible['identifiant']} » déconnecté partout")
    if compte_id == moi()["id"]:
        return RedirectResponse("/connexion", status_code=303)
    return _retour_comptes(f"« {cible['identifiant']} » est déconnecté de tous ses appareils.", compte_id)


@app.post("/comptes/{compte_id}/apercu")
def voir_en_tant_que(request: Request, compte_id: int):
    """Admin : regarder le site comme ce compte le voit (lecture seule, 1 h, bandeau pour revenir). Voir apercu.py."""
    cible = _cible(compte_id)
    if compte_id == moi()["id"]:
        return _retour_comptes("C'est ton propre compte : rien à voir de plus.", compte_id)
    securite.noter("apercu", request, f"début : « {moi()['identifiant']} » voit le site comme "
                                      f"« {cible['identifiant']} » (lecture seule, 1 h)")
    r = RedirectResponse(_premiere_page(cible), status_code=303)
    r.set_cookie(apercu.COOKIE, apercu.creer(_cle_sessions(request.app), moi(), compte_id), max_age=apercu.DUREE,
                 httponly=True, samesite="lax", secure=_https(request))
    return r


@app.post("/apercu/quitter")
def quitter_apercu(request: Request):
    """Fin du « Voir en tant que » : retour à son compte, sur la fiche du compte regardé dans Comptes."""
    vu = apercu_en_cours()
    suite = "/comptes"
    if vu:
        securite.noter("apercu", request, f"fin : « {vu['admin']['identifiant']} » ne voit plus le site comme "
                                          f"« {vu['compte']['identifiant']} »")
        suite = f"/comptes/{vu['compte']['id']}"
    r = RedirectResponse(suite, status_code=303)
    r.delete_cookie(apercu.COOKIE)
    return r


@app.post("/comptes/{compte_id}/appareil-code", response_class=HTMLResponse)
def code_appareil_pour(request: Request, compte_id: int):
    """L'admin crée un code d'appareil pour quelqu'un (nouveau téléphone, appli iPhone installée après coup)."""
    cible = _cible(compte_id)
    code = appareils.nouveau_code(compte_id, par_admin=True)
    securite.noter("code_cree", request, f"code valable 15 min pour @{cible['identifiant']} (par l'admin)")
    return _page_compte(request, compte_id, code_appareil={"valeur": code, "pour": cible["identifiant"], "compte_id": compte_id})


@app.post("/comptes/appareils/{ident}/deplacer")
def deplacer_appareil(request: Request, ident: str, compte: int = Form(...)):
    """L'admin donne un de ses appareils (ou celui de n'importe qui) à un autre compte, comme appareil par défaut."""
    cible = _cible(compte)
    avant = next((a for a in appareils.liste() if a["id"] == ident), None)
    if not avant:
        raise HTTPException(404, "appareil inconnu")
    de = comptes.trouver(avant["compte_id"]) or {}
    appareils.deplacer(ident, compte)
    securite.noter("appareil_deplace", request, f"« {avant['nom']} » de @{de.get('identifiant', '?')} "
                   f"vers @{cible['identifiant']}")
    return _retour_comptes(f"« {avant['nom']} » est maintenant l'appareil par défaut de @{cible['identifiant']}.", compte)


@app.post("/comptes/{compte_id}/mot-de-passe", response_class=HTMLResponse)
def lien_mot_de_passe(request: Request, compte_id: int):
    cible = _cible(compte_id)
    jeton, fin = comptes.lien_mot_de_passe(moi()["id"], compte_id)
    securite.noter("lien_mot_de_passe", request, f"pour « {cible['identifiant']} », valable {comptes.DUREE_JETON // 60} min")
    return _page_compte(request, compte_id, jeton={"valeur": jeton, "lien": _lien_jeton(request, jeton), "fin": fin,
                                                    "genre": "mot_de_passe", "pour": cible["identifiant"]})


@app.post("/comptes/{compte_id}/supprimer", response_class=HTMLResponse)
def supprimer_compte(request: Request, compte_id: int, confirmation: str = Form("")):
    cible = _cible(compte_id)
    if compte_id in (1, moi()["id"]):
        return _page_compte(request, compte_id, 400, erreur="Ni ton propre compte ni le compte d'origine ne peuvent être supprimés.")
    if confirmation.strip().lower() != cible["identifiant"]:
        return _page_compte(request, compte_id, 400, erreur=f"Pour supprimer, tape exactement « {cible['identifiant']} ».")
    if cible["role"] == "admin" and db.nb_admins_actifs(sauf=compte_id) == 0:
        return _page_compte(request, compte_id, 400, erreur="Il faut toujours au moins un admin actif et sans fin d'accès.")
    db.fermer_compte(compte_id)
    comptes.oublier(compte_id)
    appareils.retirer_du_compte(compte_id)
    securite.noter("compte_supprime", request, f"« {cible['identifiant']} » (ses données sont gardées)", alerte=(
        f"Le compte « {cible['identifiant']} » a été supprimé. Ses données restent sur le site."))
    return _retour_comptes(f"Compte « {cible['identifiant']} » supprimé : il ne peut plus se connecter. "
                           "Ses données restent, jusqu'à ce que la personne demande de les effacer.")


@app.post("/comptes/{compte_id}/effacer", response_class=HTMLResponse)
def effacer_compte(request: Request, compte_id: int, confirmation: str = Form("")):
    """À la demande de la personne seulement : les données d'un compte déjà supprimé partent pour de bon."""
    cible = _cible(compte_id, supprime=True)
    if confirmation.strip().lower() != f"effacer {cible['identifiant']}":
        return _page_comptes(request, 400, erreur=f"Pour effacer ses données, tape exactement « effacer {cible['identifiant']} ».")
    db.supprimer_compte(compte_id)
    comptes.oublier(compte_id)
    securite.noter("compte_efface", request, f"données de « {cible['identifiant']} » effacées à sa demande", alerte=(
        f"Les données du compte supprimé « {cible['identifiant']} » ont été effacées."))
    return _retour_comptes(f"Données de « {cible['identifiant']} » effacées du site.")


@app.post("/comptes/invitations/{invitation_id}/annuler")
def annuler_invitation(request: Request, invitation_id: int):
    db.annuler_invitation(invitation_id)
    securite.noter("invitation_annulee", request, f"jeton n° {invitation_id}")
    return RedirectResponse("/comptes/inviter?" + urlencode({"message": "Jeton annulé : il ne marche plus."}),
                            status_code=303)


@app.post("/comptes/tout-voir")
def tout_voir(request: Request, actif: str = Form(""), suite: str = Form("/")):
    """Admin : voir et utiliser les données de tous les comptes (bandeau visible tant que c'est actif)."""
    actif_ = actif == "1"
    db.maj_compte(moi()["id"], tout_voir=actif_)
    comptes.oublier(moi()["id"])
    securite.noter("tout_voir", request, "activé : données de tous les comptes" if actif_ else "désactivé")
    return RedirectResponse(_suite_sure(suite), status_code=303)


def _contexte_maj(request: Request, **plus) -> dict:
    return {"present": maj.present(), "e": maj.etat(), "journal": maj.journal(),
            "worker_cf": appareils.worker_maintenance(),
            # Migrations de la base (A1) : version de la base, du code, et base en avance après un retour arrière
            "schema": {"base": _sans_erreur(db.version_base), "code": db.version_code(),
                       "en_avance": _sans_erreur(lambda: db.etat_valeur("schema_en_avance"))},
            "heure": lambda d: _heure_fr(d.astimezone(pronote.PARIS)), **plus}


@app.get("/mise-a-jour", response_class=HTMLResponse)
def page_mise_a_jour(request: Request):
    """Version installée, nouveautés sur GitHub, et bouton pour tout mettre à jour (service maj)."""
    return templates.TemplateResponse(request, "mise_a_jour.html", _contexte_maj(request))


@app.get("/mise-a-jour/etat", response_class=HTMLResponse)
def etat_mise_a_jour(request: Request):
    """Bloc rafraîchi pendant une action (le site lui-même redémarre au milieu d'une mise à jour)."""
    return templates.TemplateResponse(request, "_mise_a_jour.html", _contexte_maj(request))


@app.post("/mise-a-jour/{action}", response_class=HTMLResponse)
def demander_mise_a_jour(request: Request, action: str):
    """Réservé à l'admin, c'est-à-dire au compte connecté (le seul du site)."""
    if action not in maj.ACTIONS:
        raise HTTPException(404)
    erreur = None
    if not maj.present():
        erreur = "Le service maj ne tourne pas sur la VM (voir l'installation ci-dessous)."
    else:
        try:
            maj.demander(action)
            securite.noter("mise_a_jour", request, action)
        except RuntimeError as e:
            erreur = str(e)
    return templates.TemplateResponse(request, "_mise_a_jour.html", _contexte_maj(request, erreur=erreur))


# --- Sécurité : journal, blocages, déconnecter partout (voir securite.py) ---------

GRAVITES = {"alerte": "Alertes", "attention": "À surveiller", "info": "Informations"}
PAR_PAGE_SECURITE = 50


@app.get("/securite", response_class=HTMLResponse)
def page_securite(request: Request, gravite: str = "", page: int = 1, message: str = "", erreur: str = ""):
    gravite = gravite if gravite in GRAVITES else ""
    page = max(page, 1)
    lignes, total = db.securite_journal(gravite or None, PAR_PAGE_SECURITE, (page - 1) * PAR_PAGE_SECURITE)
    if _navigation_interne(request):   # un lien venu d'un autre site ne doit pas effacer la pastille des alertes
        securite.marquer_vu()
    return templates.TemplateResponse(request, "securite.html", {
        "lignes": lignes, "total": total, "page": page, "pages": max(1, -(-total // PAR_PAGE_SECURITE)),
        "gravite": gravite, "gravites": GRAVITES, "libelles": {k: v[1] for k, v in securite.TYPES.items()},
        "bilan": db.securite_bilan(), "e": securite.etat(), "message": message, "erreur": erreur[:300],
        "alertes_actives": notifications.preferences(None).get("securite", True), "abonnes": len(db.abonnements()),
        "appareils": appareils.liste(), "par_tunnel": appareils.par_tunnel(request.headers),
        "cf": cloudflare.etat(), "cf_actif": cloudflare.actif(), "cf_seuil": cloudflare.PIC_MIN,
        "lien_page": lambda n: "/securite?" + urlencode({k: v for k, v in (("gravite", gravite), ("page", n)) if v})})


@app.post("/securite/cle-sauvegarde")
def telecharger_cle_sauvegarde(request: Request, mot_de_passe: str = Form("")):
    """La clé du volume `secrets` (/secrets/claunote.key), à garder HORS de kDrive : sans elle, les sauvegardes
    chiffrées de la base (et les jetons réglés sur le site) sont illisibles. Admin seul (préfixe /securite), mot de
    passe retapé, jamais pendant « Voir en tant que », jamais en cache, noté au journal avec une alerte."""
    if apercu_en_cours():
        return _refus_apercu(request, apercu_en_cours())
    compte = db.compte(moi()["id"])
    limiteur = request.app.state.limiteur
    ip = appareils.ip_client(request)
    if limiteur.bloque(ip) or not auth.verifier_compte(compte, mot_de_passe):
        limiteur.echec(ip)
        securite.echec("connexion_echec", request, "mot de passe faux (téléchargement de la clé de sauvegarde)")
        return _securite_erreur("Mot de passe incorrect : clé non téléchargée.")
    try:
        cle = reglages.CLE.read_bytes().strip() if reglages.CLE.is_file() else b""
    except OSError as e:
        return _securite_erreur(f"Clé illisible par le site ({e.strerror or e}).")
    if not cle:
        return _securite_erreur("Pas encore de clé : elle est créée au premier secret réglé sur le site "
                                "ou à la première sauvegarde chiffrée.")
    securite.noter("cle_telechargee", request, f"par {compte['identifiant']}", alerte=(
        "La clé de sauvegarde vient d'être téléchargée depuis le site. Si ce n'est pas toi : change le mot de passe "
        "et « Déconnecter partout » sur la page Sécurité."))
    return Response(cle + b"\n", media_type="application/octet-stream", headers={
        "Content-Disposition": 'attachment; filename="claunote.key"',
        "Cache-Control": "no-store, max-age=0", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"})


def _securite_erreur(texte: str) -> RedirectResponse:
    """La clé de sauvegarde est sur Serveur → Sauvegardes (#200) : l'erreur y revient."""
    return RedirectResponse("/etat/sauvegardes?" + urlencode({"erreur": texte}) + "#cle", status_code=303)


@app.post("/securite/cloudflare")
async def securite_cloudflare():
    """Bouton « Relever maintenant » : une relève sans compter la fenêtre (ni médiane faussée, ni alerte)."""
    e = await run_in_threadpool(cloudflare.tour, False)
    message = e.get("erreur") or "Chiffres Cloudflare relevés."
    return RedirectResponse("/securite?" + urlencode({"message": message}) + "#cloudflare", status_code=303)


@app.post("/securite/debloquer")
def securite_debloquer(request: Request):
    securite.debloquer(request)
    return RedirectResponse("/securite?" + urlencode({"message": "Bans et blocages levés."}), status_code=303)


@app.post("/securite/alertes")
def securite_alertes(actives: str = Form("")):
    notifications.enregistrer_preferences({**notifications.preferences(None), "securite": actives == "1"}, None)
    return RedirectResponse("/securite", status_code=303)


@app.post("/securite/tester")
def securite_tester(request: Request):
    securite.alerter("test", "Test d'alerte", "Les alertes de sécurité arrivent bien sur cet appareil.")
    return RedirectResponse("/securite?" + urlencode({"message": "Alerte de test envoyée."}), status_code=303)


@app.post("/securite/deconnecter-partout")
def deconnecter_partout(request: Request, appareils_aussi: str = Form("")):
    """Nouvelle clé de signature : toutes les sessions tombent, sauf celle de cet appareil (recréée)."""
    db.etat_ecrire("session_generation", base64.urlsafe_b64encode(os.urandom(12)).decode())
    compte = moi()
    retires = 0
    if appareils_aussi == "1":
        ici = appareils.reconnu(request.cookies.get(appareils.COOKIE))
        for a in appareils.liste():
            if not ici or a["id"] != ici["id"]:
                appareils.retirer(a["id"])
                retires += 1
        for k in db.comptes():   # raccourcis iPhone (Siri, widget, scan) : eux aussi ouvrent l'accès par Internet
            raccourci.retirer(k["id"])
    detail = "toutes les sessions coupées" + (f", {retires} appareil(s) Internet retiré(s)" if retires else "") \
        + (", jetons des raccourcis iOS retirés" if appareils_aussi == "1" else "")
    securite.noter("deconnexion_partout", request, detail, alerte=detail.capitalize() + ".")
    r = RedirectResponse("/securite?" + urlencode({"message": detail.capitalize() + " (sauf cet appareil)."}),
                         status_code=303)
    _cookie_session(request, r, compte)
    return r


# --- Analyses : file, pause, arrêt, analyse sans Claude (local.py) --------------------

ACTIONS_FILE = {"suspendre": "Ne pas analyser pour l'instant", "reprendre": "Remettre dans la file",
                "local": "Modèle local (sur la VM)", "claude": "Claude directement",
                "auto": "Selon le réglage", "supprimer": "Supprimer (corbeille kDrive)"}


def reglages_analyse() -> dict:
    return local.reglages()


@app.get("/analyses", response_class=HTMLResponse)
def page_analyses(request: Request, message: str = ""):
    s = etat_service()
    return templates.TemplateResponse(request, "analyses.html", {
        "s": s, "r": reglages_analyse(), "modes": local.MODES, "file": db.file_analyse(),
        "attente": db.file_attente(), "nb_relire": db.nb_a_relire(), "actions": ACTIONS_FILE, "message": message,
        "modele_local": local.OLLAMA_MODELE, "heure": _heure_fr, "vm": ressources.etat(),
        "fiabilite": db.fiabilite_locale(), "index": db.bilan_index(), "conso": _conso(), "maj_present": maj.present()})


def _conso() -> tuple[list[dict], dt.datetime | None]:
    lignes, releve = maj.conso()
    return lignes, releve.astimezone(pronote.PARIS) if releve else None


@app.post("/analyses/locaux")
def modeles_locaux(action: str = Form(...)):
    """Éteint complètement les modèles locaux (conteneurs arrêtés, plus aucun appel) ou les rallume."""
    if action not in ("eteindre", "allumer"):
        raise HTTPException(400, "action inconnue")
    eteindre = action == "eteindre"
    db.etat_ecrire("modeles_locaux", "eteints" if eteindre else None)
    db.demander_scan()
    try:
        suite = maj.locaux(eteindre)
    except OSError as e:
        suite = f"le service maj n'a pas pu être prévenu ({e})"
    message = ("Modèles locaux éteints : tout passe par Claude. " if eteindre
               else "Modèles locaux rallumés. ") + suite
    return RedirectResponse(f"/analyses?{urlencode({'message': message})}", status_code=303)


@app.post("/analyses/controle")
def controle_analyses(action: str = Form(...)):
    """Pause (le travail en cours finit), reprise, ou arrêt immédiat (les appels en cours sont coupés)."""
    if action not in ("pause", "reprendre", "arreter"):
        raise HTTPException(400, "action inconnue")
    db.etat_ecrire("analyses_pause", None if action == "reprendre" else "oui")
    if action == "arreter":
        db.etat_ecrire("analyses_arreter", "oui")
    db.demander_scan()
    message = {"pause": "Pause demandée : les analyses en cours se terminent, aucune autre ne démarre.",
               "arreter": "Arrêt demandé : les analyses en cours s'arrêtent dans les secondes qui viennent "
                          "(les fichiers restent dans la file).",
               "reprendre": "Les analyses reprennent."}[action]
    return RedirectResponse(f"/analyses?{urlencode({'message': message})}", status_code=303)


@app.post("/analyses/reglages")
def reglages_analyses(mode: str = Form(...), relire: str = Form("")):
    if mode not in local.MODES:
        raise HTTPException(400, "mode inconnu")
    db.etat_ecrire("analyse_locale", mode)
    db.etat_ecrire("relire_avec_claude", "oui" if relire else "non")
    db.demander_scan()
    return RedirectResponse(f"/analyses?{urlencode({'message': 'Réglages enregistrés.'})}", status_code=303)


@app.post("/analyses/file")
def actions_file(ids: list[int] = Form([]), action: str = Form(...)):
    if action not in ACTIONS_FILE:
        raise HTTPException(400, "action inconnue")
    if not ids:
        raise HTTPException(400, "coche au moins un fichier")
    n = db.file_choisir(ids, action)
    if n:
        db.demander_scan()
    pluriel = "s" if n > 1 else ""
    message = f"{n} fichier{pluriel} : {ACTIONS_FILE[action].lower()}."
    return RedirectResponse(f"/analyses?{urlencode({'message': message})}", status_code=303)


@app.post("/analyses/relire")
def relectures(action: str = Form(...)):
    """Documents analysés sans Claude : annuler leur relecture par Claude."""
    if action != "annuler":
        raise HTTPException(400, "action inconnue")
    n = db.annuler_relectures()
    return RedirectResponse(f"/analyses?{urlencode({'message': f'{n} relecture(s) annulée(s).'})}", status_code=303)


@app.post("/claude/reessayer", response_class=HTMLResponse)
def claude_reessayer():
    """Pendant une pause de Claude : le worker fait un tout petit appel et repart si Claude répond.

    Aucun crédit n'est acheté : le worker n'utilise que le jeton du forfait (agent.ENV_FORFAIT) ;
    si la limite est toujours là, la pause continue simplement.
    """
    db.etat_ecrire("claude_sonde", "oui")
    db.demander_scan()  # réveille le worker
    return "Test demandé : le worker essaie Claude dans les secondes qui viennent (résultat sur la page État)."


@app.get("/etat", response_class=HTMLResponse)
def page_etat(request: Request):
    """Santé du service : worker, Claude (limite du forfait), kDrive, file d'attente, modèles utilisés."""
    s = etat_service()
    indispo = {m: {**v, "jusqu_a": _instant(v.get("jusqu_a"))} for m, v in (s.get("modeles") or {}).items()}
    for m in indispo:  # le site ne voit pas l'état mémoire du worker : il recopie ses indisponibilités
        modeles.marquer_indisponible(m, indispo[m]["jusqu_a"], indispo[m]["raison"])
    return templates.TemplateResponse(request, "etat.html", {
        "s": s, "heure": _heure_fr, "file": db.file_attente(), "taches": modeles.tableau(), "noms": modeles.NOMS,
        # Un compte non admin ne voit que SES appels (avant : l'activité IA et les erreurs de tous les comptes)
        "indispo": indispo, "bilan": db.bilan_ia(24, moi()["id"], comptes.est_admin(moi())),
        "appels": db.appels_ia(25, moi()["id"], comptes.est_admin(moi())),
        "par_compte": _sans_erreur(lambda: db.bilan_ia_comptes(24)) if comptes.est_admin(moi()) else None, "plafond": plafond.plafond(), "libelles": modeles.LIBELLES,
        "maximum": modeles.maximum(), "sonde_demandee": db.etat_valeur("claude_sonde") is not None,
        "sonde": {**(s.get("sonde") or {}), "le": _instant((s.get("sonde") or {}).get("le"))}, "paris": pronote.PARIS})


# Serveur en onglets (#200) : État (ce qui tourne) · Ressources (disque, santé) · Sauvegardes (+ clé) · Analyses · MAJ
@app.get("/etat/ressources", response_class=HTMLResponse)
def page_ressources(request: Request):
    d = _sans_erreur(disque.etat)
    return templates.TemplateResponse(request, "etat_ressources.html", {
        "heure": _heure_fr, "paris": pronote.PARIS, "disque": d,
        "repartition": disque.repartition(utilise_go=(d or {}).get("utilise_go")), **_sante_et_sauvegardes()})


@app.get("/etat/sauvegardes", response_class=HTMLResponse)
def page_sauvegardes(request: Request, erreur: str = ""):
    return templates.TemplateResponse(request, "etat_sauvegardes.html", {
        "heure": _heure_fr, "paris": pronote.PARIS, "erreur": erreur[:300], "cle_presente": reglages.CLE.is_file(),
        **_sante_et_sauvegardes()})


def _sante_et_sauvegardes() -> dict:
    """Admin : santé de la VM et test de restauration (sections Santé et Sauvegardes de la page État)."""
    try:
        vue = sante.vue()
    except Exception as e:   # tables pas encore créées, base occupée : la page reste lisible
        print(f"santé illisible : {e}", flush=True)
        vue = None
    test = restauration.etat()
    return {"sante": vue, "restauration": test, "restauration_le": _instant((test or {}).get("le")),
            "restauration_ok_le": _instant((test or {}).get("dernier_ok")),
            "restauration_demandee": db.etat_valeur(restauration.DEMANDE) is not None,
            "sauvegarde_kdrive": kdrive_seul.etat_sauvegarde(), "sauvegarde_active": kdrive_seul.actif(),
            "restauration_intervalle": restauration.INTERVALLE.days}


@app.get("/etat/erreurs", response_class=HTMLResponse)
def page_erreurs(request: Request, vue: str = "bugs", message: str = ""):
    """Serveur › Erreurs : plantages du site et du worker regroupés par sorte (erreurs.py)."""
    vue = vue if vue in ("bugs", "pannes", "resolues") else "bugs"
    nb = _sans_erreur(db.erreurs_compter) or {}
    liste = _sans_erreur(lambda: db.erreurs_liste(vue)) or []
    if not apercu_en_cours() and _navigation_interne(request):   # comme la page Sécurité : pas par un lien extérieur
        db.etat_ecrire("erreurs_vu", dt.datetime.now(dt.timezone.utc).isoformat())
    r = templates.TemplateResponse(request, "etat_erreurs.html", {
        "vue": vue, "nb": nb, "liste": liste, "heure": _heure_fr, "seuil": erreurs.SEUIL, "message": message[:200]})
    r.headers["Cache-Control"] = "no-store"
    return r


@app.post("/etat/erreurs/resoudre")
def resoudre_erreur(request: Request, empreinte: str = Form(""), vue: str = Form("bugs")):
    """« Résolue » (une, ou toutes celles de la vue si pas d'empreinte) ; « Effacer les résolues »."""
    if empreinte == "effacer":
        n = db.erreurs_effacer_resolues()
        texte = f"{n} erreur{'s' if n > 1 else ''} effacée{'s' if n > 1 else ''}."
    else:
        n = db.erreur_resoudre(empreinte[:16] or None, "panne" if vue == "pannes" else "bug")
        texte = "Marquée résolue : si elle revient, elle repasse ici." if empreinte else f"{n} marquée(s) résolue(s)."
    securite.noter("erreurs_resolues", request, f"{empreinte or 'toutes'} ({n})")
    vue = vue if vue in ("bugs", "pannes", "resolues") else "bugs"
    return RedirectResponse("/etat/erreurs?" + urlencode({"vue": vue, "message": texte}), status_code=303)


@app.post("/etat/restauration", response_class=HTMLResponse)
def demander_restauration(request: Request):
    """« Tester maintenant » : le worker restaure la dernière sauvegarde dans une base jetable, tout de suite."""
    if not kdrive_seul.actif():
        return HTMLResponse("La base n'est sauvegardée qu'en stockage « kDrive seul » : rien à tester ici.")
    db.etat_ecrire(restauration.DEMANDE, "1")
    db.demander_scan()   # réveille le worker
    securite.noter("restauration_demandee", request, "test de restauration demandé")
    return HTMLResponse("Test lancé : le worker restaure la dernière sauvegarde dans une base de test "
                        "(quelques minutes). Recharge la page pour voir le résultat.")


@app.post("/etat/nettoyer", response_class=HTMLResponse)
def nettoyer_disque(request: Request):
    """« Libérer de la place » : images Docker inutilisées, cache de construction (1 Go gardé), anciens modèles Ollama."""
    if not maj.present():
        return HTMLResponse("Le service maj ne tourne pas sur la VM : voir l'onglet Mise à jour.")
    try:
        maj.demander("nettoyer")
        securite.noter("mise_a_jour", request, "nettoyer")
    except RuntimeError as e:
        return HTMLResponse(html.escape(str(e)))
    return HTMLResponse("Nettoyage lancé : le suivi est dans l'onglet <a href=\"/mise-a-jour\">Mise à jour</a>.")


@app.get("/health")
def health():
    try:
        KDrive.from_env().stat(main.INBOX_ID)
        return {"ok": True, "kdrive": True}
    except Exception as e:
        return {"ok": False, "kdrive": False, "erreur": str(e)}


# --- Demandes IA des comptes sans forfait Claude : l'admin dit oui ou non (demandes_ia.py) ---

@app.get("/demandes", response_class=HTMLResponse)
def page_demandes(request: Request):
    demandes = db.demandes_ia()
    cours = db.titres_documents_tous([i for d in demandes for i in (d.get("doc_ids") or [])])
    return templates.TemplateResponse(request, "demandes.html", {
        "demandes": demandes, "cours": cours, "genres": demandes_ia.GENRES})


@app.post("/demandes/{quoi}/{item_id}")
def decider_demande(quoi: str, item_id: int, reponse: str = Form(...), raison: str = Form("")):
    if quoi not in ("revision", "campagne") or reponse not in ("oui", "non"):
        raise HTTPException(400)
    demandes_ia.decider(quoi, item_id, reponse == "oui", raison)
    if reponse == "oui":
        db.demander_scan(prioritaire=True)   # le worker la prend tout de suite
    return RedirectResponse("/demandes", status_code=303)


# --- Cursus : formations, années et options de l'installation (cursus.py) ----------------------------------------

def _vers_cursus(message: str = "", erreur: str = "", ouverte: int | None = None) -> RedirectResponse:
    q = {k: v for k, v in {"message": message, "erreur": erreur}.items() if v}
    if ouverte is not None:
        q["ouverte"] = str(ouverte)
    ancre = f"#formation-{ouverte}" if ouverte is not None else ""
    return RedirectResponse("/cursus" + ("?" + urlencode(q) if q else "") + ancre, status_code=303)


@app.get("/cursus", response_class=HTMLResponse)
def page_cursus(request: Request, message: str = "", erreur: str = "", ouverte: int | None = None):
    fs = cursus.lire()["formations"]
    return templates.TemplateResponse(request, "cursus.html", {
        "formations": fs, "textes": [cursus.texte_annees(f) for f in fs], "reperes": [cursus.repere(f) for f in fs], "modeles": cursus.NOMS_MODELES,
        "utilises": _sans_erreur(db.niveaux_utilises) or {}, "personnalise": cursus.personnalise(),
        "message": message[:300], "erreur": erreur[:400], "ouverte": ouverte})


def _changer_cursus(request: Request, action, quoi: str, ouverte: int | None = None, i: int | None = None,
                    repere: str | None = None) -> RedirectResponse:
    try:
        cursus.verifier_repere(i, repere)
        action(db.niveaux_utilises())
    except cursus.Refus as e:
        return _vers_cursus(erreur=str(e), ouverte=ouverte)
    _noter_reglage(request, f"cursus : {quoi}")
    return _vers_cursus(message="Cursus enregistré.", ouverte=ouverte)


@app.post("/cursus/ajouter")
def ajouter_formation_cursus(request: Request, modele: str = Form(...)):
    n = len(cursus.lire()["formations"])
    return _changer_cursus(request, lambda u: cursus.ajouter(modele, u),
                           f"formation ajoutée ({cursus.NOMS_MODELES.get(modele, '?')})", ouverte=n)


@app.post("/cursus/{i}/modifier")
def modifier_formation_cursus(request: Request, i: int, nom: str = Form(""), options: str = Form(""),
                              annees: str = Form(""), repere: str | None = Form(None)):
    return _changer_cursus(request, lambda u: cursus.modifier(i, nom, options[:4000], annees[:4000], u),
                           f"« {nom[:80]} » modifiée", ouverte=i, i=i, repere=repere)


@app.post("/cursus/{i}/deplacer")
def deplacer_formation_cursus(request: Request, i: int, sens: int = Form(1), repere: str | None = Form(None)):
    return _changer_cursus(request, lambda u: cursus.deplacer(i, sens, u), "ordre des formations", i=i,
                           repere=repere)


@app.post("/cursus/{i}/supprimer")
def supprimer_formation_cursus(request: Request, i: int, repere: str | None = Form(None)):
    return _changer_cursus(request, lambda u: cursus.supprimer(i, u), "formation retirée", i=i, repere=repere)
