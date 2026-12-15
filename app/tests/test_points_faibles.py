"""Points faibles par notion (B4) : réponses de quiz question par question + flashcards, groupées par notion."""
import json

import pytest

from claunote import db, points_faibles
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

QUESTIONS = [{"question": "Rôle d'un VLAN ?", "choix": ["a", "b"], "reponse": 0, "source": "D1"},
             {"question": "Qu'est-ce qu'une route par défaut ?", "choix": ["a", "b"], "reponse": 1, "source": "D2"},
             {"question": "Trunk 802.1Q ?", "choix": ["a", "b"], "reponse": 0, "source": "D1"},
             {"question": "Culture G", "choix": ["a", "b"], "reponse": 0, "source": "IA"}]


def test_reponses_d_un_passage():
    rev = {"id": 9, "genre": "quiz", "sujet": "Réseaux", "matiere": "SISR", "contenu": json.dumps(QUESTIONS),
           "reperes": {"D1": 11, "D2": 12}}
    lignes = points_faibles.reponses_du_quiz(rev, [0, 3], 4)
    assert [(l["question"], l["juste"], l["doc_id"]) for l in lignes] == [(0, False, 11), (1, True, 12), (2, True, 11),
                                                                       (3, False, None)]
    assert all(l["notion"] == "Réseaux" and l["matiere"] == "SISR" for l in lignes)
    assert points_faibles.reponses_du_quiz({**rev, "contenu": "pas du json"}, [0], 4) == []


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_points_faibles_par_notion(base):
    with db.connect() as c:
        vlan = c.execute("INSERT INTO documents (kdrive_id, nom, titre, matiere, tags, compte_id) "
                         "VALUES (1, 'vlan.pdf', 'Les VLAN', 'SISR', '{VLAN}', 1) RETURNING id").fetchone()["id"]
        routage = c.execute("INSERT INTO documents (kdrive_id, nom, titre, matiere, compte_id) "
                            "VALUES (2, 'routage.pdf', 'Routage statique', 'SISR', 1) RETURNING id").fetchone()["id"]
        rev_id = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu, reperes, matiere, compte_id) "
                           "VALUES ('quiz', 'Réseaux', %s, 'pret', %s, %s, 'SISR', 1) RETURNING id",
                           ([vlan, routage], json.dumps(QUESTIONS), json.dumps({"D1": vlan, "D2": routage}))
                           ).fetchone()["id"]
        paquet = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, reperes, matiere, compte_id) "
                           "VALUES ('cartes', 'Routage', %s, 'pret', %s, 'SISR', 1) RETURNING id",
                           ([routage], json.dumps({"D1": routage}))).fetchone()["id"]
        carte = c.execute("INSERT INTO cartes (revision_id, recto, verso, source) VALUES (%s, 'Route ?', 'r', 'D1') "
                          "RETURNING id", (paquet,)).fetchone()["id"]
        for note in (0, 4, 4, 4):   # flashcard de routage : 1 oubli sur 4
            c.execute("INSERT INTO revues_cartes (carte_id, note) VALUES (%s, %s)", (carte, note))
    rev = db.revision(rev_id)
    with db.pour_compte(1):
        for _ in range(2):   # deux passages : les questions VLAN toujours ratées
            points_faibles.noter_quiz(1, rev, [0, 2], 4)
        faibles = points_faibles.liste(1)
    par_notion = {p["notion"]: p for p in faibles}
    assert faibles[0]["notion"] == "VLAN" and par_notion["VLAN"]["taux"] == 100   # tag du cours
    assert par_notion["VLAN"]["doc_ids"] == [vlan] and par_notion["VLAN"]["matiere"] == "SISR"
    assert par_notion["Routage statique"]["ratees"] == 1 and par_notion["Routage statique"]["reponses"] == 6  # quiz + carte
    assert "Réseaux" not in par_notion   # « IA » sans cours : 2 réponses seulement, sous le minimum de 3
    titre, texte, lien = points_faibles.pour_rappel(1)
    assert titre == "Point faible : VLAN" and "4 réponses ratées sur 4 en SISR" in texte and lien.startswith("/reviser")
    assert points_faibles.liste(2) == []   # un autre compte ne voit rien
    with db.pour_compte(1):
        quiz = db.revision(points_faibles.creer_quiz(1))
    assert quiz["genre"] == "quiz" and quiz["statut"] == "en_attente" and vlan in quiz["doc_ids"]
    assert "« VLAN » (SISR), 4 ratée(s) sur 4" in quiz["consigne"]


def test_page_reviser_et_quiz_cible(client, monkeypatch):
    from claunote.pages import reviser as pages_reviser
    monkeypatch.setattr(points_faibles, "liste", lambda compte_id, limite=8: [
        {"notion": "VLAN", "matiere": "SISR", "doc_ids": [1], "reponses": 4, "ratees": 3, "taux": 75}])
    page = client.get("/reviser").text
    assert 'id="points-faibles"' in page and "VLAN" in page and "3 ratées sur 4" in page and "75 %" in page
    monkeypatch.setattr(pages_reviser.points_faibles, "creer_quiz", lambda compte_id: 42)
    r = client.post("/reviser/points-faibles", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/revision/42"
    monkeypatch.setattr(pages_reviser.points_faibles, "creer_quiz", lambda compte_id: None)
    assert client.post("/reviser/points-faibles", follow_redirects=False).headers["location"] == "/reviser"
