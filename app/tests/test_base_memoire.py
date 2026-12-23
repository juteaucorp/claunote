"""Mémoire perso de l'IA (memoire.py) sur une vraie base PostgreSQL : apprentissage sans IA, privée par compte,
effaçable, lue dans les consignes. Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE."""
import datetime as dt
import json

import pytest

from claunote import db, memoire, profil
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

ETAT = {"fsrs": {}, "echeance": dt.datetime.now(dt.timezone.utc), "prochaine": dt.date.today(), "intervalle": 0,
        "repetitions": 1, "retenue": 0.5, "stabilite": 1.0, "difficulte": 5.0}


def _paquet(compte=None):
    with db.pour_compte(compte):
        doc = db.creer(100 + (compte or 0), "ports.pdf")
        db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours", titre="Ports")
        rev = db.creer_revision("cartes", "Ports", [doc])
        db.maj_revision(rev, "pret", contenu="x")
        db.creer_cartes(rev, [{"recto": "Port de SSH ?", "verso": "22"}])
        return db.cartes(rev)[0]["id"]


def test_flashcard_oubliee_puis_maitrisee(base):  # noqa: F811
    carte = _paquet()
    with db.pour_compte(1):
        db.maj_carte(carte, 0, ETAT)
        memoire.apres_carte(carte)
        assert memoire.liste() == []                  # un seul oubli : rien
        db.maj_carte(carte, 0, ETAT)
        memoire.apres_carte(carte)
        [s] = memoire.liste()
        assert s["genre"] == "erreur" and s["matiere"] == "Réseaux" and "Port de SSH" in s["texte"] and s["poids"] == 2
        assert "Port de SSH" in profil.adapter("Fais une fiche sur Réseaux.", "fiche")
        assert "Port de SSH" not in profil.adapter("Classe ce document.", "analyse")   # pas une création
        for _ in range(3):
            db.maj_carte(carte, 4, ETAT)
            memoire.apres_carte(carte)
        assert memoire.liste() == []                  # 3 « Bien » de suite : réglé


def test_privee_par_compte_meme_pour_tout_voir(base):  # noqa: F811
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(invite):
        memoire.ajouter(invite, "je confonds VLAN natif et VLAN de gestion", "difficulte")
        assert len(memoire.liste(invite)) == 1
    with db.pour_compte(1, tout_voir=True):
        assert memoire.liste(invite) == []           # même « Tout voir » ne la lit pas
        with db.connect() as c:
            assert c.execute("SELECT count(*) AS n FROM souvenirs").fetchone()["n"] == 0
            with pytest.raises(Exception):
                c.execute("INSERT INTO souvenirs (compte_id, cle, genre, texte, source) "
                          "VALUES (%s, 'x', 'erreur', 'pirate', 'moi')", (invite,))
    with db.pour_compte(1):
        assert "VLAN natif" not in memoire.bloc(1)
    with db.pour_compte(invite):
        assert "VLAN natif" in memoire.bloc(invite)
    db.supprimer_compte(invite)
    with db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM souvenirs").fetchone()["n"] == 0


def test_quiz_ratees_moyenne_et_reussite(base):  # noqa: F811
    with db.pour_compte(1):
        doc = db.creer(5, "vlan.pdf")
        db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours", titre="VLAN")
        questions = [{"question": f"Question {i} sur les VLAN ?", "choix": ["a", "b"], "reponse": 1} for i in range(4)]
        ids = []
        for _ in range(2):
            r = db.creer_revision("quiz", "VLAN", [doc])
            db.maj_revision(r, "pret", contenu=json.dumps(questions))
            db.marquer_fait(r, True, {"bonnes": 1, "total": 4})
            ids.append(r)
        rev = db.revision(ids[0])

        def cle(i):
            return f"quiz:{rev['id']}:{memoire._empreinte(questions[i]['question'])}"
        memoire.apres_quiz(rev, [0, 2, 99])
        textes = {s["cle"]: s for s in memoire.liste()}
        assert set(textes) == {cle(0), cle(2), next(k for k in textes if k.startswith("quiz-matiere:"))}
        assert "bonne réponse : b" in textes[cle(0)]["texte"]
        assert "25 %" in next(s["texte"] for k, s in textes.items() if k.startswith("quiz-matiere:"))
        # Refait : la 0 est juste cette fois, et la moyenne remonte
        for r in ids:
            db.marquer_fait(r, True, {"bonnes": 4, "total": 4})
        memoire.apres_quiz(rev, [2])
        assert {s["cle"] for s in memoire.liste()} == {cle(2)}
        # Quiz refait : réussir la nouvelle question 3 ne règle pas l'erreur sur l'ancienne
        neuves = [{**q, "question": f"Autre question {i} ?"} for i, q in enumerate(questions)]
        memoire.apres_quiz({**rev, "contenu": json.dumps(neuves)}, [])
        assert {s["cle"] for s in memoire.liste()} == {cle(2)}


def test_oublier_ne_revient_pas_et_tout_effacer(base):  # noqa: F811
    carte = _paquet()
    with db.pour_compte(1):
        for _ in range(2):
            db.maj_carte(carte, 0, ETAT)
        memoire.apres_carte(carte)
        [s] = memoire.liste()
        assert memoire.oublier(1, s["id"])
        db.maj_carte(carte, 0, ETAT)
        memoire.apres_carte(carte)
        assert memoire.liste() == []                  # effacé par l'élève : pas réappris
        with db.connect() as c:
            assert c.execute("SELECT texte FROM souvenirs").fetchone()["texte"] == ""   # texte vidé
        memoire.ajouter(1, "j'aime les schémas")
        assert len(memoire.liste()) == 1
        assert memoire.tout_effacer(1) == 2
        memoire.apres_carte(carte)                    # les oublis d'avant l'effacement ne comptent plus
        assert memoire.liste() == []


def test_coupee_rien_appris_rien_lu(base):  # noqa: F811
    with db.pour_compte(1):
        memoire.ajouter(1, "je révise dans le train")
        memoire.regler(1, active=False)
        assert memoire.bloc(1) == "" and not memoire.ajouter(1, "autre chose")
        assert memoire.apres_question("retiens que je suis en alternance", 1) is None
        memoire.regler(1, active=True)
        assert memoire.apres_question("Retiens que je suis en alternance chez un FAI", 1) == "je suis en alternance chez un FAI"
        assert len(memoire.liste()) == 2


def test_oral_copie_et_style(base):  # noqa: F811
    with db.pour_compte(1):
        rev = {"id": 7, "matiere": "Cybersécurité", "compte_id": 1}
        memoire.apres_oral(rev, {"a_revoir": ["la différence chiffrement / hachage"], "expression": ["parle plus lentement"]})
        memoire.apres_oral(rev, {"a_revoir": ["les certificats X.509"], "expression": []})   # remplace le précédent
        textes = [s["texte"] for s in memoire.liste()]
        assert any("X.509" in t for t in textes) and not any("hachage" in t for t in textes)
        assert any("parle plus lentement" in t for t in textes)
        copie = "# Correction\n## Tes erreurs\n- rien\n## À retravailler en priorité\n1. **Le masque** /26 [D1]\n2. Les ACL\n"
        memoire.apres_copie({"id": 8, "matiere": "Réseaux"}, copie)
        assert {"à retravailler (copie corrigée) : Le masque /26", "à retravailler (copie corrigée) : Les ACL"} <= {
            s["texte"] for s in memoire.liste()}
        memoire.apres_question("tu peux expliquer plus simplement ?", 1)
        assert "plus simples" not in memoire.bloc(1)        # une fois : pas encore un style
        memoire.apres_question("j'ai pas compris, plus simple stp", 1)
        assert "plus simples" in memoire.bloc(1)


def test_elagage_garde_les_epingles(base, monkeypatch):  # noqa: F811
    monkeypatch.setattr(memoire, "MAX_SOUVENIRS", 3)
    with db.pour_compte(1):
        memoire.retenir(1, "a", "erreur", "premier", "quiz")
        [s] = memoire.liste()
        memoire.epingler(1, s["id"])
        for i in range(5):
            memoire.retenir(1, f"b{i}", "erreur", f"autre {i}", "quiz", poids=2)
        cles = {s["cle"] for s in memoire.liste()}
        assert "a" in cles and len(cles) == 4      # 3 + l'épinglé
