"""Double authentification des admins : Face ID / Touch ID ou code d'une appli 2FA (TOTP) à CHAQUE ouverture
d'une page d'administration.

But : un PC resté déverrouillé et connecté ne donne pas accès aux comptes, à la sécurité, au serveur ni à la
configuration du site. Les comptes non admin ne voient jamais cet écran.

    Une fois : Réglages → Compte → QR code ──► appli 2FA (Google Authenticator, Authy, Mots de passe d'Apple…)
               └── confirmé par un premier code ──► plus jamais modifiable depuis le site

    admin ouvre /comptes ──► pas de ticket ──► écran « Code admin » (même adresse)
                                  │  Face ID / Touch ID (clés du compte) ou code à 6 chiffres de l'appli
                                  ▼
                       ticket 60 s (un seul usage) ──► /comptes s'ouvre ──► fenêtre d'actions 5 min
                                                                             │  boutons, formulaires (POST) :
                                                                             │  chaque action relance les 5 min
                                                                             ▼
                                                      5 min sans action : la page se recharge → code redemandé

    Onglets d'une même rubrique (Serveur : État → Ressources → Mise à jour ; Comptes → Demandes…) : pas de nouveau
    code pendant la fenêtre. Autre rubrique, ou arrivée depuis ailleurs (Réglages, lien) : code redemandé.

Réinitialiser (téléphone perdu, nouvelle appli) : seulement sur la VM, `docker compose exec web python -m claunote.totp`.
Erreurs : 5 d'affilée = bloqué 15 min (alerte) ; 10 d'affilée = le compte est déconnecté partout (alerte).
"""
import base64
import datetime as dt
import hashlib
import hmac
import re
import secrets
import struct
import threading
import time

import segno

from claunote import db, hors_ligne, reglages

COOKIE = "claunote_verrou"
TICKET = 60                 # secondes entre le code et l'ouverture de la page
FENETRE = 5 * 60            # actions sur la page ouverte : 5 min sans action → code redemandé
ESSAIS = 5                  # erreurs d'affilée avant blocage
BLOCAGE = 15 * 60
DECONNEXION = 10            # erreurs d'affilée : le compte est déconnecté de tous ses appareils
ACTIF = True                # coupé seulement par les tests qui ne portent pas sur le verrou (conftest)

# Pages d'administration (et tout ce qui est dessous : onglets, boutons, formulaires)
PAGES = ("/comptes", "/demandes", "/securite", "/etat", "/analyses", "/mise-a-jour", "/installation",
         "/reglages/installation")
# Hors des pages d'admin mais qui donneraient la clé : ajouter une clé Face ID à un compte admin
ACTIONS = ("/cles/inscription",)
COMMANDE = "docker compose exec web python -m claunote.totp"
PAS = 30                    # un code toutes les 30 s (RFC 6238)
DERIVE = 1                  # pas d'avance ou de retard tolérés (horloge du téléphone)
CODE = re.compile(r"^\d{6}$")

_ouvertures: dict[str, dict] = {}   # jeton du cookie → {"compte", "ticket", "fenetre", "pages"} ; un seul processus web
_verrou = threading.Lock()


def _sous(chemin: str, prefixes) -> bool:
    return any(chemin == p or chemin.startswith(p + "/") for p in prefixes)


def protege(chemin: str) -> bool:
    return _sous(chemin, PAGES) or _sous(chemin, ACTIONS)


def navigation(request) -> bool:
    """Ouverture de la page par le navigateur (lien, adresse, retour, rechargement), pas un bouton ni un
    rafraîchissement en arrière-plan."""
    h = request.headers
    if request.method != "GET" or _sous(request.url.path, ACTIONS):
        return False
    if h.get("HX-Request") or h.get("X-Rafraichir") or h.get(hors_ligne.ENTETE_PRECHARGE):
        return False
    return (h.get("sec-fetch-mode") or "navigate") == "navigate"


# --- Code TOTP (RFC 6238 : HMAC-SHA1, 6 chiffres, 30 s) ----------------------------------

def nouveau_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret: str, pas: int) -> str:
    cle = base64.b32decode(secret + "=" * (-len(secret) % 8))
    h = hmac.new(cle, struct.pack(">Q", pas), hashlib.sha1).digest()
    n = struct.unpack(">I", h[h[-1] & 0x0F:][:4])[0] & 0x7FFFFFFF
    return f"{n % 1_000_000:06d}"


def pas_du_code(secret: str, code: str, maintenant: float | None = None) -> int | None:
    """Le pas de 30 s auquel ce code correspond (horloge ± 30 s), ou None."""
    if not CODE.match(code or ""):
        return None
    pas = int((maintenant or time.time()) // PAS)
    for p in range(pas - DERIVE, pas + DERIVE + 1):
        if hmac.compare_digest(_code(secret, p), code):
            return p
    return None


def lien(secret: str, identifiant: str) -> str:
    """otpauth:// lu par les applis 2FA (dans le QR code)."""
    return (f"otpauth://totp/Claunote:{identifiant}?secret={secret}&issuer=Claunote"
            f"&algorithm=SHA1&digits=6&period={PAS}")


def qr_svg(texte: str) -> str:
    return segno.make(texte, error="m").svg_inline(scale=5, border=2, omitsize=True, dark="#1f1e1d", light="#ffffff")


def etat(compte_id: int) -> str | None:
    """'actif', 'a_confirmer' (QR code affiché) ou None."""
    ligne = db.totp_admin(compte_id)
    return None if not ligne else "actif" if ligne["actif"] else "a_confirmer"


def actif(compte_id: int) -> bool:
    return etat(compte_id) == "actif"


def _secret(ligne: dict) -> str:
    return reglages.dechiffrer(ligne["secret"]) or ""


def preparer(compte_id: int) -> str | None:
    """Nouveau secret à scanner (None : déjà active, ne se change plus que sur la VM)."""
    if actif(compte_id):
        return None
    secret = nouveau_secret()
    return secret if db.totp_preparer(compte_id, reglages.chiffrer(secret)) else None


def secret_a_confirmer(compte_id: int) -> str | None:
    ligne = db.totp_admin(compte_id)
    return _secret(ligne) if ligne and not ligne["actif"] else None


def confirmer(compte_id: int, code: str) -> bool:
    """Premier code de l'appli : la double authentification devient active (et figée)."""
    ligne = db.totp_admin(compte_id)
    if not ligne or ligne["actif"]:
        return False
    pas = pas_du_code(_secret(ligne), code)
    return pas is not None and db.totp_activer(compte_id, pas)


def bloque(compte_id: int) -> int:
    """Secondes de blocage restantes (0 si libre)."""
    fin = (db.totp_admin(compte_id) or {}).get("bloque_jusqu")
    if not fin:
        return 0
    return max(0, int((fin - dt.datetime.now(dt.timezone.utc)).total_seconds()) + 1)


def verifier(compte_id: int, code: str) -> dict:
    """{"ok", "restant" (essais avant blocage), "bloque" (secondes), "deconnecte", "echecs", "tente" (code essayé)}."""
    ligne = db.totp_admin(compte_id)
    if not ligne or not ligne["actif"]:
        return {"ok": False, "restant": 0, "bloque": 0, "deconnecte": False, "echecs": 0, "tente": False,
                "sans_code": True}
    attente = bloque(compte_id)
    if attente:
        return {"ok": False, "restant": 0, "bloque": attente, "deconnecte": False, "echecs": ligne["echecs"],
                "tente": False}
    pas = pas_du_code(_secret(ligne), (code or "").strip())
    if pas is not None and db.totp_reussite(compte_id, pas):   # un code déjà utilisé ne repasse pas
        return {"ok": True, "restant": ESSAIS, "bloque": 0, "deconnecte": False, "echecs": 0, "tente": True}
    echecs = db.totp_echec(compte_id)
    attente = 0
    if echecs % ESSAIS == 0:
        db.totp_bloquer(compte_id, dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=BLOCAGE))
        attente = BLOCAGE
    return {"ok": False, "restant": 0 if attente else ESSAIS - echecs % ESSAIS, "bloque": attente,
            "deconnecte": echecs >= DECONNEXION, "echecs": echecs, "tente": True}


# --- Ouvertures (ticket puis fenêtre d'actions) -------------------------------------

def _purger(maintenant: float):
    for j in [j for j, o in _ouvertures.items() if max(o["ticket"], o["fenetre"]) < maintenant]:
        _ouvertures.pop(j, None)


def ouvrir(compte_id: int, jeton: str | None = None) -> str:
    """Code ou Face ID juste vérifié : ticket pour ouvrir UNE page, et fenêtre d'actions."""
    maintenant = time.time()
    jeton = jeton if jeton and jeton in _ouvertures else secrets.token_urlsafe(24)
    with _verrou:
        _purger(maintenant)
        pages = _ouvertures.get(jeton, {}).get("pages", set()) if _ouvertures.get(jeton, {}).get("compte") == compte_id else set()
        _ouvertures[jeton] = {"compte": compte_id, "ticket": maintenant + TICKET, "fenetre": maintenant + FENETRE,
                              "pages": pages}
    return jeton


# Rubriques de l'administration : passer d'un onglet à l'autre DANS une rubrique ne redemande pas le code
# (État → Ressources → Mise à jour…), entrer dans une autre rubrique si.
RUBRIQUES = {"comptes": ("/comptes", "/demandes"), "securite": ("/securite",),
             "serveur": ("/etat", "/analyses", "/mise-a-jour"),
             "configuration": ("/installation", "/reglages/installation")}


def rubrique(chemin: str | None) -> str | None:
    return next((r for r, prefixes in RUBRIQUES.items() if chemin and _sous(chemin, prefixes)), None)


def entrer(jeton: str | None, compte_id: int, chemin: str, depuis: str | None = None) -> bool:
    """Ouverture d'une page d'admin : avec le ticket du code (une seule page), ou depuis une page de la MÊME
    rubrique déjà ouverte avec le code, pendant la fenêtre (lien venu de cette page : en-tête Referer)."""
    maintenant = time.time()
    with _verrou:
        o = _ouvertures.get(jeton or "")
        if not o or o["compte"] != compte_id:
            return False
        if o["ticket"] >= maintenant:
            o["ticket"] = 0
        elif not (o["fenetre"] >= maintenant and rubrique(chemin) and rubrique(depuis) == rubrique(chemin)
                  and any(rubrique(p) == rubrique(chemin) for p in o.get("pages", ()))):
            return False
        o["fenetre"] = maintenant + FENETRE
        o.setdefault("pages", set()).add(chemin)
    return True


def agir(jeton: str | None, compte_id: int, chemin: str, methode: str) -> bool:
    """Pendant la fenêtre : boutons et formulaires (POST, qui relancent les 5 min) ; lectures en arrière-plan
    (rafraîchissement, suivi d'une mise à jour) seulement sous une page vraiment ouverte avec le code, sans relancer."""
    maintenant = time.time()
    with _verrou:
        o = _ouvertures.get(jeton or "")
        if not o or o["compte"] != compte_id or o["fenetre"] < maintenant:
            return False
        if methode in ("GET", "HEAD"):
            return _sous(chemin, o.get("pages", ()))
        o["fenetre"] = maintenant + FENETRE
    return True


def fermer(jeton: str | None):
    with _verrou:
        _ouvertures.pop(jeton or "", None)


def oublier():
    with _verrou:
        _ouvertures.clear()
