"""Connexion par Face ID, Touch ID ou Windows Hello : clés d'accès (passkeys, WebAuthn).

    Compte → « Ajouter cet appareil » ──► l'iPhone crée une clé (la partie secrète ne le quitte jamais)
                                            └─► le site garde la clé publique (table cles_acces)
    Connexion → « Face ID » ──► l'iPhone signe un défi ──► le site vérifie avec la clé publique ─► session

WebAuthn exige un nom de domaine (pas une adresse IP) et HTTPS (ou localhost). Sans nom :
CLAUNOTE_HOTE=claunote.10.8.0.5.sslip.io (sslip.io renvoie l'IP écrite dans le nom, rien à configurer).
"""
import ipaddress
import json
import re
import secrets
import threading
import time

import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

DUREE_DEFI = 300        # secondes pour répondre au défi
# jeton du cookie → (défi, expiration, compte qui ajoute une clé, ou None pour une connexion) ; un seul processus web
_defis: dict[str, tuple[bytes, float, int | None]] = {}


class CleRefusee(Exception):
    pass


def hote(host: str) -> str:
    """« claunote.lan:8443 » → « claunote.lan » (le domaine de la clé ne contient pas le port)."""
    return host.rsplit(":", 1)[0].strip("[]") if host.count(":") <= 1 or host.startswith("[") else host


def possible(host: str, https: bool) -> str | None:
    """None si les clés d'accès marchent ici, sinon la raison (adresse IP, pas de HTTPS)."""
    nom = hote(host)
    try:
        ipaddress.ip_address(nom)
        return "ip"
    except ValueError:
        pass
    if not https and nom != "localhost":
        return "http"
    return None


def nom_sslip(host: str) -> str | None:
    """Nom à mettre dans CLAUNOTE_HOTE quand le site est ouvert par une adresse IPv4."""
    try:
        ip = ipaddress.IPv4Address(hote(host))
    except ValueError:
        return None
    return f"claunote.{ip}.sslip.io"


DEFIS_MAX = 2000   # défis en attente au plus (les plus vieux tombent d'abord)


_verrou_defis = threading.Lock()   # les pages tournent dans plusieurs fils : jamais deux qui parcourent et retirent


def _nouveau_defi(ajout_pour: int | None = None) -> tuple[str, bytes]:
    maintenant = time.time()
    jeton, defi = secrets.token_urlsafe(24), secrets.token_bytes(32)
    with _verrou_defis:
        for perime in [j for j, (_, fin, _) in _defis.items() if fin < maintenant]:
            _defis.pop(perime, None)
        while len(_defis) >= DEFIS_MAX:   # page ouverte sans connexion : pas de mémoire qui grossit sans fin
            _defis.pop(next(iter(_defis)), None)
        _defis[jeton] = (defi, maintenant + DUREE_DEFI, ajout_pour)
    return jeton, defi


def _defi(jeton: str | None, ajout_pour: int | None = None) -> bytes:
    """Un défi de connexion (page publique) ne sert pas à ajouter une clé : le mot de passe retapé serait contourné."""
    defi, fin, pour = _defis.pop(jeton or "", (None, 0, None))
    if defi is None or fin < time.time() or pour != ajout_pour:
        raise CleRefusee("défi expiré : recommence")
    return defi


def options_inscription(host: str, utilisateur: str, existantes: list[str], compte_id: int) -> tuple[str, str]:
    """(jeton du défi, options JSON pour navigator.credentials.create)."""
    jeton, defi = _nouveau_defi(compte_id)
    options = webauthn.generate_registration_options(
        rp_id=hote(host), rp_name="Claunote", user_name=utilisateur, user_display_name=utilisateur,
        user_id=utilisateur.encode(), challenge=defi,
        # Clé « découvrable » : à la connexion, pas besoin de taper l'identifiant
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(i)) for i in existantes])
    return jeton, webauthn.options_to_json(options)


def verifier_inscription(jeton: str | None, reponse: dict, host: str, origine: str, compte_id: int) -> dict:
    """Vérifie la clé créée par l'appareil ; renvoie ce qu'il faut garder en base."""
    try:
        v = webauthn.verify_registration_response(
            credential=reponse, expected_challenge=_defi(jeton, compte_id), expected_rp_id=hote(host),
            expected_origin=origine, require_user_verification=True)
    except CleRefusee:
        raise
    except Exception as e:
        raise CleRefusee(f"clé refusée : {e}") from e
    return {"id": bytes_to_base64url(v.credential_id), "cle_publique": v.credential_public_key,
            "compteur": v.sign_count, "rp_id": hote(host)}


def options_connexion(host: str, permises: list[str] | None = None) -> tuple[str, str]:
    """`permises` : seulement ces clés (code admin : celles du compte), sinon n'importe quelle clé du site."""
    jeton, defi = _nouveau_defi()
    options = webauthn.generate_authentication_options(
        rp_id=hote(host), challenge=defi, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(i)) for i in permises or []])
    return jeton, webauthn.options_to_json(options)


def reponse(corps: dict) -> dict:
    """La réponse de l'appareil dans le corps reçu ; n'importe quoi d'autre qu'un objet est refusé (pages publiques)."""
    cle = corps.get("cle") or {}
    if not isinstance(cle, dict):
        raise CleRefusee("réponse de l'appareil illisible")
    return cle


def identifiant(reponse: dict) -> str:
    """Identifiant de la clé (base64url) ; tout autre caractère : aucune clé (un octet nul ferait échouer la base)."""
    ident = str(reponse.get("id") or "")
    return ident if re.fullmatch(r"[A-Za-z0-9_=-]+", ident) else ""


def verifier_connexion(jeton: str | None, reponse: dict, cle: dict, host: str, origine: str) -> int:
    """Vérifie la signature de l'appareil ; renvoie le nouveau compteur de la clé."""
    try:
        v = webauthn.verify_authentication_response(
            credential=reponse, expected_challenge=_defi(jeton), expected_rp_id=hote(host),
            expected_origin=origine, credential_public_key=bytes(cle["cle_publique"]),
            credential_current_sign_count=cle["compteur"], require_user_verification=True)
    except CleRefusee:
        raise
    except Exception as e:
        raise CleRefusee(f"connexion refusée : {e}") from e
    return v.new_sign_count


def lire(corps: bytes) -> dict:
    try:
        d = json.loads(corps)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}
