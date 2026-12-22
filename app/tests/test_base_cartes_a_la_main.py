"""Flashcards à la main sur une vraie base : créer en série, corriger, supprimer, et leur place partout où sont les autres.

Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py). L'IA est toujours simulée.
"""
import io
import json
import threading
import zipfile

import pytest

from claunote import db, export, fonctions, hors_ligne, memoire, recherche, supprimes, worker
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_revisions import cours, ia  # noqa: F401  (fixtures)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}
J = {**H, "accept": "application/json"}


@pytest.fixture(autouse=True)
def _fonctions_relues():
    """Une fonction coupée par un test reste 10 s en mémoire : pas pour le suivant."""
    fonctions.oublier()
    yield
    fonctions.oublier()


def _ajouter(c, recto="Port de SSH ?", verso="22", **champs):
    r = c.post("/cartes/nouvelle", data={"recto": recto, "verso": verso, **champs}, headers=J)
    assert r.status_code == 200, r.text
    return r.json()


def _ia(genre="cartes", compte=1, cours=()):
    """Un paquet fait par l'IA, déjà prêt."""
    with db.pour_compte(compte):
        r = db.creer_revision(genre, "Ports", list(cours))
        contenu = [{"recto": "HTTP ?", "verso": "80", "source": "D1"}, {"recto": "DNS ?", "verso": "35", "source": "D2"}]
        reperes = db.creer_cartes(r, contenu, {f"D{i}": d for i, d in enumerate(cours, start=1)})
        db.maj_revision(r, "pret", contenu=json.dumps(contenu) if genre == "cartes" else "# Copie", reperes=reperes)
        return r, {k["recto"]: k["id"] for k in db.cartes(r)}


# --- Créer ------------------------------------------------------------------------

def test_en_serie_un_seul_paquet_par_matiere(demo):  # noqa: F811
    with parcours.client("camille") as c:
        a = _ajouter(c, matiere="BTS2|Réseaux")
        b = _ajouter(c, "Port de Telnet ?", "23", matiere="BTS2|Réseaux")
        libre = _ajouter(c, "Mot ?", "sens")
        neuve = _ajouter(c, "Accord de la ?", "la do mi", matiere="__autre__", matiere_autre="Guitare")
        assert a["paquet"] == b["paquet"] and len({a["paquet"], libre["paquet"], neuve["paquet"]}) == 3
        assert (a["sujet"], libre["sujet"], neuve["sujet"]) == ("Mes cartes · Réseaux", "Mes cartes", "Mes cartes · Guitare")
        page = c.get(f"/revision/{a['paquet']}").text
        assert "Port de Telnet ?" in page and "relancer" not in page and "Ajouter une carte" in page
        assert c.post(f"/revision/{a['paquet']}/relancer", headers=H).status_code == 400
        assert "Mes cartes · Réseaux" in c.get("/cartes").text


def test_sans_javascript_revient_au_formulaire(demo):  # noqa: F811
    with parcours.client("camille") as c:
        r = c.post("/cartes/nouvelle", data={"recto": "a", "verso": "b", "matiere": "BTS2|Réseaux"}, headers=H)
        assert r.status_code == 303 and r.headers["location"].startswith("/cartes/nouvelle?matiere=")
        assert "Carte%20ajout%C3%A9e" in r.headers["set-cookie"]
        assert 'value="BTS2|Réseaux" selected' in c.get(r.headers["location"]).text


def test_saisies_refusees(demo):  # noqa: F811
    with parcours.client("camille") as c:
        for champs in ({"recto": "  ", "verso": "x"}, {"recto": "x", "verso": ""}, {"recto": "x" * 4001, "verso": "y"},
                       {"recto": "x", "verso": "y", "doc": "abc"}, {"recto": "x", "verso": "y", "paquet": "-1"}):
            assert c.post("/cartes/nouvelle", data=champs, headers=J).status_code == 400, champs
        k = _ajouter(c, "a\x00b\r\n<script>alert(1)</script>", "$x^2$")
        assert db.carte(k["id"])["recto"] == "ab\n<script>alert(1)</script>"
        page = c.get(f"/revision/{k['paquet']}").text
        assert "<script>alert(1)" not in page and 'class="math' in page


def test_double_clic_et_envois_simultanes_sans_doublon(demo):  # noqa: F811
    with parcours.client("camille") as c:
        premier, second = _ajouter(c), _ajouter(c)
        assert second["deja"] and second["id"] == premier["id"] and "déjà" in second["texte"]
    resultats, qui = [], demo["alix"]

    def envoyer():
        with db.pour_compte(qui):
            resultats.append(db.ajouter_carte("même", "carte", "BTS2", "Réseaux"))
    fils = [threading.Thread(target=envoyer) for _ in range(6)]
    [f.start() for f in fils]
    [f.join() for f in fils]
    assert len({k["id"] for k in resultats}) == 1 and len({k["revision_id"] for k in resultats}) == 1


def test_carte_liee_a_un_cours(demo, cours):  # noqa: F811
    with parcours.client("admin") as c:
        k = _ajouter(c, doc=str(cours[0]))
        rev = db.revision(k["paquet"])
        assert (rev["matiere"], rev["reperes"], rev["doc_ids"]) == ("Réseaux", {"D1": cours[0]}, [cours[0]])
        assert _ajouter(c, "autre", "x", doc=str(cours[1]))["paquet"] == k["paquet"]
        assert db.revision(k["paquet"])["reperes"] == {"D1": cours[0], "D2": cours[1]}
        assert f'href="/doc/{cours[0]}">[D1]' in c.get(f"/revision/{k['paquet']}").text
        assert f'name="doc" value="{cours[0]}"' in c.get(f"/cartes/nouvelle?doc={cours[0]}").text


def test_cours_public_oui_cours_prive_d_un_autre_non(demo, cours):  # noqa: F811
    with db.connect() as c:
        c.execute("UPDATE documents SET public = true WHERE id = %s", (cours[0],))
        c.execute("UPDATE documents SET public = false WHERE id = %s", (cours[1],))
    with parcours.client("camille") as c:
        assert db.revision(_ajouter(c, doc=str(cours[0]))["paquet"])["reperes"] == {"D1": cours[0]}
        r = c.post("/cartes/nouvelle", data={"recto": "a", "verso": "b", "doc": str(cours[1])}, headers=J)
        assert r.status_code == 404
        assert c.get(f"/cartes/nouvelle?doc={cours[1]}").status_code == 404


def test_choix_du_cours_selon_la_matiere(demo, cours):  # noqa: F811
    with parcours.client("admin") as c:
        assert f'value="{cours[0]}"' in c.get("/cartes/cours", params={"matiere": "BTS2|Réseaux"}).text
        assert "<select" not in c.get("/cartes/cours", params={"matiere": "__autre__"}).text


# --- Corriger, supprimer ------------------------------------------------------------

def test_corriger_une_carte_de_l_ia_garde_la_progression(demo, cours):  # noqa: F811
    r, ids = _ia(cours=cours[:2])
    with parcours.client("admin") as c:
        c.post(f"/cartes/{ids['DNS ?']}/noter", data={"note": "4"}, headers=H)
        avant = db.carte(ids["DNS ?"])
        page = c.get(f"/cartes/session?paquet={r}").text
        assert f"/cartes/{ids['HTTP ?']}/modifier?retour=%2Fcartes%2Fsession%3Fpaquet%3D{r}" in page
        assert ">\n35</textarea>" in c.get(f"/cartes/{ids['DNS ?']}/modifier").text
        x = c.post(f"/cartes/{ids['DNS ?']}/modifier", headers=H,
                   data={"recto": "DNS ?", "verso": "53", "retour": f"/cartes/session?paquet={r}"})
        assert x.headers["location"] == f"/cartes/session?paquet={r}"
        apres = db.carte(ids["DNS ?"])
        assert apres["verso"] == "53" and all(apres[k] == avant[k] for k in ("fsrs", "echeance", "vue_le", "repetitions", "source"))
        assert '"53"' in db.revision(r)["contenu"]
        ailleurs = c.post(f"/cartes/{ids['DNS ?']}/modifier", data={"recto": "a", "verso": "b", "retour": "//pirate.fr"}, headers=H)
        assert ailleurs.headers["location"] == "/"


def test_supprimer_puis_annuler(demo, cours):  # noqa: F811
    r, ids = _ia(cours=cours[:2])
    k = ids["DNS ?"]
    with parcours.client("admin") as c:
        c.post(f"/cartes/{k}/noter", data={"note": "0"}, headers=H)
        x = c.post(f"/cartes/{k}/supprimer", data={"retour": f"/cartes/session?paquet={r}"}, headers=H)
        assert x.status_code == 303 and x.headers["location"].startswith("/cartes/session")
        assert db.carte(k) is None and "DNS" not in db.revision(r)["contenu"]
        assert c.post(f"/cartes/{k}/supprimer", headers=H).status_code == 404   # double toucher
        with db.pour_compte(1):
            e = supprimes.liste()[0]
        assert (e["genre_affiche"], e["titre"]) == ("Flashcard", "DNS ?") and "DNS ?" in c.get("/supprimes").text
        suite = c.post(f"/supprimes/{e['id']}/restaurer", headers=H).headers["location"]
        assert c.get(suite).headers["location"] == f"/revision/{r}#carte-{k}"
    assert "DNS" in db.revision(r)["contenu"] and db.carte(k)["vue_le"]
    with db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM revues_cartes WHERE carte_id = %s", (k,)).fetchone()["n"] == 1


def test_carte_dont_le_paquet_a_disparu(demo):  # noqa: F811
    with parcours.client("camille") as c:
        k = _ajouter(c)
        annuler = c.post(f"/cartes/{k['id']}/supprimer", headers=J).json()["annuler"]
        c.post(f"/revision/{k['paquet']}/supprimer", headers=H)
        assert c.post(annuler, headers=H).headers["location"].startswith("/supprimes?erreur=Impossible")


def test_regenerer_garde_les_cartes_a_la_main(demo, cours, ia):  # noqa: F811
    r, ids = _ia(cours=cours[:2])
    with parcours.client("admin") as c:
        c.post(f"/cartes/{ids['DNS ?']}/modifier", data={"recto": "DNS ?", "verso": "53"}, headers=H)   # vient de D2 = cours[1]
        ajoutee = _ajouter(c, paquet=str(r))
        assert ajoutee["paquet"] == r
        ia(lambda *a, **k: (json.dumps([{"recto": "NTP ?", "verso": "123", "source": "D1"},
                                        {"recto": "DNS ?", "verso": "35", "source": "D1"}]), {"D1": cours[2]}, []))
        assert c.post(f"/revision/{r}/relancer", headers=H).status_code == 303
        worker.traiter_revision(None, db.revision(r))
    rev, cartes = db.revision(r), {k["recto"]: k for k in db.cartes(r)}
    assert set(cartes) == {"DNS ?", "Port de SSH ?", "NTP ?"} and cartes["DNS ?"]["verso"] == "53"
    assert rev["reperes"][cartes["DNS ?"]["source"]] == cours[1] and rev["reperes"]["D1"] == cours[2]
    assert {k["recto"] for k in json.loads(rev["contenu"])} == set(cartes)


def test_points_de_fiche_corriges_ou_retires(demo):  # noqa: F811
    points = [{"recto": f"P{i}", "verso": str(i)} for i in range(3)]
    with parcours.client("admin") as c:
        with db.pour_compte(1):
            r = db.creer_revision("fiche", "Fiche", [])
            db.maj_revision(r, "pret", contenu="# F")
            db.synchroniser_points(r, points)
            ids = {k["recto"]: k["id"] for k in db.cartes(r)}
        c.post(f"/cartes/{ids['P0']}/modifier", data={"recto": "Zéro ?", "verso": "rien"}, headers=H)
        annuler = c.post(f"/cartes/{ids['P1']}/supprimer", headers=J).json()["annuler"]
        with db.pour_compte(1):
            assert db.synchroniser_points(r, points) == 2
            assert {k["recto"]: k["verso"] for k in db.cartes(r)} == {"Zéro ?": "rien", "P2": "2"}
            assert db.revision(r)["contenu"] == "# F"
        c.post(annuler, headers=H)
        with db.pour_compte(1):
            assert db.synchroniser_points(r, points) == 3
            assert {k["id"] for k in db.cartes(r)} == set(ids.values())


# --- Droits -------------------------------------------------------------------------

def test_jamais_les_cartes_d_un_autre(demo):  # noqa: F811
    r, ids = _ia(compte=demo["camille"])
    k = ids["DNS ?"]
    with parcours.client("dominique") as c:
        assert c.get(f"/cartes/{k}/modifier").status_code == 404
        assert c.post(f"/cartes/{k}/modifier", data={"recto": "x", "verso": "y"}, headers=H).status_code == 404
        assert c.post(f"/cartes/{k}/supprimer", headers=H).status_code == 404
        assert c.post("/cartes/nouvelle", data={"recto": "x", "verso": "y", "paquet": r}, headers=J).status_code == 409
        assert c.get(f"/cartes/nouvelle?paquet={r}").status_code == 404
    with db.connect() as c:
        c.execute("UPDATE comptes SET tout_voir = true WHERE id = 1")
    with parcours.client("admin") as c:   # « Tout voir » : il lit, il ne change rien
        page = c.get(f"/revision/{r}")
        assert page.status_code == 200 and f"/cartes/{k}/modifier" not in page.text and "Ajouter une carte" not in page.text
        assert c.post(f"/cartes/{k}/modifier", data={"recto": "x", "verso": "y"}, headers=H).status_code == 403
        assert c.post(f"/cartes/{k}/supprimer", headers=H).status_code == 403
        assert c.post("/cartes/nouvelle", data={"recto": "x", "verso": "y", "paquet": r}, headers=J).status_code == 409
    assert db.carte(k)["verso"] == "35"


def test_sans_le_droit_ou_revisions_coupees(demo):  # noqa: F811
    with db.connect() as c:
        c.execute("UPDATE comptes SET droits = array_remove(droits, 'reviser') WHERE id = %s", (demo["dominique"],))
    with parcours.client("dominique") as c:
        assert c.get("/cartes/nouvelle").status_code == 403
        assert c.post("/cartes/nouvelle", data={"recto": "x", "verso": "y"}, headers=J).status_code == 403
    with parcours.client("camille") as c:
        k = _ajouter(c)
        fonctions.enregistrer({"actualites", "scolarite", "cours", "notes"})
        assert c.get("/cartes/nouvelle").status_code == 404 and c.get(f"/cartes/{k['id']}/modifier").status_code == 404
        assert c.post("/cartes/nouvelle", data={"recto": "x", "verso": "z"}, headers=J).status_code == 404


def test_paquet_archive_ou_en_preparation(demo):  # noqa: F811
    with parcours.client("camille") as c:
        k = _ajouter(c, matiere="BTS2|Réseaux")
        c.post(f"/revision/{k['paquet']}/archiver", headers=H)
        assert c.post("/cartes/nouvelle", data={"recto": "x", "verso": "y", "paquet": k["paquet"]}, headers=J).status_code == 409
        assert "Ajouter une carte" not in c.get(f"/revision/{k['paquet']}").text
        assert _ajouter(c, "neuve", "x", matiere="BTS2|Réseaux")["paquet"] != k["paquet"]   # un nouveau paquet, qui revient


# --- Partout où sont les autres cartes ------------------------------------------------

def test_fsrs_anki_hors_ligne_recherche_export(demo):  # noqa: F811
    moi = demo["camille"]
    with parcours.client("camille") as c:
        with db.pour_compte(moi):
            avant = db.nb_cartes_a_revoir()
        k = _ajouter(c, "Zygomatique ?", "muscle du rire", matiere="BTS2|Réseaux")
        with db.pour_compte(moi):
            assert db.nb_cartes_a_revoir() == avant + 1
            assert k["id"] in [x["id"] for x in db.cartes_hors_ligne()]
            v1 = {x["id"]: x["v"] for x in db.revisions_hors_ligne()}[k["paquet"]]
            assert recherche.chercher("revisions", "zygomatique", None, 5)[0][0]["id"] == k["paquet"]
        assert "Zygomatique" in c.get(f"/cartes/session?paquet={k['paquet']}").text
        assert "Zygomatique" in json.dumps(c.get("/cartes/hors-ligne.json").json())
        assert c.post(f"/cartes/{k['id']}/noter", data={"note": "4"}, headers=H).status_code == 303
        assert db.carte(k["id"])["fsrs"]
        anki = zipfile.ZipFile(io.BytesIO(c.get(f"/cartes/anki?paquet={k['paquet']}").content))
        assert any(b"Zygomatique" in anki.read(n) for n in anki.namelist())
        assert c.get(f"/revision/{k['paquet']}/pdf").content[:4] == b"%PDF"
        c.post(f"/cartes/{k['id']}/modifier", data={"recto": "Risorius ?", "verso": "autre muscle"}, headers=H)
        with db.pour_compte(moi):
            assert {x["id"]: x["v"] for x in db.revisions_hors_ligne()}[k["paquet"]] != v1
            assert not recherche.chercher("revisions", "zygomatique", None, 5)[0]
    assert k["paquet"] not in [r["id"] for r in db.revisions_sans_pdf(1000)]   # pas de copie kDrive à chaque carte
    assert {"a_la_main", "point"} <= set(db.carte(k["id"])) and "cartes" in export.TABLES
    assert hors_ligne.gardable("/cartes") and not hors_ligne.gardable("/cartes/nouvelle")


def test_corriger_efface_le_souvenir_de_l_ancien_texte(demo):  # noqa: F811
    _, ids = _ia(compte=demo["camille"])
    k = ids["DNS ?"]
    with db.pour_compte(demo["camille"]):
        memoire.retenir(demo["camille"], f"carte:{k}", "erreur", "oublie souvent « DNS » (réponse : 35)", "cartes", None)
    with parcours.client("camille") as c:
        c.post(f"/cartes/{k}/modifier", data={"recto": "DNS ?", "verso": "53"}, headers=H)
    with db.pour_compte(demo["camille"]):
        assert not [s for s in memoire.liste(demo["camille"]) if "réponse : 35" in s["texte"]]
