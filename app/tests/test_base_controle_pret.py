"""Contrôle qui approche (controle_pret.py), onglets de Scolarité et Réglages par droit, sur une vraie base jetable.

Sauté sans CLAUNOTE_TEST_DB (voir test_base_comptes.py).
"""
import datetime as dt
import re

import pytest

from claunote import controle_pret, db, hors_ligne, pronote
from claunote.pages import agenda
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)
from tests.test_base_saisie import ORIGINE, ajouter, dans

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def support(genre, sujet, matiere="Réseaux", niveau="BTS2", statut="pret", archive=False):
    """Une révision sur un cours à soi, rangé dans cette matière."""
    with db.connect() as c:
        doc = c.execute("SELECT id FROM documents WHERE compte_id = claunote_compte() AND matiere = %s AND niveau = %s "
                        "AND statut = 'classe' LIMIT 1", (matiere, niveau)).fetchone()
        if doc is None:
            doc = c.execute("SELECT id FROM documents WHERE compte_id = claunote_compte() ORDER BY id LIMIT 1").fetchone()
            c.execute("UPDATE documents SET statut = 'classe', niveau = %s, matiere = %s WHERE id = %s", (niveau, matiere, doc["id"]))
        return c.execute("INSERT INTO revisions (genre, sujet, doc_ids, niveau, matiere, statut, contenu, archive_le) "
                         "VALUES (%s, %s, %s, %s, %s, %s, '{}', %s) RETURNING id",
                         (genre, sujet, [doc["id"]], niveau, matiere, statut, dt.datetime.now(dt.timezone.utc) if archive else None)).fetchone()["id"]


def nb_revisions():
    with db.connect() as c:
        return c.execute("SELECT count(*) AS n FROM revisions WHERE compte_id = claunote_compte()").fetchone()["n"]


def test_celui_du_sujet_puis_le_plus_recent(demo):  # noqa: F811
    with db.pour_compte(demo["camille"]):
        vlan = support("fiche", "VLAN et trunk")
        support("fiche", "Tout autre chose")                 # plus récente, mais pas le sujet du contrôle
        support("fiche", "VLAN archivée", archive=True)
        support("quiz", "VLAN en cours", statut="en_attente")
        ev = db.evenement(ajouter(titre="VLAN"))
        pret = controle_pret.rassembler(ev)
        assert pret["matiere"] == "Réseaux" and pret["nb_cours"] >= 1 and pret["fiche"]["id"] == vlan
        assert pret["quiz"] is None or pret["quiz"]["sujet"] != "VLAN en cours"
        # La fiche préparée pour ce contrôle passe devant, même si son titre ne dit rien du sujet
        liee = support("fiche", "Chapitre 7")
        db.lier_revision(ev["id"], liee)
        assert controle_pret.rassembler(db.evenement(ev["id"]))["fiche"]["id"] == liee


def test_ouvrir_ne_cree_rien_et_double_envoi_une_seule_fiche(demo, monkeypatch):  # noqa: F811
    k = demo["camille"]
    with db.pour_compte(k):
        support("fiche", "VLAN")
        i = ajouter(titre="VLAN <b>x</b>")
        avant = nb_revisions()
    with parcours.client("camille") as c:
        assert f'href="/reviser/controle/{i}"' in c.get("/agenda").text
        page = c.get(f"/reviser/controle/{i}")
        assert page.status_code == 200 and "Prêt maintenant" in page.text and "Nouvelle fiche" in page.text and "<b>x</b>" not in page.text
        with db.pour_compte(k):
            assert nb_revisions() == avant
        envoi = {"ev_id": i, "avant": ""}
        liens = {c.post("/agenda/preparer", data=envoi, headers=ORIGINE).headers["location"] for _ in range(2)}
        with db.pour_compte(k):
            assert nb_revisions() == avant + 1 and len(liens) == 1
            liee = db.evenement(i)["revision_id"]
        page = c.get(f"/reviser/controle/{i}").text
        assert "En préparation" in page and "Nouvelle fiche" not in page and f"/revision/{liee}" in page
        with db.pour_compte(k), db.connect() as cx:
            cx.execute("UPDATE revisions SET statut = 'erreur' WHERE id = %s", (liee,))
        page = c.get(f"/reviser/controle/{i}").text
        assert "La préparation a échoué" in page and f'name="avant" value="{liee}"' in page
        # On en veut une autre : une seule de plus, même envoyée deux fois
        for _ in range(2):
            c.post("/agenda/preparer", data={"ev_id": i, "avant": str(liee)}, headers=ORIGINE)
        with db.pour_compte(k):
            assert nb_revisions() == avant + 2


def test_matiere_sans_cours(demo):  # noqa: F811
    with db.pour_compte(demo["camille"]):
        i = ajouter(matiere="Astronomie", titre="Les planètes")
    with parcours.client("camille") as c:
        page = c.get(f"/reviser/controle/{i}").text
        assert "Aucun cours classé ni support" in page and "Tu choisiras les cours à la page suivante" in page
        assert c.post("/agenda/preparer", data={"ev_id": i, "avant": ""}, headers=ORIGINE).headers["location"].startswith("/reviser/nouvelle?")


def test_controle_droits(demo):  # noqa: F811
    from claunote import fonctions
    with db.pour_compte(demo["admin"]):
        i = ajouter(titre="Secret admin")
        devoir = ajouter("devoir", "Anglais", "Lettre")
    with db.pour_compte(demo["dominique"]):
        sien = ajouter(titre="Le sien")
    with parcours.client("admin") as c:
        assert c.get(f"/reviser/controle/{i}").status_code == 200
        assert c.get(f"/reviser/controle/{devoir}").status_code == 404 and c.get("/reviser/controle/rien").status_code == 404
    with parcours.client("camille") as c:
        r = c.get(f"/reviser/controle/{i}")
        assert r.status_code == 404 and "Secret admin" not in r.text
    with parcours.client("dominique") as c:      # « Réviser » sans « Scolarité »
        r = c.get(f"/reviser/controle/{sien}")
        assert r.status_code == 403 and "Le sien" not in r.text and "Le sien" not in c.get("/reviser").text
    fonctions.enregistrer(set(fonctions.FONCTIONS) - {"scolarite"})
    try:
        with parcours.client("admin") as c:
            r = c.get(f"/reviser/controle/{i}")
            assert r.status_code in (403, 404) and "Secret admin" not in r.text
            assert "/reviser/controle/" not in c.get("/reviser").text
    finally:
        fonctions.enregistrer(set(fonctions.FONCTIONS))


def test_lien_du_bouton_et_page_gardee_ont_la_meme_adresse(demo):  # noqa: F811
    with db.pour_compte(demo["camille"]):
        i = ajouter(titre="VLAN", jours=1)
    with parcours.client("camille") as c:
        gardees = {p["url"] for p in c.get("/hors-ligne/paquet.json").json()["pages"] if "/controle/" in p["url"]}
        liens = set(re.findall(r'href="(/reviser/controle/[^"]+)"', c.get("/reviser").text))
        assert f"/reviser/controle/{i}" in gardees and liens == gardees and all(hors_ligne.gardable(u) for u in gardees)
    with parcours.client("dominique") as c:
        assert "/controle/" not in c.get("/hors-ligne/paquet.json").text


# --- Scolarité : une semaine puis la suite, trois onglets -----------------------------------------------------

def ev(jours, genre="evaluation", fait=False):
    return {"id": f"x:{jours}", "genre": genre, "le": dans(jours, 10), "fait": fait}


def test_sept_jours_puis_la_suite():
    a = agenda._a_venir([ev(1), ev(6), ev(7), ev(20)], [ev(1, "devoir", True)])
    assert [len(evs) for _, evs in a["proches"]] == [2, 1] and a["nb_suite"] == 2 and a["nb_venir"] == 2 and not a["rien_7_jours"]
    a = agenda._a_venir([ev(12), ev(20)], [])       # semaine vide : le prochain jour, pas une page blanche
    assert len(a["proches"]) == 1 and a["nb_suite"] == 1 and a["rien_7_jours"] and a["nb_venir"] == 0
    a = agenda._a_venir([], [])
    assert not a["a_venir"] and not a["proches"] and not a["rien_7_jours"] and a["nb_suite"] == 0


def test_journee_finie_ouvre_le_jour_suivant(monkeypatch):
    def cours(jour, h):
        d = dt.datetime.combine(jour, dt.time(h), pronote.PARIS)
        return {"date": jour, "creneaux": [{"debut": d, "fin": d + dt.timedelta(hours=1), "matiere": "X"}]}
    auj = dt.datetime.now(pronote.PARIS).date()
    hier, demain = auj - dt.timedelta(days=1), auj + dt.timedelta(days=1)
    monkeypatch.setattr(agenda.emploi_du_temps, "jours", lambda *a: [cours(hier, 8), cours(demain, 8)])
    monkeypatch.setattr(agenda.emploi_du_temps, "connu", lambda *a: True)
    monkeypatch.setattr(agenda.emploi_du_temps, "avant_les_cours", lambda *a: None)
    assert agenda._emploi_du_temps([])["edt_ouvert"] == demain
    monkeypatch.setattr(agenda.emploi_du_temps, "jours", lambda *a: [])
    assert agenda._emploi_du_temps([])["edt_ouvert"] is None


def test_vue_demandee_et_vue_inconnue(demo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pronote.Client, "etat", lambda self: {"connecte": True})
    with parcours.client("camille") as c:
        def montree(url):
            t = c.get(url).text
            return [v for v, reste in re.findall(r'<section class="agenda-vue"[^>]*? data-vue="([\w-]+)"([^>]*)>', t) if "hidden" not in reste]
        assert montree("/agenda") == ["a-venir"] and montree("/agenda?vue=<x>") == ["a-venir"]
        assert montree("/agenda?vue=emploi-du-temps") == ["emploi-du-temps"] and montree("/agenda?vue=documents") == ["documents"]


# --- Réglages : chacun ce qui le concerne -----------------------------------------------------------------------

def test_reglages_selon_le_droit(demo):  # noqa: F811
    moi = ["/compte", "/reglages/profil", "/reglages/apparence", "/notifications", "/tes-donnees"]
    admin = ["/comptes", "/securite", "/etat", "/mise-a-jour", "/reglages/installation"]
    for nom, telephone, administre in (("admin", "/reglages/telephone", True), ("camille", "/reglages/telephone", False),
                                       ("dominique", "/installer", False)):
        with parcours.client(nom) as c:
            page = c.get("/reglages").text
            lignes = re.findall(r'href="([^"]+)" class="ligne-reglage"', page)
            assert lignes == [*moi[:4], telephone, moi[4], *(admin if administre else [])], nom
            assert "data-visite" in page
            scanner = 'href="/raccourci"' in c.get("/reglages/telephone").text
            assert scanner == (c.get("/raccourci").status_code == 200) == (telephone == "/reglages/telephone")
            assert (c.get("/cursus").status_code == 200) == administre == (c.get("/mise-a-jour").status_code == 200)
