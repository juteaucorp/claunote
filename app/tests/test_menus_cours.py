"""Menus de Cours, d'un cours et d'Ajouter : chaque réglage montré seulement à qui peut s'en servir."""
import datetime as dt

from claunote import comptes, db
from tests.test_notes import _invite
from tests.test_site import anonyme, client  # noqa: F401  (fixtures)

DEPOT = {"kdrive_id": 9, "nom": "scan.pdf", "le": dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc), "doc": 1, "statut": "classe",
         "titre": "<b>VLAN</b>", "niveau": "BTS1", "matiere": "Réseaux", "type": "TP", "relire": False, "decision": None, "sur": None,
         "groupe": None, "personnel": False}


def test_reglages_d_un_cours_et_corriger_selon_les_droits(client, faux_comptes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "depots_recents", lambda limite: [DEPOT, {**DEPOT, "kdrive_id": 10, "doc": None, "statut": None,
                                                                      "titre": None, "decision": "inutile"}])
    monkeypatch.setattr(db, "nb_import_a_confirmer", lambda: 2)
    page = client.get("/deposer").text
    assert "rangé dans Réseaux · TP · BTS1" in page and "/doc/1?reglages=1#classement" in page and "<b>VLAN" not in page
    assert "2 fichiers attendent ton avis" in page and 'href="/import"' in page
    i = _invite(client, faux_comptes, ["bibliotheque", "deposer"])
    page = client.get("/deposer").text
    assert "rangé dans Réseaux" in page and 'href="/doc/1"' in page        # il suit ses dépôts…
    assert "Corriger" not in page and 'href="/import"' not in page and "ton avis" not in page   # …sans lien qui répondrait 403
    doc = client.get("/doc/1").text
    assert 'action="/doc/1/tags"' not in doc and 'id="classement"' not in doc and 'id="choix-vue"' in doc
    assert 'href="/deposer"' in client.get("/bibliotheque").text
    faux_comptes.comptes[i]["droits"] = ["bibliotheque"]
    comptes.oublier()
    assert client.get("/deposer").status_code == 403
    assert 'class="bouton principal" href="/deposer"' not in client.get("/bibliotheque").text
