"""Session de 10 minutes (seance.py) : ce qu'elle choisit, ce qu'elle enregistre, à qui, et ce qu'elle fait quand il n'y
a rien. Sur une vraie base."""
import datetime as dt
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg.types.json import Jsonb

from claunote import db, points_faibles, revision, seance
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}
QUIZ = [{"question": f"Question {i} ?", "choix": ["bon", "faux"], "reponse": 0, "explication": "Car.", "source": "D1"} for i in range(6)]
FICHE = "# VLAN\n\n## Bases\n\n- **VLAN** : réseau logique\n- **Trunk** : lien qui porte plusieurs VLAN\n- **802.1Q** : norme du marquage\n"


def carte(n=1):
    return [{"g": "carte", "id": i, "p": "cartes"} for i in range(n)]


def question(n=1, p="faibles"):
    return [{"g": "question", "rev": 1, "i": i, "p": p} for i in range(n)]


def test_calibrage_sur_dix_minutes():
    plein = seance.repartir(carte(200), question(30), question(30, "programme"))
    assert 540 <= seance._duree(plein) <= 600
    assert [e["p"] for e in plein] == sorted((e["p"] for e in plein), key=["cartes", "faibles", "programme"].index)
    assert sum(e["p"] == "faibles" for e in plein) == 4 and sum(e["p"] == "programme" for e in plein) == 3
    # Peu de cartes : la place va aux points faibles, puis au programme
    peu = seance.repartir(carte(2), question(8), question(30, "programme"))
    assert sum(e["p"] == "faibles" for e in peu) == 8 and seance._duree(peu) <= 600
    assert seance.repartir(carte(3), [], []) == carte(3) and seance.minutes(carte(3)) == 1
    assert seance.repartir([], [], []) == []


def _vider(compte):
    """Un compte sans rien à réviser."""
    with db.connect() as c:
        c.execute("DELETE FROM revisions WHERE compte_id = %s", (compte,))
        c.execute("DELETE FROM campagnes WHERE compte_id = %s", (compte,))


def _support(compte, genre, contenu="[]", campagne=None, matiere="Réseaux"):
    with db.pour_compte(compte):
        r = db.creer_revision(genre, f"Mon {genre}", [], matiere=matiere, campagne_id=campagne)
        db.maj_revision(r, "pret", contenu=contenu)
    return r


def _paquet(compte, n):
    r = _support(compte, "cartes")
    with db.pour_compte(compte):
        db.creer_cartes(r, [{"recto": f"recto {i}", "verso": f"verso {i}"} for i in range(n)])
        return r, [k["id"] for k in db.cartes(r)]


def _tout(compte, camp_support="quiz"):
    """Deux cartes, une question ratée, un programme du jour."""
    _vider(compte)
    _, cartes = _paquet(compte, 2)
    quiz = _support(compte, "quiz", json.dumps(QUIZ))
    with db.pour_compte(compte):
        db.marquer_fait(quiz, True, {"bonnes": 5, "total": 6})
        points_faibles.noter_quiz(compte, db.revision(quiz), [3], 6)
    jour = dt.datetime.now(revision.PARIS).date()
    with db.connect() as c:
        camp = c.execute("INSERT INTO campagnes (titre, debut, fin, statut, programme, compte_id) VALUES ('C', %s, %s, 'pret', %s, %s) RETURNING id",
                         (jour, jour, Jsonb({"jours": [{"date": jour.isoformat(), "taches": [
                             {"quoi": "S'entraîner", "matiere": "Réseaux", "duree": 30, "support": camp_support},
                             {"quoi": "Relire l'annale", "matiere": "CEJM", "duree": 20, "support": ""}]}]}), compte)).fetchone()["id"]
    sup = _support(compte, camp_support, json.dumps(QUIZ) if camp_support == "quiz" else FICHE, camp)
    return cartes, quiz, camp, sup


def _etat(compte):
    return json.loads(db.etat_frais(f"seance:{compte}"))


def _champs(page):
    return {n: v for n, v in re.findall(r'<input type="hidden" name="(seance|n|vue)" value="([^"]*)"', page)}


def test_parcours_complet_d_un_invite(demo):
    moi = demo["camille"]
    cartes, quiz, camp, sup = _tout(moi)
    with parcours.client("camille") as c:
        assert "Session de 10 minutes" in c.get("/reviser").text and "Commencer" in c.get("/reviser").text
        assert c.post("/reviser/seance", headers=H).headers["location"] == "/reviser/seance"
        etapes = _etat(moi)["etapes"]
        assert [(e["p"], e["g"]) for e in etapes] == [("cartes", "carte")] * 2 + [("faibles", "question")] + [("programme", "question")] * 5
        assert (etapes[2]["rev"], etapes[2]["i"]) == (quiz, 3)
        page = c.get("/reviser/seance").text
        assert "0 sur 8" in page and "recto" in page and "Cartes à revoir" in page
        # Première carte ratée : elle repassera une fois
        c.post("/reviser/seance/repondre", data={**_champs(page), "note": 0}, headers=H)
        # Envoyée deux fois : une seule réponse
        page2 = c.get("/reviser/seance").text
        for _ in range(2):
            c.post("/reviser/seance/repondre", data={**_champs(page2), "note": 4}, headers=H)
        with db.connect() as b:
            assert [r["note"] for r in b.execute("SELECT note FROM revues_cartes WHERE carte_id = ANY(%s) ORDER BY id", (cartes,))] == [0, 4]
        assert len(_etat(moi)["etapes"]) == 9
        # Question : la correction s'affiche, l'actualiser ne la compte pas deux fois
        page = c.get("/reviser/seance").text
        assert "Question 3 ?" in page and "Points faibles" in page and "bonne réponse" not in page
        r = c.post("/reviser/seance/repondre", data={**_champs(page), "choix": 0}, headers=H)
        assert r.headers["location"] == "/reviser/seance?vu=2"
        assert "Bonne réponse" in c.get(r.headers["location"]).text and "Car." in c.get(r.headers["location"]).text
        with db.pour_compte(moi):
            assert not db.questions_ratees(moi)   # réussie : elle n'est plus un point faible
        # Arrêter, puis reprendre au même endroit
        c.post("/reviser/seance/arreter", headers=H)
        bilan = c.get("/reviser/seance").text
        assert "Session en pause" in bilan and "Reprendre (6 à faire)" in bilan and "2/3" in bilan and "recto 0" in bilan
        assert "Ta session est en pause" in c.get("/reviser").text
        avant = _etat(moi)["id"]
        c.post("/reviser/seance", headers=H)
        assert _etat(moi)["id"] == avant and "3 sur 9" in c.get("/reviser/seance").text
        for _ in range(5):
            page = c.get("/reviser/seance").text
            c.post("/reviser/seance/repondre", data={**_champs(page), "choix": 1}, headers=H)
        page = c.get("/reviser/seance").text
        assert "deuxième essai" in page and "recto 0" in page
        c.post("/reviser/seance/repondre", data={**_champs(page), "note": 4}, headers=H)
        fin = c.get("/reviser/seance").text
        assert "Session terminée" in fin and "2/8" in fin and "commencé dans cette session" in fin and "Relire l&#39;annale" in fin
        # La tâche n'est pas cochée toute seule ; on la coche depuis le bilan
        with db.pour_compte(moi):
            assert db.campagne(camp)["faits"] == []
        cle = re.search(r'name="cle" value="([^"]+)"', fin).group(1)
        c.post("/reviser/seance/tache", data={"campagne": camp, "cle": cle}, headers=H)
        with db.pour_compte(moi):
            assert db.campagne(camp)["faits"] == [cle]
        assert "commencé dans cette session" not in c.get("/reviser/seance").text


def test_fiche_du_programme_testee_point_par_point(demo):
    moi = demo["camille"]
    _, _, _, fiche = _tout(moi, "fiche")
    assert seance.commencer(moi)
    prog = [e for e in _etat(moi)["etapes"] if e["p"] == "programme"]
    assert len(prog) == 3 and all(e["g"] == "carte" for e in prog)


def test_deux_appuis_une_seule_session(demo):
    moi = demo["camille"]
    _tout(moi)
    with ThreadPoolExecutor(4) as fils:
        assert all(fils.map(lambda _: seance.commencer(moi), range(4)))
        s = _etat(moi)
        k = db.carte(s["etapes"][0]["id"])
        faits = list(fils.map(lambda _: seance.repondre(moi, s["id"], 0, note=4, noter_carte=lambda *a: None), range(6)))
    assert k and faits.count(True) == 1 and len(_etat(moi)["faits"]) == 1


def test_ce_qui_disparait_pendant_la_session_est_saute(demo):
    moi = demo["camille"]
    cartes, quiz, camp, sup = _tout(moi)
    seance.commencer(moi)
    with db.connect() as c:
        c.execute("DELETE FROM cartes WHERE id = %s", (cartes[0],))
        c.execute("UPDATE cartes SET echeance = now() + interval '3 days' WHERE id = %s", (cartes[1],))   # revue ailleurs
        c.execute("UPDATE revisions SET archive_le = now() WHERE id = %s", (quiz,))
    s = seance.en_cours(moi, frais=True)
    e = seance.etape(moi, s)
    assert e["n"] == 3 and e["reste"] == 5
    with db.connect() as c:
        c.execute("DELETE FROM revisions WHERE id = %s", (sup,))
    assert seance.etape(moi, s) is None
    with parcours.client("camille") as c:   # plus rien : ni erreur, ni boucle
        assert "Aucune réponse" in c.get("/reviser/seance").text
        r = c.post("/reviser/seance", headers=H)
        assert "Rien à réviser" in c.get(r.headers["location"]).text


def test_quiz_refait_ses_anciennes_erreurs_sont_oubliees(demo):
    moi = demo["camille"]
    _, quiz, _, _ = _tout(moi)
    with db.pour_compte(moi):
        assert [q["question"] for q in db.questions_ratees(moi)] == [3]
        db.maj_revision(quiz, "pret", contenu=json.dumps(QUIZ[:2]))
        assert db.questions_ratees(moi) == []


def test_limite_de_nouvelles_cartes_et_session_perimee(demo, monkeypatch):
    moi = demo["camille"]
    _vider(moi)
    _paquet(moi, 30)
    from claunote import profil
    profil.enregistrer(moi, {"nouvelles_jour": "10"})
    assert seance.commencer(moi) and len(_etat(moi)["etapes"]) == 10
    premiere = _etat(moi)["id"]
    s = _etat(moi)
    db.etat_ecrire(f"seance:{moi}", json.dumps({**s, "vu": (seance._maintenant() - dt.timedelta(hours=13)).isoformat()}))
    assert seance.en_cours(moi) is None
    seance.commencer(moi)
    assert _etat(moi)["id"] != premiere


def test_autre_compte_et_tout_voir(demo):
    """La session de l'un n'est jamais celle de l'autre, même pour l'admin en « Tout voir »."""
    camille, admin = demo["camille"], demo["admin"]
    cartes, _, camp, _ = _tout(camille)
    _vider(admin)
    seance.commencer(camille)
    s = _etat(camille)
    db.maj_compte(admin, tout_voir=True)
    with parcours.client("admin") as c:
        r = c.post("/reviser/seance", headers=H)
        assert r.headers["location"].endswith("rien=1")
        c.post("/reviser/seance/repondre", data={"seance": s["id"], "n": 0, "note": 4}, headers=H)
        assert c.post("/reviser/seance/tache", data={"campagne": camp, "cle": "2026-01-01:0"}, headers=H).status_code == 400
    assert _etat(camille) == s
    with db.connect() as c:
        assert not c.execute("SELECT 1 FROM revues_cartes WHERE carte_id = ANY(%s)", (cartes,)).fetchone()


def test_compte_neuf_et_invite_sans_rien(demo):
    from claunote import auth, comptes
    from tests.demo import graine
    neuf = db.creer_compte("neuf", auth.hacher(graine.MOT_DE_PASSE), "invite", ["bibliotheque", "deposer", "reviser", "claude_demande"], "Neuf")
    db.maj_compte(neuf, conditions_version=comptes.CONDITIONS_VERSION)
    _vider(demo["dominique"])
    with parcours.client("neuf") as c:
        assert "Commencer" in c.get("/reviser").text and "Commencer" in c.get("/reviser/seance").text
        page = c.get(c.post("/reviser/seance", headers=H).headers["location"]).text
        assert "Rien à réviser" in page and "Déposer un cours" in page
    with parcours.client("dominique") as c:   # ni dépôt, ni forfait Claude : seulement ce qu'il peut vraiment ouvrir
        page = c.get(c.post("/reviser/seance", headers=H).headers["location"]).text
        assert "Rien à réviser" in page and "Déposer un cours" not in page and "Créer des flashcards" not in page
        lien = re.search(r'<a class="carte" href="(/partages/revision/\d+)"', page).group(1)
        assert c.get(lien).status_code == 200
    assert db.etat_frais(f"seance:{neuf}") is None


def test_a_jour_dit_quand_la_prochaine_carte_revient(demo):
    moi = demo["camille"]
    _vider(moi)
    _, cartes = _paquet(moi, 1)
    with db.connect() as c:
        c.execute("UPDATE cartes SET vue_le = now(), echeance = now() + interval '3 days' WHERE id = %s", (cartes[0],))
    with parcours.client("camille") as c:
        assert "ta prochaine carte revient le" in c.get("/reviser/seance?rien=1").text


def test_sans_le_droit_ou_fonction_coupee(demo):
    from claunote import comptes, fonctions
    db.maj_compte(demo["dominique"], droits=["bibliotheque"])
    comptes.oublier()
    with parcours.client("dominique") as c:
        assert c.get("/reviser/seance").status_code == 403 and c.post("/reviser/seance", headers=H).status_code == 403
    fonctions.enregistrer([f for f in fonctions.FONCTIONS if f != "revisions"])
    try:
        with parcours.client("admin") as c:
            assert c.get("/reviser/seance").status_code == 404
    finally:
        fonctions.enregistrer(list(fonctions.FONCTIONS))


def test_effacee_avec_le_compte(demo):
    moi = demo["camille"]
    _tout(moi)
    seance.commencer(moi)
    db.supprimer_compte(moi)
    assert db.etat_frais(f"seance:{moi}") is None
