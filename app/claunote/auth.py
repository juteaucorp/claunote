"""Connexion au site : mots de passe (scrypt), blocage après trop d'échecs, cookie de session signé.

Les comptes eux-mêmes sont dans la base (comptes.py). Le premier, l'admin, reprend à l'installation
CLAUNOTE_UTILISATEUR (défaut « admin ») et CLAUNOTE_MOT_DE_PASSE (défaut « claunote ») du .env, ou le
mot de passe déjà choisi sur la page Compte. Le mot de passe du .env peut être haché (`python -m claunote.auth`).

La session est un cookie signé (HMAC-SHA256) : compte, génération, expiration, et une empreinte du
mot de passe, si bien que changer le mot de passe déconnecte partout.
"""
import base64
import getpass
import hashlib
import hmac
import ipaddress
import os
import secrets
import time

COOKIE = "claunote_session"
DUREE = 30 * 24 * 3600          # une connexion dure 30 jours
ESSAIS_MAX = 5                  # échecs avant blocage temporaire
BLOCAGE = 5 * 60
DEFAUT_UTILISATEUR, DEFAUT_MOT_DE_PASSE = "admin", "claunote"
_N, _R, _P = 2 ** 14, 8, 1


def hacher(mot_de_passe: str, sel: bytes | None = None) -> str:
    sel = sel or secrets.token_bytes(16)
    h = hashlib.scrypt(mot_de_passe.encode(), salt=sel, n=_N, r=_R, p=_P)
    return f"scrypt:{sel.hex()}:{h.hex()}"


def verifier_hash(mot_de_passe: str, hache: str) -> bool:
    try:
        _, sel, _ = hache.split(":")
        return hmac.compare_digest(hacher(mot_de_passe, bytes.fromhex(sel)), hache)
    except ValueError:
        return False


class Limiteur:
    """Blocage d'une adresse après trop d'échecs (mot de passe, code d'appareil, jeton d'invitation).

    Chaque échec garde sa « cible » (l'identifiant tapé, « raccourci », « invitation »…) : une réussite n'efface
    que les échecs de SA cible. Sans ça, un invité tapait 4 mots de passe faux pour « admin », se connectait à
    son propre compte (compteur remis à zéro) et recommençait sans fin. Une adresse IPv6 compte pour tout
    son bloc /64 (une box en donne des milliards : changer d'adresse ne fait pas repartir de zéro)."""

    def __init__(self):
        self._echecs: dict[str, list[tuple[float, str]]] = {}

    def bloque(self, ip: str) -> int:
        """Secondes de blocage restantes pour cette adresse (0 si libre)."""
        ip = groupe_ip(ip)
        recents = [e for e in self._echecs.get(ip, []) if time.time() - e[0] < BLOCAGE]
        if recents:
            self._echecs[ip] = recents
        else:   # adresse sans échec récent : oubliée (des milliers d'adresses par Internet ne remplissent pas la mémoire)
            self._echecs.pop(ip, None)
        return int(BLOCAGE - (time.time() - recents[0][0])) + 1 if len(recents) >= ESSAIS_MAX else 0

    def echec(self, ip: str, cible: str = ""):
        self._echecs.setdefault(groupe_ip(ip), []).append((time.time(), _cible(cible)))

    def reussite(self, ip: str, cible: str = ""):
        """Réussite pour cette cible : seuls ses échecs sont oubliés (ceux visant un autre compte restent)."""
        ip, cible = groupe_ip(ip), _cible(cible)
        reste = [e for e in self._echecs.get(ip, []) if e[1] != cible]
        if reste:
            self._echecs[ip] = reste
        else:
            self._echecs.pop(ip, None)


def _cible(cible: str) -> str:
    return (cible or "").strip().lower()[:80]


def groupe_ip(ip: str) -> str:
    """Clé de comptage d'une adresse : elle-même en IPv4, son bloc /64 en IPv6."""
    try:
        adresse = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if adresse.version == 4:
        return str(adresse)
    if adresse.ipv4_mapped:   # « ::ffff:1.2.3.4 » : c'est l'IPv4
        return str(adresse.ipv4_mapped)
    return str(ipaddress.ip_network(f"{adresse}/64", strict=False))


# Empreinte calculée une fois : vérifier une connexion coûte toujours un scrypt, même identifiant inconnu
_LEURRE = hacher(secrets.token_hex(8))


def verifier_compte(compte: dict | None, mot_de_passe: str) -> bool:
    """Même durée que le compte existe ou non (pas de devinette des identifiants par le temps de réponse)."""
    ok = verifier_hash(mot_de_passe, (compte or {}).get("hash") or _LEURRE)
    return bool(compte) and bool(compte.get("hash")) and ok


# --- Cookie de session ---------------------------------------------------
# « id|génération|expiration », signé avec la clé du site, le hash du mot de passe et la génération du compte :
# changer le mot de passe, « Déconnecter » le compte ou « Déconnecter partout » coupe ses sessions.

def _signature(secret: bytes, compte: dict, charge: str) -> str:
    cle = secret + (compte.get("hash") or "").encode() + str(compte.get("generation") or 0).encode()
    return hmac.new(cle, charge.encode(), hashlib.sha256).hexdigest()


def creer_session(secret: bytes, compte: dict, maintenant: float | None = None) -> str:
    expire = int((maintenant or time.time()) + DUREE)
    charge = base64.urlsafe_b64encode(f"{compte['id']}|{compte.get('generation') or 0}|{expire}".encode()).decode()
    return f"{charge}.{_signature(secret, compte, charge)}"


def lire_session(secret: bytes, cookie: str | None, trouver, maintenant: float | None = None) -> dict | None:
    """Le compte de la session (dict), ou None. `trouver(id)` lit le compte en base.

    Un ancien cookie (« admin|expiration », d'avant les comptes) reste valable pour le compte 1 :
    personne n'est déconnecté par la mise à jour."""
    if not cookie or "." not in cookie:
        return None
    charge, signature = cookie.rsplit(".", 1)
    try:
        morceaux = base64.urlsafe_b64decode(charge).decode().split("|")
    except (ValueError, UnicodeDecodeError):
        return None
    maintenant = maintenant or time.time()
    try:
        if len(morceaux) == 3:
            compte = trouver(int(morceaux[0]))
            if not compte or int(morceaux[1]) != (compte.get("generation") or 0) or int(morceaux[2]) <= maintenant:
                return None
            attendue = _signature(secret, compte, charge)
        elif len(morceaux) == 2:
            compte = trouver(1)
            if not compte or morceaux[0] != compte["identifiant"] or int(morceaux[1]) <= maintenant \
                    or compte.get("generation"):
                return None
            attendue = hmac.new(secret + (compte.get("hash") or "").encode(), charge.encode(),
                                hashlib.sha256).hexdigest()
        else:
            return None
    except ValueError:
        return None
    return compte if hmac.compare_digest(signature, attendue) else None


# --- Connexion en deux temps (double authentification, verrou.py) ---------
# Mot de passe juste, code pas encore tapé : un cookie court « 2fa|id|génération|expiration », signé avec une clé à
# part (jamais accepté comme session, ni l'inverse), le hash du mot de passe et la génération du compte.

def _signature_attente(secret: bytes, compte: dict, charge: str) -> str:
    return _signature(secret + b"|2fa-en-attente", compte, charge)


def creer_attente(secret: bytes, compte: dict, duree: int, maintenant: float | None = None) -> str:
    expire = int((maintenant or time.time()) + duree)
    charge = base64.urlsafe_b64encode(f"2fa|{compte['id']}|{compte.get('generation') or 0}|{expire}".encode()).decode()
    return f"{charge}.{_signature_attente(secret, compte, charge)}"


def lire_attente(secret: bytes, cookie: str | None, trouver, maintenant: float | None = None) -> dict | None:
    if not cookie or "." not in cookie:
        return None
    charge, signature = cookie.rsplit(".", 1)
    try:
        morceaux = base64.urlsafe_b64decode(charge).decode().split("|")
        if len(morceaux) != 4 or morceaux[0] != "2fa":
            return None
        compte = trouver(int(morceaux[1]))
        if not compte or int(morceaux[2]) != (compte.get("generation") or 0) \
                or int(morceaux[3]) <= (maintenant or time.time()):
            return None
    except (ValueError, UnicodeDecodeError):
        return None
    return compte if hmac.compare_digest(signature, _signature_attente(secret, compte, charge)) else None


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["reinitialiser"]:
        # Mot de passe de l'admin oublié : celui du .env reprend la main (compte 1, réactivé, sessions coupées)
        from claunote import db
        db.init()
        mdp = os.environ.get("CLAUNOTE_MOT_DE_PASSE") or DEFAUT_MOT_DE_PASSE
        db.etat_ecrire("mot_de_passe", None)
        db.maj_compte(1, hash=mdp if mdp.startswith("scrypt:") else hacher(mdp), actif=True, role="admin",
                      mdp_defaut=mdp == DEFAUT_MOT_DE_PASSE, expire_le=None)
        db.supprimer_cles_du_compte(1)   # empreinte, visage : un intrus aurait pu ajouter la sienne
        db.deconnecter_compte(1)
        raise SystemExit("Mot de passe de l'admin remis à celui du .env (CLAUNOTE_MOT_DE_PASSE) : reconnecte-toi.")
    # Génère la valeur à mettre dans CLAUNOTE_MOT_DE_PASSE pour ne pas l'écrire en clair
    mdp = getpass.getpass("Nouveau mot de passe : ")
    if mdp != getpass.getpass("Encore une fois : "):
        raise SystemExit("Les deux mots de passe sont différents.")
    print(hacher(mdp))
