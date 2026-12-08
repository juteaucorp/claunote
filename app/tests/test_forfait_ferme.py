"""Le forfait Claude d'Anto ne part que si le code dit pour quel compte il travaille (fermé par défaut)."""
import contextvars
import threading
from pathlib import Path

import pytest

from claunote import agent, comptes


def _appel():
    return agent.appeler_claude("x", Path("/tmp"), tache="scan")


def test_ferme_par_defaut_hors_de_tout_bloc(monkeypatch):
    lance = []
    monkeypatch.setattr(agent, "_lancer", lambda *a, **k: lance.append(a))
    # Contexte neuf : ni requête, ni compte, ni travail interne déclaré
    with pytest.raises(agent.SansForfait):
        contextvars.Context().run(_appel)
    assert lance == []


def test_un_fil_neuf_n_herite_pas_du_forfait(monkeypatch):
    """Un thread lancé sans copier le contexte (oubli) ne lance aucun claude -p."""
    lance, erreurs = [], []
    monkeypatch.setattr(agent, "_lancer", lambda *a, **k: lance.append(a))

    def fil():
        try:
            _appel()
        except agent.SansForfait as e:
            erreurs.append(e)
    t = threading.Thread(target=fil)
    t.start()
    t.join()
    assert len(erreurs) == 1 and lance == []


def test_compte_sans_droit_claude_ferme(faux_comptes, monkeypatch):
    monkeypatch.setattr(comptes, "peut_claude", lambda compte_id: compte_id == 1)
    monkeypatch.setattr(comptes.db, "pour_compte", lambda *a, **k: contextvars.Context().run(lambda: _Nul()))

    def dans(compte_id):
        with comptes.pour(compte_id):
            return agent.forfait_autorise()
    assert contextvars.Context().run(dans, 1) is True
    assert contextvars.Context().run(dans, 2) is False


class _Nul:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
