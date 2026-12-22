from datetime import date

import pytest

from claunote.agent import Analyse
from claunote.rangement import dossier, est_classe, niveau_depuis_dossier, nouveau_nom


def test_est_classe():
    ok = Analyse("t", niveau="BTS1", matiere="Réseaux", type="TP", confiance=0.8)
    assert est_classe(ok)
    assert not est_classe(Analyse("t", niveau="BTS1", matiere="Réseaux", type="TP", confiance=0.6))
    assert not est_classe(Analyse("t", niveau=None, matiere="Réseaux", type="TP", confiance=0.9))


def test_dossier():
    assert dossier("BTS1", "Réseaux", "TP") == ["archives", "BTS1", "Réseaux", "TP"]


def test_nouveau_nom():
    a = Analyse("t", titre="Les VLAN : configuration", date=date(2025, 3, 12))
    assert nouveau_nom(a, "SCAN_0012.PDF") == "2025-03-12_les-vlan-configuration.pdf"
    assert nouveau_nom(Analyse("t"), "scan 3.pdf") == "scan-3.pdf"


@pytest.mark.parametrize("dossiers, niveau", [
    (["Terminale", "Histoire", "Première guerre mondiale"], "Terminale"),   # année choisie au dépôt
    (["BTS2", "Révisions BTS1"], "BTS2"),
    (["Histoire", "Seconde guerre mondiale"], None), (["3e trimestre"], None), (["Maths", "1ère partie"], None),
    (["6e", "2e trimestre"], "6e"), (["Première", "3e_trimestre"], "Première"),
    (["Lycée", "Première", "Maths"], "Première"), (["Vrac", "3ème"], "3e")])
def test_annee_lue_dans_les_dossiers(dossiers, niveau):
    assert niveau_depuis_dossier(dossiers) == niveau
