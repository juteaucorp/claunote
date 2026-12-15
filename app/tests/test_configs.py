"""Carnet de configs SISR (B6) : notes de genre « config », couleurs Cisco, Explique, flashcards des commandes."""
import pytest

from claunote import configs, db
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_notes import carnet  # noqa: F401  (notes en mémoire)
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


def test_nouvelle_config_puis_carnet(client, carnet):
    page = client.get("/notes/nouvelle?genre=config").text
    assert 'name="genre" value="config"' in page and "switchport access vlan 10" in page
    r = client.post("/notes", data={"titre": "SW1 salle B12", "contenu": configs.MODELE, "genre": "config"},
                    follow_redirects=False)
    config_id = int(r.headers["location"].rsplit("/", 1)[1])
    client.post("/notes", data={"titre": "Cours de maths", "contenu": "x"})
    assert carnet.notes[config_id]["genre"] == "config"
    liste = client.get("/notes?genre=config").text
    assert "SW1 salle B12" in liste and "Cours de maths" not in liste and "pastille-config" in liste
    assert "Nouvelle config" in liste
    page = client.get(f"/notes/{config_id}").text
    assert "Explique cette config" in page and "Flashcards des commandes" in page and 'href="/notes?genre=config"' in page
    apercu = client.post("/notes/apercu", data={"contenu": configs.MODELE}).text
    assert 'class="code-hl"' in apercu and "language-cisco" in apercu   # Aperçu : bloc ```cisco coloré (code_couleur.py)
    copie = client.post(f"/notes/{config_id}/dupliquer", follow_redirects=False).headers["location"]
    assert carnet.notes[int(copie.rsplit("/", 1)[1])]["genre"] == "config"


def test_explique_et_flashcards(client, carnet, monkeypatch):
    from claunote.pages import notes as pages_notes
    crees = []
    monkeypatch.setattr(db, "creer_revision", lambda genre, sujet, doc_ids, **k: crees.append((genre, sujet, doc_ids, k)) or 77)
    monkeypatch.setattr(db, "demander_scan", lambda **_: None)
    config_id = int(client.post("/notes", data={"titre": "R1", "contenu": "```cisco\nhostname R1\n```", "genre": "config"},
                                follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    note_id = int(client.post("/notes", data={"titre": "Note", "contenu": "x"},
                              follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    r = client.post(f"/notes/{config_id}/expliquer", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/revision/77"
    client.post(f"/notes/{config_id}/commandes")
    assert [(g, s, d, k["note_ids"]) for g, s, d, k in crees] == [
        ("fiche", "Explication de la config « R1 »", [], [config_id]), ("cartes", "Commandes de « R1 »", [], [config_id])]
    assert "ligne par ligne" not in crees[0][3]["consigne"] and "bloc par bloc" in crees[0][3]["consigne"]
    assert client.post(f"/notes/{note_id}/expliquer").status_code == 404   # une note ordinaire n'est pas une config
    assert pages_notes.configs is configs


def test_sans_forfait_refuse_proprement():
    from claunote import comptes
    assert comptes.creation_ia("/notes/3/expliquer", "POST") and comptes.creation_ia("/notes/3/commandes", "POST")
    assert comptes.creation_ia("/reviser/points-faibles", "POST") and not comptes.creation_ia("/notes/3/archiver", "POST")


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_en_base(base):
    with db.pour_compte(1):
        config = db.creer_note("SW1", configs.MODELE, "BTS1", "SISR", genre="config")
        db.creer_note("Cours", "x", "BTS1", "SISR")
        assert [n["titre"] for n in db.notes(genre="config")] == ["SW1"]
        assert {n["genre"] for n in db.notes()} == {"config", "note"}
        rev = db.revision(configs.expliquer(db.note(config["id"])))
    assert rev["note_ids"] == [config["id"]] and rev["matiere"] == "SISR" and rev["niveau"] == "BTS1"
    assert rev["genre"] == "fiche" and rev["statut"] == "en_attente"
