"""État interne, notifications et appareils abonnés : jamais lisibles directement au nom d'un compte (rôle
claunote_compte), seulement par les fonctions de db.py, qui gardent leurs filtres et la lecture seule."""
import os

import psycopg
import pytest

from claunote import db

URL = os.environ.get("CLAUNOTE_TEST_DB")
pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


@pytest.fixture
def base(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    db.fermer()
    db._pool = None
    db._etat_connexion.clear()
    with db.connect() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db._etat["le"] = 0
    db.init()
    with db.connect() as c:
        c.execute("INSERT INTO comptes (id, identifiant, role) VALUES (2, 'camille', 'invite') ON CONFLICT DO NOTHING")
    yield
    db.fermer()
    db._pool = None


def test_etat_et_notifications_fermes_au_role_compte(base):
    db.etat_ecrire("pronote_ical:2", "https://secret")
    db.notifier("cle-1", "Titre", "corps")
    with db.pour_compte(2, False):
        for table in ("etat", "notifications", "abonnements_push", "reglages"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as c:
                c.execute(f"SELECT * FROM {table}")
        # Les fonctions de db.py, elles, marchent toujours au nom du compte
        db._etat["le"] = 0
        assert db.etat_valeur("pronote_ical:2") == "https://secret"
        assert db.etat_frais("pronote_ical:2") == "https://secret"
        db.etat_ecrire("apparence:2", "sombre")
        assert db.notification_connue("cle-1")
        assert db.notifier("cle-2", "Autre", "texte")
        db.enregistrer_abonnement("https://push/1", "p", "a", "iPhone")
        assert [a["endpoint"] for a in db.abonnements()] == ["https://push/1"]
    assert db.etat_frais("apparence:2") == "sombre"
    with db.connect() as c:
        assert c.execute("SELECT compte_id FROM notifications WHERE cle = 'cle-2'").fetchone()["compte_id"] == 2
        assert c.execute("SELECT compte_id FROM abonnements_push").fetchone()["compte_id"] == 2


def test_voir_en_tant_que_reste_en_lecture_seule_sur_l_etat(base):
    with db.pour_compte(2, False), db.lecture_seule():
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            db.etat_ecrire("apparence:2", "sombre")
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            db.notifier("cle-3", "Titre", "corps")
    assert db.etat_frais("apparence:2") is None


def _secret_en_base() -> str:
    with db.sans_compte(), db.connect() as c:
        return c.execute("SELECT valeur FROM etat WHERE cle = 'secret_session'").fetchone()["valeur"]


def test_cle_de_session_chiffree_sans_deconnecter_personne(base, monkeypatch, tmp_path):
    from claunote import reglages
    monkeypatch.setattr(reglages, "CLE", tmp_path / "absent" / "claunote.key")
    avant = db.secret_session()                                 # sans volume secrets : en clair, comme avant
    assert avant == _secret_en_base() == db.secret_session() and not (tmp_path / "absent").exists()
    monkeypatch.setattr(reglages, "CLE", tmp_path / "claunote.key")
    assert db.secret_session() == avant                         # convertie sur place : mêmes sessions
    garde = _secret_en_base()
    assert garde.startswith("chiffre:") and avant not in garde
    assert db.secret_session() == avant and _secret_en_base() == garde


def test_cle_de_session_illisible_jamais_remplacee_par_le_texte_de_la_base(base, monkeypatch, tmp_path):
    """Base restaurée avec une autre clé, ou volume absent : nouvelle clé au hasard, jamais ce qui se lit en base."""
    from claunote import reglages
    monkeypatch.setattr(reglages, "CLE", tmp_path / "claunote.key")
    ancienne = db.secret_session()
    garde = _secret_en_base()
    monkeypatch.setattr(reglages, "CLE", tmp_path / "absent" / "claunote.key")
    assert db.secret_session() not in (garde, ancienne) and _secret_en_base() == garde   # le volume peut revenir
    (tmp_path / "claunote.key").unlink()
    monkeypatch.setattr(reglages, "CLE", tmp_path / "claunote.key")
    neuve = db.secret_session()
    assert neuve not in (garde, ancienne) and db.secret_session() == neuve
