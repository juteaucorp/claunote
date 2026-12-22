"""Plafond quotidien d'appels à Claude par compte (hors admin, hors demandes acceptées par l'admin)."""
import datetime as dt
from pathlib import Path

import pytest

from claunote import agent, comptes, db, plafond


@pytest.fixture
def compte(monkeypatch):
    """Compte 2 en cours, invité ; appels du jour réglables ; alertes notées."""
    etat = {"n": 0, "alertes": [], "role": "invite"}
    monkeypatch.setattr(db, "compte_actuel", lambda: 2)
    monkeypatch.setattr(comptes, "trouver", lambda i: {"id": i, "identifiant": "camille", "role": etat["role"]})
    monkeypatch.setattr(db, "appels_ia_depuis", lambda i, depuis: etat["n"])
    monkeypatch.setattr(plafond, "_alerter", lambda i, jour, niveau, titre, corps: etat["alertes"].append(niveau))
    monkeypatch.delenv("CLAUNOTE_PLAFOND_CLAUDE", raising=False)
    return etat


def test_sous_le_plafond_rien(compte):
    compte["n"] = 10
    plafond.verifier()
    assert compte["alertes"] == []


def test_alerte_a_80_pourcent(compte):
    compte["n"] = 31   # le 32e appel = 80 % de 40
    plafond.verifier()
    assert compte["alertes"] == ["proche"]


def test_plafond_atteint_bloque_sans_lancer_claude(compte, monkeypatch):
    compte["n"] = 40
    lance = []
    monkeypatch.setattr(agent, "_lancer", lambda *a, **k: lance.append(a))
    with pytest.raises(agent.PlafondAtteint):
        agent.appeler_claude("x", Path("/tmp"), tache="fiche")
    assert lance == [] and compte["alertes"] == ["atteint"]
    assert issubclass(agent.PlafondAtteint, agent.SansForfait)   # pas une panne : les autres comptes continuent


def test_admin_accord_et_travail_interne_hors_plafond(compte, monkeypatch):
    compte["n"] = 500
    with plafond.accord(True):
        plafond.verifier()   # demande acceptée par l'admin
    compte["role"] = "admin"
    plafond.verifier()
    compte["role"] = "invite"
    monkeypatch.setattr(db, "compte_actuel", lambda: None)
    plafond.verifier()   # travail interne
    assert compte["alertes"] == []


def test_plafond_reglable_et_coupable(compte, monkeypatch):
    compte["n"] = 40
    monkeypatch.setenv("CLAUNOTE_PLAFOND_CLAUDE", "100")
    plafond.verifier()
    monkeypatch.setenv("CLAUNOTE_PLAFOND_CLAUDE", "0")
    plafond.verifier()


def test_base_en_panne_l_appel_passe(compte, monkeypatch):
    monkeypatch.setattr(db, "appels_ia_depuis", lambda i, d: (_ for _ in ()).throw(RuntimeError("base")))
    plafond.verifier()


def test_jour_a_minuit_heure_de_paris():
    j = plafond.debut_du_jour(dt.datetime(2026, 12, 8, 23, 30, tzinfo=dt.timezone.utc))   # 00:30 à Paris le 9
    assert (j.day, j.hour, j.utcoffset()) == (9, 0, dt.timedelta(hours=1))


def test_mots_de_passe_trop_simples():
    for m in ("azertyuiopqs", "motdepasse2024!", "aaaaaaaaaaaa", "123456789012", "claunote2026!!"):
        assert comptes.trop_simple(m), m
    assert not comptes.trop_simple("juteau-velo-42-pluie")
    assert comptes.verifier_mot_de_passe("11 lettres!", "11 lettres!") and comptes.MDP_MIN == 12


def test_atteint_sans_alerte(compte):
    assert not plafond.atteint(2)
    compte["n"] = 40
    assert plafond.atteint(2) and not plafond.atteint(1) and not plafond.atteint(None)
    compte["role"] = "admin"
    assert not plafond.atteint(2) and compte["alertes"] == []
