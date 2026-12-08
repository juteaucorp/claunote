"""Double authentification des admins (verrou.py) dans une vraie base : table fermée au rôle des comptes, secret
figé une fois actif, un code jamais accepté deux fois."""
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
    yield
    db.fermer()
    db._pool = None


def test_totp_admin(base):
    assert db.totp_admin(1) is None
    assert db.totp_preparer(1, "s1") and db.totp_preparer(1, "s2")   # pas encore actif : nouveau QR code permis
    assert db.totp_admin(1)["secret"] == "s2" and not db.totp_admin(1)["actif"]
    assert db.totp_activer(1, 100) and not db.totp_activer(1, 101)
    assert not db.totp_preparer(1, "s3") and db.totp_admin(1)["secret"] == "s2"   # figé une fois actif
    assert not db.totp_reussite(1, 100) and db.totp_reussite(1, 101) and not db.totp_reussite(1, 101)
    assert db.totp_echec(1) == 1 and db.totp_echec(1) == 2
    db.totp_bloquer(1, None)
    assert db.totp_reussite(1, 102) and db.totp_admin(1)["echecs"] == 0
    with db.pour_compte(1, False):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as c:
            c.execute("SELECT * FROM totp_admin")
    db.totp_effacer(1)
    assert db.totp_admin(1) is None
    db.cles_du_compte(1)
