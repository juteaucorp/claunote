"""Essai d'une version neuve de Claude Code avant de la mettre en service (essai_claude.py, infra/maj/action.sh)."""
import pytest

from claunote import agent, essai_claude, reglages


@pytest.fixture(autouse=True)
def _pret(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "essai")
    monkeypatch.setattr(reglages, "charger_dans_env", lambda: 0)
    monkeypatch.setattr(agent, "ATTENTES_PANNE", ())


@pytest.mark.parametrize("sortie, erreurs, retour, code", [
    ('{"result": "OK"}', "", 0, essai_claude.REPOND),
    ('{"is_error": true, "result": "You\'ve hit your session limit · resets 7pm"}', "", 1, essai_claude.REPOND),   # forfait reconnu
    ('{"is_error": true, "result": "Not logged in · Please run /login"}', "", 1, essai_claude.REFUSE),   # mode « bare »
    ("", "error: unknown option '--tools'", 1, essai_claude.REFUSE),
    ("", "", 139, essai_claude.REFUSE),   # programme qui plante
    ('{"is_error": true, "result": "API Error: 529 overloaded"}', "", 1, essai_claude.INCONNU),
])
def test_ce_que_dit_l_essai(monkeypatch, sortie, erreurs, retour, code):
    import subprocess
    monkeypatch.setattr(agent, "_lancer", lambda cmd, *a: subprocess.CompletedProcess(cmd, retour, sortie, erreurs))
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    assert essai_claude.essayer()[0] == code


def test_programme_absent_ou_aucun_jeton(monkeypatch):
    def absent(*a):
        raise FileNotFoundError("claude")
    monkeypatch.setattr(agent, "_lancer", absent)
    assert essai_claude.essayer()[0] == essai_claude.REFUSE
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    assert essai_claude.essayer() == (essai_claude.REPOND, "aucun jeton Claude réglé : rien à essayer")
