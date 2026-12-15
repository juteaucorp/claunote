"""Erreurs du site et du worker, regroupées par sorte (page Serveur › Erreurs, admin seul).

    plantage ─► empreinte (type + fonction de Claunote + message sans les nombres) ─► une ligne « erreurs »
                                                                                    + une date dans « erreurs_fois »
    même empreinte 3 fois en 1 h (bug, pas panne d'un service extérieur) ─► notification aux admins, 1 fois / 24 h
    erreur marquée « Résolue » qui revient ─► de nouveau dans la liste, marquée « revenue », notifiée

Jamais d'exception d'ici : noter une erreur ne doit pas en créer une autre (base en panne, boucle).
"""
from __future__ import annotations

import hashlib
import re
import threading
import traceback

from claunote import db, journal

SEUIL = 3                 # fois en 1 h avant de prévenir
PILE_MAX = 6000           # caractères de pile gardés (les dernières lignes : là où ça casse)
_dedans = threading.local()   # pas de boucle si noter() échoue en notant


def log(msg: str):
    journal.ecrire("erreurs", msg)


def _pannes() -> tuple[type, ...]:
    """Services extérieurs qui tombent (réseau, kDrive, Claude, base qui redémarre) : pas un bug du code."""
    import psycopg
    import httpx
    from claunote.kdrive import KDriveIndisponible
    from claunote.agent import ClaudeIndisponible
    return (OSError, TimeoutError, ConnectionError, httpx.HTTPError, psycopg.OperationalError,
            KDriveIndisponible, ClaudeIndisponible)


def genre(exc: BaseException) -> str:
    try:
        return "panne" if isinstance(exc, _pannes()) else "bug"
    except Exception:
        return "bug"


def _normaliser(message: str) -> str:
    """« commande 1234 introuvable » et « commande 98 introuvable » : la même erreur."""
    m = re.sub(r"0x[0-9a-f]+", "#", message.lower())
    m = re.sub(r"\d+", "#", m)
    m = re.sub(r"'[^']{0,200}'|\"[^\"]{0,200}\"", "…", m)
    return " ".join(m.split())[:160]


def lieu(exc: BaseException) -> str:
    """Dernière fonction de Claunote traversée (« revision.py:creer »), sans numéro de ligne : il bouge à chaque version."""
    trouve = ""
    for f in traceback.extract_tb(exc.__traceback__):
        if "/claunote/" in f.filename.replace("\\", "/"):
            trouve = f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.name}"
    if not trouve:
        tb = traceback.extract_tb(exc.__traceback__)
        if tb:
            trouve = f"{tb[-1].filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{tb[-1].name}"
    return trouve


def empreinte(exc: BaseException, source: str) -> str:
    cle = f"{source}|{type(exc).__name__}|{lieu(exc)}|{_normaliser(str(exc))}"
    return hashlib.sha1(cle.encode(), usedforsecurity=False).hexdigest()[:16]


def noter(exc: BaseException, source: str, contexte: str = "", compte_id: int | None = None) -> str | None:
    """Note l'erreur (source : « site » ou « worker » ; contexte : page ou étape). Rend son empreinte."""
    if getattr(_dedans, "oui", False):
        return None
    _dedans.oui = True
    try:
        e = empreinte(exc, source)
        g = genre(exc)
        pile = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-PILE_MAX:]
        r = db.erreur_noter(e, source, g, type(exc).__name__, str(exc)[:1000], lieu(exc), contexte[:300], pile,
                            compte_id if compte_id is not None else db.compte_actuel())
        if r and g == "bug":
            _prevenir(e, type(exc).__name__, r)
        return e
    except Exception as autre:   # base en panne : la ligne du journal suffit
        try:
            log(f"erreur non notée ({type(autre).__name__}) : {type(exc).__name__} : {exc}")
        except Exception:
            pass
        return None
    finally:
        _dedans.oui = False


def _prevenir(e: str, type_: str, r: dict):
    """Notification aux admins : erreur qui revient souvent, ou qui revient après avoir été marquée résolue."""
    if r.get("revenue_maintenant"):
        titre, corps = "Erreur revenue", f"{type_} dans {r['lieu'] or r['source']} : marquée résolue, elle est revenue."
    elif r.get("fois_heure", 0) >= SEUIL and r.get("alerte_possible"):
        titre, corps = "Erreur qui revient", f"{type_} dans {r['lieu'] or r['source']} : {r['fois_heure']} fois en 1 h."
    else:
        return
    if db.erreur_alerte_envoyee(e, revenue=bool(r.get("revenue_maintenant"))):
        db.notifier_compte(None, f"erreur:{e}:{r['nb']}", titre, corps[:300], f"/etat/erreurs#e-{e}")


def installer_crochets(source: str):
    """Plantage d'un fil ou du programme (rien ne l'a rattrapé) : noté aussi, puis comportement normal."""
    import sys
    ancien_fil, ancien = threading.excepthook, sys.excepthook

    def fil(args):
        if args.exc_value is not None and not isinstance(args.exc_value, SystemExit):
            noter(args.exc_value, source, f"fil {getattr(args.thread, 'name', '?')}")
        ancien_fil(args)

    def programme(type_, valeur, tb):
        if not isinstance(valeur, (SystemExit, KeyboardInterrupt)):
            noter(valeur, source, "programme")
        ancien(type_, valeur, tb)

    threading.excepthook, sys.excepthook = fil, programme
