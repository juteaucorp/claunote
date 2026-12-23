"""Double authentification des admins : un cadenas, ouvert 2 min par Face ID / Touch ID ou le code d'une appli
2FA (TOTP), garde toute l'administration.

But : un PC resté déverrouillé et connecté ne donne pas accès aux comptes, à la sécurité, au serveur ni à la
configuration du site. Les comptes non admin ne voient jamais cet écran.

    Une fois : Réglages → Compte → QR code ──► appli 2FA (Google Authenticator, Authy, Mots de passe d'Apple…)
               └── confirmé par un premier code ──► plus jamais modifiable depuis le site

    Cadenas en haut à droite (admins seulement), FERMÉ par défaut
      🔒 ─clic─► écran « Code admin » : Face ID / Touch ID ou code de l'appli ─► 🔓 1:59 … 0:00 ─► 🔒
      🔓 ─clic─► 🔒 tout de suite
    Cadenas fermé : toute page d'administration (et ses boutons) montre l'écran du code à la place.
    Cadenas ouvert : toute l'administration pendant 2 min (durée fixe), puis la page d'admin se recharge.

À la connexion (mot de passe juste) : le même code est demandé, sur un seul champ que les gestionnaires de mots de
passe remplissent (autocomplete one-time-code).

    Admin ─────────────────────────────► code obligatoire (pas encore configuré : QR code à scanner tout de suite)
    Invité, « exigée » par l'admin ────► pareil
    Invité qui l'a activée lui-même ───► code demandé ; il peut la retirer avec un code
    Invité sans ─────────────────────► mot de passe seul
    Face ID / Touch ID (passkey, vérification de l'utilisateur exigée) : déjà deux facteurs, pas de code en plus.
    La session dure ensuite 30 jours (auth.DUREE) : le code n'est redemandé qu'à la prochaine connexion.

Réinitialiser (téléphone perdu, nouvelle appli) : sur la VM, `docker compose exec web python -m claunote.totp [identifiant]` ;
pour un invité, l'admin peut aussi le faire depuis Comptes (sous le cadenas).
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
OUVERT = 2 * 60             # cadenas ouvert 2 min, puis refermé tout seul
ESSAIS = 5                  # erreurs d'affilée avant blocage
BLOCAGE = 15 * 60
DECONNEXION = 10            # erreurs d'affilée : le compte est déconnecté de tous ses appareils
ACTIF = True                # coupé seulement par les tests qui ne portent pas sur le verrou (conftest)
CONNEXION = True            # code à la connexion ; coupé par les tests qui ne portent pas dessus (conftest)
COOKIE_ATTENTE = "claunote_2fa"   # mot de passe juste, code pas encore tapé
ATTENTE = 5 * 60                  # le temps de sortir le téléphone

# Pages d'administration (et tout ce qui est dessous : onglets, boutons, formulaires)
PAGES = ("/comptes", "/demandes", "/securite", "/etat", "/analyses", "/mise-a-jour", "/installation",
         "/reglages/installation")
# Hors des pages d'admin mais qui donneraient un accès durable à un compte admin : clé Face ID, appareil par Internet,
# jeton du raccourci iOS
ACTIONS = ("/cles/inscription", "/appareils/code", "/raccourci/jeton")
# Mon compte (mot de passe, appareils, code 2FA…) : admin seulement, une fois le code ou Face ID en place
COMPTE = ("/compte",)
COMMANDE = "docker compose exec web python -m claunote.totp"
PAS = 30                    # un code toutes les 30 s (RFC 6238)
DERIVE = 1                  # pas d'avance ou de retard tolérés (horloge du téléphone)
CODE = re.compile(r"^\d{6}$")

_ouvertures: dict[str, dict] = {}   # jeton du cookie → {"compte", "fin"} ; un seul processus web
_verrou = threading.Lock()


def _sous(chemin: str, prefixes) -> bool:
    return any(chemin == p or chemin.startswith(p + "/") for p in prefixes)


def protege(chemin: str) -> bool:
    return _sous(chemin, PAGES) or _sous(chemin, ACTIONS) or _sous(chemin, COMPTE)


def page_du_compte(chemin: str) -> bool:
    return _sous(chemin, COMPTE)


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
    if not secret or not CODE.match(code or ""):   # secret vide : le code serait calculable par n'importe qui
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


def exigee(compte: dict | None) -> bool:
    """Code obligatoire pour ce compte : les admins toujours, les autres si l'admin l'a exigé."""
    return bool(compte) and (compte.get("role") == "admin" or bool(compte.get("totp_obligatoire")))


def a_la_connexion(compte: dict | None) -> bool:
    """Après le mot de passe, faut-il encore le code (ou le configurer) ?"""
    return CONNEXION and bool(compte) and (exigee(compte) or actif(compte["id"]))


def _secret(ligne: dict) -> str | None:
    """None : illisible (clé de chiffrement perdue ou changée, ex. restauration sans le bon claunote.key)."""
    return reglages.dechiffrer(ligne["secret"]) or None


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
    """{"ok", "restant" (essais avant blocage), "bloque" (secondes), "deconnecte", "echecs", "tente" (code essayé)} ;
    "illisible" si le secret ne se déchiffre plus : aucun code n'est accepté, il faut réinitialiser."""
    ligne = db.totp_admin(compte_id)
    if not ligne or not ligne["actif"]:
        return {"ok": False, "restant": 0, "bloque": 0, "deconnecte": False, "echecs": 0, "tente": False,
                "sans_code": True}
    attente = bloque(compte_id)
    if attente:
        return {"ok": False, "restant": 0, "bloque": attente, "deconnecte": False, "echecs": ligne["echecs"],
                "tente": False}
    secret = _secret(ligne)
    if not secret:
        return {"ok": False, "restant": 0, "bloque": 0, "deconnecte": False, "echecs": ligne["echecs"], "tente": False,
                "illisible": True}
    pas = pas_du_code(secret, (code or "").strip())
    if pas is not None and db.totp_reussite(compte_id, pas):   # un code déjà utilisé ne repasse pas
        return {"ok": True, "restant": ESSAIS, "bloque": 0, "deconnecte": False, "echecs": 0, "tente": True}
    echecs = db.totp_echec(compte_id)
    attente = 0
    if echecs % ESSAIS == 0:
        db.totp_bloquer(compte_id, dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=BLOCAGE))
        attente = BLOCAGE
    return {"ok": False, "restant": 0 if attente else ESSAIS - echecs % ESSAIS, "bloque": attente,
            "deconnecte": echecs >= DECONNEXION, "echecs": echecs, "tente": True}


# --- Cadenas : ouvert 2 min pour toute l'administration --------------------------------

def _purger(maintenant: float):
    for j in [j for j, o in _ouvertures.items() if o["fin"] < maintenant]:
        _ouvertures.pop(j, None)


def ouvrir(compte_id: int, jeton: str | None = None) -> str:
    """Code ou Face ID juste vérifié : cadenas ouvert OUVERT secondes (durée fixe, pas relancée)."""
    maintenant = time.time()
    with _verrou:
        _purger(maintenant)
        jeton = jeton if jeton and jeton in _ouvertures else secrets.token_urlsafe(24)
        _ouvertures[jeton] = {"compte": compte_id, "fin": maintenant + OUVERT}
    return jeton


def restant(jeton: str | None, compte_id: int) -> int:
    """Secondes avant que le cadenas se referme (0 : fermé)."""
    o = _ouvertures.get(jeton or "")
    if not o or o["compte"] != compte_id:
        return 0
    return max(0, int(o["fin"] - time.time() + 0.999))


def fermer(jeton: str | None):
    with _verrou:
        _ouvertures.pop(jeton or "", None)


def oublier():
    with _verrou:
        _ouvertures.clear()
