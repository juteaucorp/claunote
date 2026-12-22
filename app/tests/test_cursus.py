"""Cursus défini par l'admin (cursus.py) : années dans l'ordre, suggestions, reconnaissance, garde-fous."""
import json

import pytest

from claunote import agent, cursus, db, demande, formations, rangement

LICENCE = {"formations": [
    {"nom": "Lycée", "options": ["Générale", "STMG"], "annees": [
        {"code": "Seconde", "libelle": "Seconde"}, {"code": "Première", "libelle": "Première"},
        {"code": "Terminale", "libelle": "Terminale", "alias": ["tle"]}]},
    {"nom": "Licence", "options": ["Informatique", "Droit"], "annees": [
        {"code": "L1", "libelle": "1re année"}, {"code": "L2", "libelle": "2e année", "alias": ["licence 2"]},
        {"code": "L3", "libelle": "3e année"}]},
    {"nom": "Master", "options": ["MIAGE"], "annees": [{"code": "M1", "libelle": "1re année"},
                                                       {"code": "M2", "libelle": "2e année"}]},
]}


@pytest.fixture
def etat(monkeypatch):
    e = {}
    monkeypatch.setattr(db, "etat_valeur", lambda k: e.get(k))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: e.update({k: v}))
    monkeypatch.setattr(cursus, "_cache", {"brut": object(), "cursus": None, "erreur_le": 0.0})
    return e


def test_sans_cursus_rien_ne_change(etat):
    assert list(agent.NIVEAUX) == ["6e", "5e", "4e", "3e", "Seconde", "Première", "Terminale", "BTS1", "BTS2"]
    assert not cursus.personnalise()


def test_le_cursus_de_l_admin_remplace_les_annees(etat):
    cursus.enregistrer(LICENCE)
    assert list(agent.NIVEAUX) == ["Seconde", "Première", "Terminale", "L1", "L2", "L3", "M1", "M2"]
    assert "L2" in agent.NIVEAUX and "BTS1" not in agent.NIVEAUX and agent.NIVEAUX.index("M1") == 6
    assert list(reversed(agent.NIVEAUX))[0] == "M2" and ", ".join(agent.NIVEAUX).startswith("Seconde, ")
    assert "L2 (Licence, 2e année)" in cursus.pour_prompt()
    assert cursus.suggestions("L3") == ["Licence Informatique", "Licence Droit"]
    assert cursus.suggestions("Terminale") == ["Terminale générale", "Terminale STMG"]
    assert cursus.suggestions("M1") == ["Master MIAGE"]
    assert formations.annee_lisible("M2") == "Master, 2e année"
    assert formations.suggestions("L1") == ["Licence Informatique", "Licence Droit"]


def test_l_ia_classe_dans_les_annees_du_cursus(etat):
    cursus.enregistrer(LICENCE)
    assert agent._choix("L2 (Licence, 2e année)", agent.NIVEAUX) == "L2"
    assert agent._choix("BTS1", agent.NIVEAUX) is None


@pytest.mark.parametrize("dossiers, attendu", [
    (["Fac", "L2", "Algo"], "L2"), (["Licence 2"], "L2"), (["M1 MIAGE"], "M1"), (["Tle"], "Terminale"),
    (["2023", "Première"], "Première"), (["BTS SIO 2"], None),
])
def test_annee_lue_dans_les_dossiers(etat, dossiers, attendu):
    cursus.enregistrer(LICENCE)
    assert rangement.niveau_depuis_dossier(dossiers) == attendu


def test_annee_dite_dans_une_demande(etat):
    cursus.enregistrer(LICENCE)
    assert demande.trouver_niveaux(demande._Lecture("fiche d'algo de L2 et de M1"))[0] == ["L2", "M1"]


def test_nettoyer_refuse_codes_dangereux_et_doublons():
    c = cursus.nettoyer({"formations": [
        {"nom": "A", "annees": [{"code": "X/1"}, {"code": "N1"}, {"code": "n1"}, {"code": "<b>"}, {"code": "N2|x"}]},
        "pas un dict", {"nom": "", "annees": []}]})
    assert c == {"formations": [{"nom": "A", "options": [], "annees": [{"code": "N1", "libelle": "N1", "alias": []}]}]}


def test_modifier_une_formation(etat):
    cursus.enregistrer(LICENCE)
    cursus.modifier(1, "Licence", "Informatique\nMaths, Physique", "L1 = 1re année ; licence 1, l 1\nL2\nL3", {})
    f = cursus.lire()["formations"][1]
    assert f["options"] == ["Informatique", "Maths", "Physique"]
    assert f["annees"][0] == {"code": "L1", "libelle": "1re année", "alias": ["licence 1", "l 1"]}
    assert cursus.texte_annees(f).splitlines()[0] == "L1 = 1re année ; licence 1, l 1"


def test_une_annee_utilisee_garde_son_code(etat):
    cursus.enregistrer(LICENCE)
    with pytest.raises(cursus.Refus, match="L3 \\(4 éléments\\)"):
        cursus.modifier(1, "Licence", "", "L1\nL2\nL3bis", {"L3": 4})
    with pytest.raises(cursus.Refus, match="M1"):
        cursus.supprimer(2, {"M1": 1})
    cursus.modifier(1, "Licence", "", "L1\nL2\nL3 = Troisième année", {"L3": 4})   # libellé : oui
    assert cursus.annee("L3")["libelle"] == "Troisième année"
    with pytest.raises(cursus.Refus, match="existe déjà"):
        cursus.modifier(2, "Master", "", "M1\nL1", {})
    with pytest.raises(cursus.Refus, match="code d'année"):
        cursus.modifier(2, "Master", "", "M1\nM/2", {})


def test_ajouter_un_modele_sans_collision(etat):
    cursus.enregistrer(LICENCE)
    cursus.ajouter("licence", {})
    assert cursus.lire()["formations"][-1]["annees"][0]["code"] == "L1-2"
    cursus.ajouter("bts", {})
    assert cursus.codes()[-2:] == ["BTS1", "BTS2"]
    cursus.deplacer(len(cursus.lire()["formations"]) - 1, -1, {})
    assert cursus.lire()["formations"][-2]["nom"] == "BTS"
    with pytest.raises(cursus.Refus):
        cursus.ajouter("inconnu", {})


def test_cursus_illisible_revient_au_defaut(etat):
    etat[cursus.CLE] = "{pas du json"
    assert cursus.codes()[-1] == "BTS2"
    etat[cursus.CLE] = json.dumps({"formations": []})
    assert cursus.codes()[0] == "6e"


def test_vrai_cursus_juste_apres_l_allumage_de_la_vm(etat, monkeypatch):
    """time.monotonic() part de l'allumage : les 30 premières secondes passaient pour une panne de la base."""
    import importlib
    import types
    frais = importlib.util.module_from_spec(importlib.util.find_spec("claunote.cursus"))
    frais.__spec__.loader.exec_module(frais)
    monkeypatch.setattr(frais, "time", types.SimpleNamespace(monotonic=lambda: 10.0))
    etat[cursus.CLE] = json.dumps(LICENCE)
    assert "L1" in [a["code"] for f in frais.lire()["formations"] for a in f["annees"]]
