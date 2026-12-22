"""Petits défauts d'interface : mots des messages, onglet ouvert visible, cibles au doigt, noms jamais coupés."""
import json
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

from claunote import db, main
from tests.test_site import anonyme, client  # noqa: F401  (mêmes fausses données que les tests HTTP)

SOURCES = Path(main.__file__).parent


def _message(r) -> str:
    return json.loads(unquote(re.search(r"claunote_fait=([^;]*)", r.headers["set-cookie"])[1]))["t"]


def test_message_apres_public_ou_prive(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "rendre_matiere", lambda *a: None)
    monkeypatch.setattr(db, "changer_visibilite", lambda *a: True)
    monkeypatch.setattr(db, "revision", lambda i: {"id": i, "genre": "fiche"})

    def envoyer(adresse, valeur, **champs):
        return _message(client.post(adresse, data={"valeur": valeur, **champs}, follow_redirects=False))
    matiere = {"niveau": "BTS1", "matiere": "Anglais"}
    assert envoyer("/bibliotheque/visibilite", "public", **matiere) == "Anglais est maintenant publique"
    assert envoyer("/bibliotheque/visibilite", "prive", **matiere) == "Anglais est maintenant privée"
    assert envoyer("/doc/1/visibilite", "public") == "Ce cours est maintenant public"
    assert envoyer("/doc/1/visibilite", "matiere") == "Ce cours suit maintenant sa matière"
    assert envoyer("/notes/1/visibilite", "prive") == "Cette note est maintenant privée"
    assert envoyer("/revision/1/visibilite", "public") == "Cette révision est maintenant publique"
    assert envoyer("/campagne/1/visibilite", "prive") == "Cette campagne est maintenant privée"


def test_auteurs_une_seule_fois(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "bibliotheque_partagee", lambda: [
        {"niveau": "BTS1", "matiere": "Anglais", "type": t, "n": 1, "auteurs": a}
        for t, a in (("Cours", ["Camille", "admin"]), ("TD", ["admin"]), ("TP", ["Camille"]))])
    page = client.get("/bibliotheque").text
    assert page.count("admin, Camille") == 1 and page.count("<strong>Anglais</strong>") == 1 and "3 documents" in page


def test_claunote_et_jamais_l_agent():
    """Le texte affiché dit « Claunote » (commentaires Jinja mis à part)."""
    fautifs = [f.name for f in (SOURCES / "templates").glob("*.html")
               if re.search(r"\bl['’]agent\b", re.sub(r"\{#.*?#\}|\|replace\([^)]*\)", "", f.read_text("utf-8"), flags=re.S), re.I)]
    assert not fautifs


@pytest.mark.parametrize("adresse", ["/deposer", "/a-verifier"])
def test_pas_d_inbox_dans_ajouter_ni_a_verifier(client, adresse):  # noqa: F811
    assert "inbox" not in client.get(adresse).text
