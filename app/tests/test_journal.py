"""Journaux structlog : module, compte et tâche sur chaque ligne (journal.py)."""
import json

from claunote import db, journal


def test_ligne_lisible_avec_compte_et_tache(capsys, monkeypatch):
    journal.configurer(json_=False)
    monkeypatch.setattr(db, "compte_actuel", lambda: 3)
    with journal.contexte(tache="fiche", revision=88, vide=None):
        journal.ecrire("worker", "fiche prête", pages=2)
    ligne = capsys.readouterr().out.strip()
    assert " worker " in ligne and "fiche prête" in ligne
    assert "compte=3 pages=2 revision=88 tache=fiche" in ligne and "vide" not in ligne
    journal.ecrire("worker", "hors tâche")
    assert "tache=" not in capsys.readouterr().out


def test_json_pour_jq(capsys, monkeypatch):
    monkeypatch.setattr(db, "compte_actuel", lambda: None)
    journal.configurer(json_=True)
    try:
        journal.ecrire("actualites", "12 articles", n=12)
        d = json.loads(capsys.readouterr().out)
        assert d["module"] == "actualites" and d["event"] == "12 articles" and d["n"] == 12 and "compte" not in d
    finally:
        journal.configurer(json_=False)
