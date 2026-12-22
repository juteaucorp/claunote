"""Vie d'un support de révision sur une vraie base : refaire, annuler, modifier, relancer une campagne, noter une carte.

Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py). L'IA est toujours simulée.
"""
import datetime as dt
import io
import json
import re
import sqlite3
import zipfile

import pytest

from claunote import db, points_faibles, revision, worker
from claunote.agent import ErreurAgent
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}


@pytest.fixture
def cours(demo):  # noqa: F811
    """Trois cours de Réseaux de l'admin, et rien d'autre en file."""
    with db.connect() as c:
        c.execute("UPDATE revisions SET statut = 'pret' WHERE statut = 'en_attente'")
        c.execute("UPDATE campagnes SET statut = 'pret' WHERE statut = 'en_attente'")
        ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE compte_id = 1 ORDER BY id LIMIT 3").fetchall()]
        c.execute("UPDATE documents SET statut = 'classe', niveau = 'BTS2', matiere = 'Réseaux' WHERE id = ANY(%s)", (ids,))
    return ids


@pytest.fixture
def ia(monkeypatch):
    """Le worker sans IA ni kDrive : `ia(fonction)` remplace la rédaction."""
    monkeypatch.setattr(worker.coherence, "preparer", lambda rev: ("", [], False))
    monkeypatch.setattr(worker.coherence, "controler", lambda *a: None)
    monkeypatch.setattr(worker.autres_matieres, "chercher", lambda *a: [])
    monkeypatch.setattr(worker, "notes_de_revision", lambda *a: [])
    monkeypatch.setattr(worker, "copier_pdf", lambda *a: None)
    monkeypatch.setattr(worker, "attend_opus", lambda tache: False)
    monkeypatch.setattr(worker.notifications, "revision_prete", lambda rev: None)
    return lambda generer: monkeypatch.setattr(revision, "generer", generer)


def _echec(*a, **k):
    raise ErreurAgent("réponse illisible")


def _prete(genre, cours, contenu, **k):
    r = db.creer_revision(genre, "Suites", cours)
    db.maj_revision(r, "pret", contenu=contenu, reperes={f"D{i}": d for i, d in enumerate(cours, start=1)}, **k)
    return r


# --- Refaire --------------------------------------------------------------------

def test_refaire_rate_garde_la_version_d_avant(cours, ia):
    ia(_echec)
    r = _prete("fiche", cours, "# Ma fiche")
    with parcours.client("admin") as c:
        assert c.post(f"/revision/{r}/relancer", headers=H).status_code == 303
        worker.traiter_revision(None, db.revision(r))
        x = db.revision(r)
        assert (x["statut"], x["contenu"], x["erreur"]) == ("pret", "# Ma fiche", "réponse illisible")
        assert x["reperes"]["D1"] == cours[0]
        page = c.get(f"/revision/{r}").text
    assert "Ma fiche</h1>" in page and "réponse illisible" in page and "La version d'avant est gardée" in page
    neuve = db.creer_revision("fiche", "Neuve", cours)      # première création ratée : toujours en erreur
    worker.traiter_revision(None, db.revision(neuve))
    assert db.revision(neuve)["statut"] == "erreur"


def test_refaire_annule_garde_la_version_d_avant(cours, ia):
    """« Annuler » pendant que le worker rédige : l'ancienne fiche reste, le nouveau texte n'est pas écrit."""
    r = _prete("fiche", cours, "# Ma fiche")
    db.relancer_revision(r)
    with parcours.client("admin") as c:
        def generer(*a, **k):
            assert c.post(f"/revision/{r}/supprimer", headers=H).headers["location"] == f"/revision/{r}"
            return "# Nouvelle", {}, []
        ia(generer)
        worker.traiter_revision(None, db.revision(r))
    x = db.revision(r)
    assert (x["statut"], x["contenu"]) == ("pret", "# Ma fiche")


def test_refaire_refuse_par_l_admin_garde_la_version_d_avant(cours):
    r = _prete("fiche", cours, "# Ma fiche")
    db.relancer_revision(r)
    assert db.mettre_en_demande("revisions", r) and db.decider_demande("revision", r, False, "Refusé")
    x = db.revision(r)
    assert (x["statut"], x["contenu"], x["erreur"]) == ("pret", "# Ma fiche", "Refusé")


def test_refaire_annule_puis_rate_ne_touche_plus_a_rien(cours, ia):
    """Annulé pendant la rédaction, puis modification demandée : l'échec de la rédaction annulée ne l'efface pas."""
    r = _prete("fiche", cours, "# Ma fiche")
    with parcours.client("admin") as c:
        def generer(*a, **k):
            c.post(f"/revision/{r}/supprimer", data={"annuler": "1"}, headers=H)
            if modifier:
                c.post(f"/revision/{r}/modifier", data={"demande": "plus court"}, headers=H)
            raise ErreurAgent("raté")
        ia(generer)
        for modifier, attendu in ((False, ("pret", None, None)), (True, ("en_attente", "plus court", None))):
            db.relancer_revision(r)
            worker.traiter_revision(None, db.revision(r))
            x = db.revision(r)
            assert (x["statut"], x["retouche"], x["erreur"]) == attendu


def test_annuler_deux_fois_ne_supprime_pas_la_fiche(cours):
    """Page pas à jour (demande déjà annulée, ou nouvelle version tout juste arrivée) : « Annuler » ne supprime rien."""
    r = _prete("fiche", cours, "# Ma fiche")
    db.relancer_revision(r)
    with parcours.client("admin") as c:
        page = c.get(f"/revision/{r}").text
        assert re.search(rf'/revision/{r}/supprimer"[^>]*><input type="hidden" name="annuler" value="1">', page)
        for _ in range(2):
            assert c.post(f"/revision/{r}/supprimer", data={"annuler": "1"}, headers=H).headers["location"] == f"/revision/{r}"
        assert db.revision(r)["contenu"] == "# Ma fiche"
        assert c.post(f"/revision/{r}/supprimer", headers=H).headers["location"] == "/reviser"   # « Supprimer » du menu
    assert db.revision(r) is None


def test_refaire_rate_pas_de_coche_de_reussite(cours, ia):
    r = _prete("fiche", cours, "# Ma fiche")
    db.relancer_revision(r)
    assert db.generations(1, [f"r{r}"])["actives"] == [f"r{r}"]
    ia(_echec)
    worker.traiter_revision(None, db.revision(r))
    assert db.generations(1, [f"r{r}"])["finies"] == []
    db.relancer_revision(r)
    ia(lambda *a, **k: ("# V2", {}, []))
    worker.traiter_revision(None, db.revision(r))
    assert db.generations(1, [f"r{r}"])["finies"] == [f"r{r}"]


def _camille() -> int:
    with db.connect() as c:
        return c.execute("SELECT id FROM comptes WHERE identifiant = 'camille'").fetchone()["id"]


def test_refaire_compte_desactive_garde_la_version_d_avant(cours):
    camille = _camille()
    with db.pour_compte(camille):
        r, neuve = db.creer_revision("fiche", "S", []), db.creer_revision("fiche", "Neuve", [])
        db.maj_revision(r, "pret", contenu="# A")
        db.relancer_revision(r)
    db.maj_compte(camille, actif=False)
    db.arreter_travaux_comptes_inactifs()
    x = db.revision(r)
    assert (x["statut"], x["contenu"], x["erreur"]) == ("pret", "# A", db.COMPTE_INACTIF)
    assert db.revision(neuve)["statut"] == "erreur"


def test_support_de_campagne_relance_seul_arrive_chez_l_admin(cours, ia, monkeypatch):
    """Compte sans forfait : le programme reste prêt, le support relancé a sa propre demande. Avant, il attendait un
    accord qu'aucune page ne proposait."""
    camille, jour = _camille(), dt.date.today()
    monkeypatch.setattr(worker, "CLAUDE", worker.Garde("Claude"))
    monkeypatch.setattr(worker.comptes, "peut_demander_claude", lambda i: True)
    monkeypatch.setattr(worker.agent, "forfait_autorise", lambda: False)
    with db.pour_compte(camille):
        k = db.creer_campagne("Bac", "", jour, jour)
        r = db.creer_revision("fiche", "S", [], campagne_id=k)
    worker.revisions_en_attente(None)                        # une seule demande pour toute la campagne
    assert [(d["quoi"], d["id"]) for d in db.demandes_ia()] == [("campagne", k)] and db.nb_demandes_ia() == 1
    db.decider_demande("campagne", k, True)
    db.maj_campagne(k, "pret", {"jours": []})
    db.maj_revision(r, "erreur", erreur="x")
    db.relancer_campagne(k)
    worker.revisions_en_attente(None)
    assert [(d["quoi"], d["id"]) for d in db.demandes_ia()] == [("revision", r)] and db.nb_demandes_ia() == 1
    ia(lambda *a, **kw: ("# A", {}, []))
    assert db.decider_demande("revision", r, True)["id"] == r
    worker.revisions_en_attente(None)
    assert db.revision(r)["statut"] == "pret"
    # Campagne redemandée puis refusée pendant qu'un support est refait : sa version d'avant reste lisible
    db.maj_campagne(k, "erreur", erreur="x")
    db.relancer_campagne(k)
    db.relancer_revision(r)
    worker.revisions_en_attente(None)
    assert db.decider_demande("campagne", k, False, "non")["id"] == k
    x = db.revision(r)
    assert (x["statut"], x["contenu"], x["erreur"]) == ("pret", "# A", "non")


def test_quiz_refait_sans_l_ancien_score(cours):
    r = _prete("quiz", cours, "[]")
    db.marquer_fait(r, True, {"bonnes": 9, "total": 10})
    db.relancer_revision(r)
    db.maj_revision(r, "erreur", erreur="x")
    assert db.revision(r)["score"] == {"bonnes": 9, "total": 10}   # l'ancien quiz est gardé, son score aussi
    db.relancer_revision(r)
    db.maj_revision(r, "pret", contenu="[]")
    assert db.revision(r)["score"] is None and db.revision(r)["fait_le"] is None


def test_annuler_pendant_la_generation_n_arrete_pas_la_file(cours, ia):
    r, suivante = db.creer_revision("fiche", "A annuler", cours), db.creer_revision("fiche", "La suivante", cours)
    with parcours.client("admin") as c:
        def generer(genre, sujet, *a, **k):
            if sujet == "A annuler":
                assert c.post(f"/revision/{r}/supprimer", headers=H).status_code == 303
            return "# x", {}, []
        ia(generer)
        worker.revisions_en_attente(None)
    assert db.revision(r) is None and db.revision(suivante)["statut"] == "pret"
    assert db.compter_essai("revisions", r) == 0            # ligne disparue : pas de plantage


# --- Modifier ---------------------------------------------------------------------

def test_modification_annulee_pendant_la_redaction(cours, ia, monkeypatch):
    r = _prete("fiche", cours, "ORIGINAL")
    with parcours.client("admin") as c:
        def retoucher(*a, **k):
            assert c.post(f"/revision/{r}/annuler-modification", headers=H).status_code == 303
            return "MODIFIÉ", []
        monkeypatch.setattr(revision, "retoucher", retoucher)
        db.demander_retouche(r, "plus court")
        worker.traiter_revision(None, db.revision(r))
        x = db.revision(r)
        assert (x["contenu"], x["statut"], x["retouches"]) == ("ORIGINAL", "pret", [])
    monkeypatch.setattr(revision, "retoucher", lambda *a, **k: ("MODIFIÉ", []))
    db.demander_retouche(r, "plus court")
    worker.traiter_revision(None, db.revision(r))
    x = db.revision(r)
    assert x["contenu"] == "MODIFIÉ" and [m["demande"] for m in x["retouches"]] == ["plus court"]


def test_modifier_apres_un_cours_supprime_garde_les_numeros(cours, ia, monkeypatch):
    a, b, d = cours
    r = _prete("fiche", cours, "x [D3]")
    with db.connect() as c:
        c.execute("DELETE FROM documents WHERE id = %s", (b,))
    vu = {}
    monkeypatch.setattr(revision, "demander", lambda *a, **k: vu.update(entree=k["entree"]) or (("ok [D3]", []), None))
    db.demander_retouche(r, "ajoute")
    worker.traiter_revision(None, db.revision(r))
    entetes = dict(re.findall(r"^\[(D\d)\] (.+?) \(BTS2, Réseaux", vu["entree"], re.M))
    titre = {i: db.document(i)["titre"] or db.document(i)["nom"] for i in (a, d)}
    assert entetes == {"D1": titre[a], "D3": titre[d]}


# --- Campagne ---------------------------------------------------------------------

def _programme(jour, quoi):
    return {"jours": [{"date": str(jour), "titre": "", "taches": [{"matiere": "M", "quoi": quoi, "duree": 30, "support": ""}]}]}


def test_relancer_une_campagne_garde_le_programme_reussi(cours):
    jour = dt.date.today()
    k = db.creer_campagne("BTS", "", jour, jour)
    r = db.creer_revision("fiche", "S", cours, campagne_id=k)
    db.maj_campagne(k, "pret", _programme(jour, "Relire A"))
    db.basculer_tache(k, f"{jour}:0")
    for _ in range(3):
        db.compter_essai("revisions", r)
    db.maj_revision(r, "erreur", erreur="x")
    db.relancer_campagne(k)
    x = db.campagne(k)
    assert (x["statut"], x["programme"], x["faits"]) == ("pret", _programme(jour, "Relire A"), [f"{jour}:0"])
    assert db.revision(r)["statut"] == "en_attente" and db.revision(r)["essais"] == 0
    # Programme en erreur : lui aussi est relancé, et le nouveau part sans coche
    db.maj_campagne(k, "erreur", erreur="x")
    db.relancer_campagne(k)
    assert db.campagne(k)["statut"] == "en_attente"
    db.maj_campagne(k, "pret", _programme(jour, "Faire B"))
    assert db.campagne(k)["faits"] == []


def test_cocher_deux_fois_la_meme_tache_la_laisse_cochee(cours):
    jour = dt.date.today()
    k = db.creer_campagne("BTS", "", jour, jour)
    db.maj_campagne(k, "pret", _programme(jour, "Relire A"))
    cle, adresse = f"{jour}:0", f"/campagne/{k}/tache"
    with parcours.client("admin") as c:
        for _ in range(2):   # ordinateur, puis téléphone resté sur l'ancienne page
            assert c.post(adresse, data={"cle": cle, "etat": "1", "fait": "1"}, headers=H).status_code == 303
            assert db.campagne(k)["faits"] == [cle]
        for _ in range(2):
            c.post(adresse, data={"cle": cle, "etat": "1"}, headers=H)
            assert db.campagne(k)["faits"] == []
        c.post(adresse, data={"cle": cle}, headers=H)       # page d'avant : inverse, comme avant
        assert db.campagne(k)["faits"] == [cle]


def test_campagne_ne_propose_que_ce_qu_elle_sait_faire(cours):
    with parcours.client("admin") as c:
        proposes = re.findall(r'name="genres" value="(\w+)"', c.get("/campagne/nouvelle").text)
    assert set(proposes) == set(revision.GENRES_CAMPAGNE)


# --- Demande en une phrase, formulaire ----------------------------------------------

def test_demande_impossible_refusee_avec_une_raison(cours):
    with db.connect() as c:
        c.execute("UPDATE documents SET matiere = 'Mathématiques' WHERE id = %s", (cours[0],))
        avant = c.execute("SELECT count(*) AS n FROM revisions").fetchone()["n"]
    deux = ["BTS2|Réseaux", "BTS2|Mathématiques"]
    with parcours.client("admin") as c:
        def lancer(genres, matieres):
            return c.post("/reviser/lancer", data={"texte": "x", "genres": genres, "matieres": matieres}, headers=H)
        r = lancer(["oral"], deux)
        assert r.status_code == 400 and "une seule matière" in r.text
        r = lancer(["copie"], deux[:1])                      # il manque la photo : le formulaire, déjà rempli
        assert r.status_code == 303 and r.headers["location"].startswith("/reviser/nouvelle?genre=copie&niveau=BTS2&matiere=")
        assert re.search(r'value="copie" checked', c.get(r.headers["location"]).text)
        r = lancer(["fiche", "copie"], deux[:1])
        assert r.status_code == 400 and "photo" in r.text
        with db.connect() as cx:
            assert cx.execute("SELECT count(*) AS n FROM revisions").fetchone()["n"] == avant
        assert lancer(["oral"], deux[:1]).status_code == 303


def test_formulaire_choisit_l_annee_la_plus_recente(cours):
    with db.connect() as c:
        c.execute("UPDATE documents SET matiere = 'Testmat' WHERE id = ANY(%s)", (cours[:2],))
        c.execute("UPDATE documents SET niveau = 'Terminale' WHERE id = %s", (cours[0],))
    with parcours.client("admin") as c:
        def choisies(suite=""):
            return re.findall(r'<option value="([^"]*)" selected', c.get("/reviser/nouvelle?matiere=Testmat" + suite).text)
        assert choisies() == ["BTS2|Testmat"]
        assert choisies("&niveau=Terminale") == ["Terminale|Testmat"]


# --- Cartes, oral, points faibles ------------------------------------------------------

def test_carte_notee_deux_fois_compte_une_fois(cours):
    r = _prete("cartes", cours, "[]")
    db.creer_cartes(r, [{"recto": "a", "verso": "b"}])
    k = db.cartes(r)[0]["id"]

    def revues():
        with db.connect() as c:
            return c.execute("SELECT count(*) AS n FROM revues_cartes WHERE carte_id = %s", (k,)).fetchone()["n"]
    with parcours.client("admin") as c:
        def vue():
            return "".join(re.findall(r'name="vue" value="([^"]+)"', c.get(f"/cartes/session?paquet={r}").text)[:1])
        affichee = vue()
        for _ in range(2):   # double toucher
            assert c.post(f"/cartes/{k}/noter", data={"note": 4, "vue": affichee}, headers=H).status_code == 303
        assert revues() == 1 and db.carte(k)["echeance"] - dt.datetime.now(dt.timezone.utc) < dt.timedelta(minutes=11)
        c.post(f"/cartes/{k}/noter", data={"note": 4, "vue": vue()}, headers=H)   # vraie deuxième réponse
        assert revues() == 2
    # Deux envois au même instant : tous deux calculés sur la même carte, un seul est enregistré
    lue = db.carte(k)
    assert db.maj_carte(k, 4, revision.repetition(lue, 4), lue=lue)
    assert not db.maj_carte(k, 4, revision.repetition(lue, 4), lue=lue) and revues() == 3


def test_tout_voir_ne_repond_pas_a_la_place_d_un_autre(cours):
    """L'admin en « Tout voir » ouvre le quiz ou les cartes d'un élève : ni son score, ni son calendrier, ni la mémoire
    de l'admin ne changent."""
    camille = _camille()
    quiz = [{"question": "Port de SSH ?", "choix": ["22", "23"], "reponse": 0}]
    with db.pour_compte(camille):
        r, p = db.creer_revision("quiz", "S", []), db.creer_revision("cartes", "S", [])
        db.maj_revision(r, "pret", contenu=json.dumps(quiz))
        db.maj_revision(p, "pret", contenu="[]")
        db.creer_cartes(p, [{"recto": "RECTO-CAMILLE", "verso": "b"}])
        carte = db.cartes(p)[0]["id"]
    with db.connect() as c:
        c.execute("UPDATE comptes SET tout_voir = true WHERE id = 1")
    faux = {"bonnes": 0, "total": 1, "ratees": "0"}

    def souvenirs(compte):
        with db.pour_compte(compte):
            return [s for s in db.souvenirs(compte) if "Port de SSH" in s["texte"]]
    with parcours.client("admin") as c:
        assert c.post(f"/revision/{r}/fait", data=faux, headers=H).status_code == 303
        assert "RECTO-CAMILLE" not in c.get(f"/cartes/session?paquet={p}").text
        assert c.post(f"/cartes/{carte}/noter", data={"note": 0}, headers=H).status_code == 403
    assert db.revision(r)["score"] is None and db.revision(r)["fait_le"] is None and db.carte(carte)["vue_le"] is None
    assert souvenirs(1) == []
    with parcours.client("camille") as c:
        c.post(f"/revision/{r}/fait", data=faux, headers=H)
        assert "RECTO-CAMILLE" in c.get(f"/cartes/session?paquet={p}").text
        assert c.post(f"/cartes/{carte}/noter", data={"note": 0}, headers=H).status_code == 303
    assert db.revision(r)["score"] == {"bonnes": 0, "total": 1} and len(souvenirs(camille)) == 1


def test_export_anki_avec_le_titre_des_notes(cours, tmp_path):
    with db.pour_compte(1):
        note = db.creer_note(titre="Ma note VLAN", contenu="x")
        note = note["id"] if isinstance(note, dict) else note
    r = db.creer_revision("cartes", "S", cours)
    db.maj_revision(r, "pret", contenu="[]", reperes={"D1": cours[0], "D2": -note})
    db.creer_cartes(r, [{"recto": "a", "verso": "b", "source": "D1"}, {"recto": "c", "verso": "d", "source": "D2"}])
    with parcours.client("admin") as c:
        archive = zipfile.ZipFile(io.BytesIO(c.get(f"/cartes/anki?paquet={r}").content))
    archive.extract("collection.anki2", tmp_path)
    champs = [f for (f,) in sqlite3.connect(tmp_path / "collection.anki2").execute("SELECT flds FROM notes")]
    assert any("Ma note VLAN" in f for f in champs)


def test_duree_d_oral_infinie(cours):
    r = _prete("oral", cours, json.dumps({"questions": [{"question": "q"}]}))
    with parcours.client("admin") as c:
        assert c.post(f"/revision/{r}/oral/reponse", data={"i": 0, "texte": "a", "duree": "inf"}, headers=H).status_code == 204


def test_quiz_points_faibles_sans_cours_cite(cours, monkeypatch):
    faible = {"notion": "Notion jamais écrite", "doc_ids": [], "matiere": "Réseaux", "ratees": 3, "reponses": 4}
    monkeypatch.setattr(points_faibles, "liste", lambda *a: [faible])
    with db.pour_compte(1):
        quiz = db.revision(points_faibles.creer_quiz(1))
        assert set(cours) & set(quiz["doc_ids"]) and quiz["matiere"] == "Réseaux"
        monkeypatch.setattr(points_faibles, "liste", lambda *a: [{**faible, "matiere": "Matière sans cours"}])
        assert points_faibles.creer_quiz(1) is None          # pas de quiz voué à l'erreur
