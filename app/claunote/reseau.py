"""Connexions vers Internet seulement, adresse vérifiée AU MOMENT de se connecter (pas de « DNS rebinding »).

Les flux RSS, le lien iCal, les pages « Lire ici » et les vignettes viennent d'adresses tapées par les comptes ou
écrites par des sites tiers. Vérifier le nom avant la requête (hook httpx) ne suffit pas : un nom piégé peut
répondre une adresse publique à la vérification, puis 127.0.0.1 ou 192.168.x.x une milliseconde plus tard, quand
httpx se connecte (DNS rebinding). Ici la résolution et la vérification se font dans la connexion elle-même :

    httpx ──► BackendInternet.connect_tcp(nom, port)
                 ├─ getaddrinfo(nom) ──► toutes les adresses publiques ? non ──► ConnectError (rien n'est envoyé)
                 └─ oui ──► connexion à CETTE adresse (TLS vérifié avec le nom, comme avant)

Passer par un proxy (HTTPS_PROXY, jamais sur la VM) : c'est le proxy qui se connecte, le hook reste la garde.
"""
import ipaddress
import socket

import httpcore
import httpx
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError


# IPv6 qui portent une IPv4 dans leurs 32 derniers bits, et qu'ipaddress dit publiques : NAT64 (un réseau en IPv6 seul
# envoie 64:ff9b::7f00:1 à 127.0.0.1 de sa passerelle, 64:ff9b::c0a8:101 au routeur) et ancienne forme « ::192.168.1.1 »
IPV4_DEDANS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))


def adresse_publique(adresse: str) -> bool:
    try:
        ip = ipaddress.ip_address(adresse.split("%")[0])
    except ValueError:
        return False
    if any(ip in r for r in IPV4_DEDANS):
        ip = ipaddress.ip_address(int(ip) & 0xffffffff)
    # fec0::/10 (ancien réseau local IPv6) et multidiffusion : « globales » pour ipaddress, jamais un site
    return ip.is_global and not ip.is_multicast and not getattr(ip, "is_site_local", False)


class BackendInternet(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise httpcore.ConnectError(f"{host} introuvable ({e})") from e
        adresses = list(dict.fromkeys(i[4][0] for i in infos))
        if not adresses or not all(adresse_publique(a) for a in adresses):
            raise httpcore.ConnectError(f"adresse du réseau local refusée ({host}) : seulement des sites sur Internet")
        erreur = None
        for adresse in adresses:
            try:
                return super().connect_tcp(adresse, port, timeout=timeout, local_address=local_address,
                                           socket_options=socket_options)
            except httpcore.ConnectError as e:
                erreur = e
        raise erreur


class _ConnexionPublique(HTTPSConnection):
    def _new_conn(self):
        s = super()._new_conn()
        if not adresse_publique(s.getpeername()[0]):   # avant le TLS et la requête : rien n'est envoyé
            s.close()
            raise NewConnectionError(self, "adresse du réseau local refusée : seulement des sites sur Internet")
        return s


class _PoolPublic(HTTPSConnectionPool):
    ConnectionCls = _ConnexionPublique


class SessionInternet(requests.Session):
    """La même garde pour pywebpush, qui passe par requests : https seulement, adresse publique vérifiée une fois
    connecté, redirections jamais suivies (elles mèneraient ailleurs que l'adresse vérifiée)."""

    def __init__(self):
        super().__init__()
        adaptateur = HTTPAdapter()
        adaptateur.poolmanager.pool_classes_by_scheme = {"https": _PoolPublic}
        self.adapters.clear()   # plus de http://
        self.mount("https://", adaptateur)

    def request(self, method, url, **options):
        return super().request(method, url, **{**options, "allow_redirects": False})


def transport() -> httpx.HTTPTransport:
    """Transport httpx qui ne se connecte qu'à des adresses publiques, vérifiées à la connexion."""
    t = httpx.HTTPTransport()
    t._pool._network_backend = BackendInternet()   # httpcore n'expose pas l'option par httpx : testé (test_reseau)
    return t
