"""Page Cursus : les années déjà portées par des données, tous comptes confondus, sur une vraie base PostgreSQL.

Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py).
"""
import pytest

from claunote import db
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def test_annees_utilisees_par_tous_les_comptes(base):
    camille = db.creer_compte("camille", "h", "invite", ["organiser"])
    with db.pour_compte(camille):
        db.definir_formation("L2", "Licence Informatique")
    with db.pour_compte(1):
        db.definir_formation("BTS1", "BTS SIO")
        db.definir_formation("BTS2", "BTS SIO")
        # L'admin, sans « Tout voir », compte aussi la L2 de Camille : la retirer lui ferait perdre sa formation
        assert db.niveaux_utilises() == {"L2": 1, "BTS1": 1, "BTS2": 1}
