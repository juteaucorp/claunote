"""Dernière connexion et dernière activité de chaque compte, pour la page Comptes de l'admin.

    connexion (mot de passe, invitation) ──► comptes.connecte_le + connexion_appareil
    chaque requête connectée ─(au plus une fois par ACTIVITE_S)──► comptes.vu_le + vu_appareil

L'appareil est décrit simplement : « iPhone · Safari · par Internet (iPhone de Camille) » ou « Windows · Chrome · VPN ».
Le « Voir en tant que » de l'admin ne compte pas comme une activité du compte regardé.
"""
import datetime as dt
import re
import threading
import time

from claunote import appareils, db

ACTIVITE_S = 60           # vu_le écrit au plus une fois par minute et par compte (5 min laissait « en ligne » clignoter)
EN_LIGNE_S = 5 * 60       # « en ligne » : une activité il y a moins de 5 min

_dernier_ecrit: dict[int, float] = {}
_verrou = threading.Lock()

# Ordre important : iPad avant Mac (iPadOS se présente comme un Mac), Edge/Opera avant Chrome, Chrome avant Safari
_SYSTEMES = [(r"iPhone", "iPhone"), (r"iPad", "iPad"), (r"Android", "Android"), (r"Windows", "Windows"),
             (r"CrOS", "ChromeOS"), (r"Macintosh|Mac OS X", "Mac"), (r"Linux", "Linux")]
_NAVIGATEURS = [(r"Edg(e|A|iOS)?/", "Edge"), (r"OPR/|Opera", "Opera"), (r"Firefox/|FxiOS/", "Firefox"),
                (r"SamsungBrowser/", "Samsung Internet"), (r"Chrome/|CriOS/", "Chrome"), (r"Safari/", "Safari")]


def systeme_navigateur(ua: str | None) -> str:
    """« iPhone · Safari » à partir du User-Agent ; « appareil inconnu » sinon."""
    ua = ua or ""
    systeme = next((nom for motif, nom in _SYSTEMES if re.search(motif, ua)), None)
    navigateur = next((nom for motif, nom in _NAVIGATEURS if re.search(motif, ua)), None)
    if systeme in ("iPhone", "iPad") and not navigateur and "AppleWebKit" in ua:
        navigateur = "appli"   # appli de l'écran d'accueil : pas de « Safari/ » dans le User-Agent
    morceaux = [m for m in (systeme, navigateur) if m]
    return " · ".join(morceaux) or "appareil inconnu"


def decrire(request) -> str:
    """Où et sur quoi : système · navigateur · VPN ou par Internet (nom de l'appareil approuvé)."""
    texte = systeme_navigateur(request.headers.get("user-agent"))
    if appareils.par_tunnel(request.headers):
        appareil = appareils.reconnu(request.cookies.get(appareils.COOKIE))
        texte += f" · par Internet ({appareil['nom']})" if appareil else " · par Internet"
    else:
        texte += " · VPN"
    return texte[:200]


def noter_connexion(compte_id: int, request):
    db.maj_compte(compte_id, connecte_le=dt.datetime.now(dt.timezone.utc), connexion_appareil=decrire(request),
                  vu_le=dt.datetime.now(dt.timezone.utc), vu_appareil=decrire(request))
    with _verrou:
        _dernier_ecrit[compte_id] = time.monotonic()


def noter_activite(compte_id: int, request, maintenant: float | None = None):
    """Au plus une écriture toutes les ACTIVITE_S par compte ; jamais bloquant pour la page."""
    maintenant = time.monotonic() if maintenant is None else maintenant
    with _verrou:
        avant = _dernier_ecrit.get(compte_id)
        if avant is not None and maintenant - avant < ACTIVITE_S:
            return
        _dernier_ecrit[compte_id] = maintenant
    try:
        db.maj_compte(compte_id, vu_le=dt.datetime.now(dt.timezone.utc), vu_appareil=decrire(request))
    except Exception:
        pass


def depuis(d: dt.datetime | None, maintenant: dt.datetime | None = None) -> str:
    """« à l'instant », « il y a 12 min », « il y a 3 h », « hier », « il y a 5 jours » ; « » si jamais."""
    if not d:
        return ""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    s = max(0, (maintenant - d).total_seconds())
    if s < 60:
        return "à l'instant"
    if s < 3600:
        return f"il y a {int(s // 60)} min"
    if s < 24 * 3600:
        return f"il y a {int(s // 3600)} h"
    jours = int(s // 86400)
    return "hier" if jours == 1 else f"il y a {jours} jours"


def en_ligne(d: dt.datetime | None, maintenant: dt.datetime | None = None) -> bool:
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    return bool(d) and (maintenant - d).total_seconds() < EN_LIGNE_S


def derniere_fois(compte: dict) -> dict | None:
    """La dernière fois que le compte a été vu (activité ou connexion, la plus récente) et sur quel appareil.
    La connexion seule mentait : une session dure 30 jours, « il y a 12 jours » alors que le compte est en ligne."""
    vus = [(compte.get("vu_le"), compte.get("vu_appareil")), (compte.get("connecte_le"), compte.get("connexion_appareil"))]
    vus = [(q, a) for q, a in vus if q]
    if not vus:
        return None
    quand, appareil = max(vus, key=lambda v: v[0])
    return {"quand": quand, "appareil": appareil}
