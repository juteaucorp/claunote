"""Plafond quotidien d'appels à Claude par compte (hors admin) : personne ne vide le forfait d'Anto.

    agent.appeler_claude ──► plafond.verifier() avant chaque `claude -p`
        compte admin, travail interne, ou tâche acceptée par l'admin (page Demandes) ──► pas compté
        autre compte : appels du jour (minuit, heure de Paris) dans appels_ia
            ≥ 80 %  ──► alerte aux admins (une fois par jour et par compte)
            ≥ 100 % ──► PlafondAtteint (un SansForfait : seulement ce compte, pas une panne de Claude)
                        + alerte aux admins + journal de sécurité ; reprise le lendemain

CLAUNOTE_PLAFOND_CLAUDE dans .env : autre plafond (0 = aucun).
Le plafond est un quota, pas une autorisation (le droit « claude » est vérifié avant, comptes.pour) :
si la base ne répond pas pour compter, l'appel passe.
"""
import contextvars
import datetime as dt
import math
import os
from contextlib import contextmanager
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
ALERTE = 0.8


def plafond() -> int:
    try:
        return max(int(os.environ.get("CLAUNOTE_PLAFOND_CLAUDE") or 40), 0)
    except ValueError:
        return 40


# Vrai le temps d'une tâche que l'admin a acceptée (page Demandes) : il a dit oui, elle n'est pas comptée
_accord: contextvars.ContextVar[bool] = contextvars.ContextVar("accord_admin", default=False)


@contextmanager
def accord(oui: bool = True):
    jeton = _accord.set(bool(oui))
    try:
        yield
    finally:
        _accord.reset(jeton)


def debut_du_jour(maintenant: dt.datetime | None = None) -> dt.datetime:
    maintenant = (maintenant or dt.datetime.now(dt.timezone.utc)).astimezone(PARIS)
    return maintenant.replace(hour=0, minute=0, second=0, microsecond=0)


def atteint(compte_id: int | None) -> bool:
    """Ce compte a-t-il fait ses appels du jour ? Sans alerte : le worker laisse ses travaux dans la file."""
    from claunote import comptes, db
    if compte_id in (None, 1) or plafond() <= 0:   # 1 : l'admin d'origine, jamais compté
        return False
    try:
        return (not comptes.est_admin(comptes.trouver(compte_id))
                and db.appels_ia_depuis(compte_id, debut_du_jour()) >= plafond())
    except Exception:
        return False


def verifier():
    """Lève agent.PlafondAtteint si le compte en cours a fait ses appels du jour."""
    from claunote import agent, comptes, db   # import tardif : agent importe ce module à l'appel
    compte_id, maxi = db.compte_actuel(), plafond()
    if compte_id is None or maxi <= 0 or _accord.get():
        return
    try:
        compte = comptes.trouver(compte_id)
        if comptes.est_admin(compte):
            return
        jour = debut_du_jour()
        n = db.appels_ia_depuis(compte_id, jour)
    except Exception as e:
        print(f"plafond Claude non vérifié ({e.__class__.__name__}) : appel autorisé", flush=True)
        return
    qui = (compte or {}).get("nom") or (compte or {}).get("identifiant") or f"compte {compte_id}"
    if n >= maxi:
        _alerter(compte_id, jour, "atteint", f"🛑 {qui} : plafond Claude atteint",
                 f"{maxi} appels à Claude aujourd'hui : les suivants attendent demain.")
        raise agent.PlafondAtteint(f"plafond du jour atteint ({maxi} appels à Claude) : reprise demain, "
                                   "ou demande à l'admin")
    if n + 1 >= math.ceil(ALERTE * maxi):
        _alerter(compte_id, jour, "proche", f"⚠️ {qui} : {n + 1}/{maxi} appels Claude aujourd'hui",
                 f"Au-delà de {maxi}, ses tâches Claude attendront demain.")


def _alerter(compte_id: int, jour: dt.datetime, niveau: str, titre: str, corps: str):
    """Une fois par jour, par compte et par niveau, même avec le site et le worker (clé unique en base)."""
    from claunote import db, securite
    try:
        if db.notifier_compte(None, f"plafond-claude:{compte_id}:{jour:%Y%m%d}:{niveau}", titre, corps, "/etat"):
            securite.noter("plafond_claude", detail=f"{titre} — {corps}")
    except Exception as e:
        print(f"alerte de plafond non envoyée : {e}", flush=True)
