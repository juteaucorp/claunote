"""Modèle de la recherche par le sens (modele_sens.py) : lequel, et comment on lui parle."""
import importlib

import pytest

from claunote import modele_sens, recherche


@pytest.fixture
def recharger(monkeypatch):
    yield lambda valeur: (monkeypatch.setenv("OLLAMA_EMBED", valeur), importlib.reload(modele_sens))[1]
    monkeypatch.undo()
    importlib.reload(modele_sens)


@pytest.mark.parametrize("valeur", ["", " ", "nomic-embed-text", "nomic-embed-text:latest"])
def test_l_ancien_modele_recopie_dans_le_env_est_remplace(recharger, valeur):
    assert recharger(valeur).MODELE == "embeddinggemma:300m-qat-q8_0"


def test_un_autre_modele_choisi_est_respecte_et_recalcule(recharger):
    avant = modele_sens.SIGNATURE
    m = recharger("bge-m3")
    assert m.MODELE == "bge-m3" and m.SIGNATURE != avant
    assert m.question("un VLAN ?") == "un VLAN ?" and m.document("VLAN", "texte") == "VLAN\ntexte"   # pas de consigne Gemma


def test_consignes_d_embeddinggemma():
    assert modele_sens.question("c'est quoi un VLAN ?") == "task: search result | query: c'est quoi un VLAN ?"
    assert modele_sens.document("TP\n VLAN", "Un trunk") == "title: TP VLAN | text: Un trunk"
    assert modele_sens.document(None, "Un trunk") == "title: none | text: Un trunk"
    assert modele_sens.document_titre_en_tete("OSPF\n\nprotocole de routage") == "title: OSPF | text: protocole de routage"
    assert modele_sens.document_titre_en_tete("Un titre d'article seul") == "title: none | text: Un titre d'article seul"


def test_fusion_le_sens_d_abord_puis_les_mots():
    ordre = [i for i, _ in recherche.fusion([1, 2], [(3, 0.3), (1, 0.32), (2, 0.9)])]
    assert ordre == [1, 3, 2]                                          # 1 : presque aussi proche, et il a les mots
    assert [i for i, _ in recherche.fusion([5, 6, 7], [])] == [5, 6, 7]   # sans le sens : l'ordre des mots
