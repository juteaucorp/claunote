"""Fonctionnalités allumées ou coupées par l'admin (fonctions.py) : coupée = nulle part, données gardées."""
import datetime as dt
import json

import pytest

from claunote import auth, comptes, db, fonctions, journee, notifications, pronote
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)


@pytest.fixture(autouse=True)
def frais():
    fonctions.oublier()
    yield
    fonctions.oublier()


def _couper(monkeypatch, *quoi):
    etat = {fonctions.CLE: json.dumps(list(quoi))}
    monkeypatch.setattr(db, "etat_valeur", lambda k: etat.get(k))
    fonctions.oublier()


def test_tout_allume_par_defaut(monkeypatch):
    monkeypatch.setattr(db, "etat_valeur", lambda k: None)
    assert fonctions.coupees() == frozenset()
    assert all(fonctions.active(f) for f in fonctions.FONCTIONS)


def test_base_illisible_ou_valeur_bizarre_tout_reste_allume(monkeypatch):
    def panne(k):
        raise RuntimeError("base")
    monkeypatch.setattr(db, "etat_valeur", panne)
    assert fonctions.coupees() == frozenset()
    fonctions.oublier()
    monkeypatch.setattr(db, "etat_valeur", lambda k: '{"pas": "une liste"}')
    assert fonctions.coupees() == frozenset()


def test_coupee_pour_tout_le_monde_admin_compris(monkeypatch):
    _couper(monkeypatch, "actualites")
    admin = {"id": 1, "role": "admin", "droits": []}
    invite = {"id": 2, "role": "invite", "droits": ["actualites", "essentiel", "notes"]}
    for k in (admin, invite):
        assert not comptes.peut(k, "actualites") and not comptes.peut(k, "essentiel")
        assert comptes.peut(k, "notes")
    assert comptes.peut(admin, "admin")


def test_couper_les_cours_coupe_les_revisions(monkeypatch):
    _couper(monkeypatch, "cours")
    assert fonctions.coupees() == {"cours", "revisions"}
    assert fonctions.droits_coupes() == {"bibliotheque", "deposer", "organiser", "reviser"}
    assert fonctions.active("notes") and fonctions.active("scolarite")


def test_worker_et_notifications_suivent(monkeypatch):
    _couper(monkeypatch, "scolarite", "actualites")
    assert pronote.comptes_relies() == []                       # plus de Pronote ni d'iCal
    assert not notifications.autorisee("actu-alerte:x", None)  # même pour l'admin d'origine
    assert not notifications.autorisee("edt:x", None)
    assert notifications.autorisee("rappel:x", None)
    assert not notifications._avec_edt({"edt": True})          # plus calé sur l'emploi du temps


def test_siri_ne_parle_plus_de_scolarite_ni_de_revisions(monkeypatch):
    _couper(monkeypatch, "scolarite", "revisions")
    monkeypatch.setattr(db, "evenements_a_venir", lambda *a, **k: pytest.fail("Pronote lu"))
    monkeypatch.setattr(db, "a_revoir_detail", lambda **k: pytest.fail("cartes lues"))
    r = journee.resume(dt.datetime(2026, 12, 15, 9, tzinfo=journee.PARIS))
    assert r["lignes"] == [] and r["a_revoir"] == 0 and "rien de prévu" in r["phrase"]


def test_page_admin_couper_puis_rallumer(client, faux_comptes):
    r = client.get("/reglages")
    assert "/reglages/installation" in r.text and "coupées" not in r.text
    assert "/reglages/fonctionnalites" in client.get("/reglages/installation").text
    page = client.get("/reglages/fonctionnalites")
    assert page.status_code == 200 and page.text.count('name="actives"') == 5
    assert client.get("/actualites", follow_redirects=False).status_code != 404

    # Actualités décochée : 404, plus aucun lien, plus dans Réglages ni dans la page d'accueil
    actives = [f for f in fonctions.FONCTIONS if f != "actualites"]
    r = client.post("/reglages/fonctionnalites", data={"actives": actives}, follow_redirects=False)
    assert r.status_code == 303
    assert json.loads(db.etat_valeur(fonctions.CLE)) == ["actualites"]
    fonctions.oublier()
    r = client.get("/actualites")
    assert r.status_code == 404 and "Page introuvable" in r.text and "droit" not in r.text
    assert client.post("/actualites/relever").status_code == 404
    page = client.get("/bibliotheque").text
    assert 'href="/actualites"' not in page
    assert "coupées : Actualités" in client.get("/reglages").text
    assert client.get("/", follow_redirects=False).headers["location"] != "/actualites"

    # Rallumée : tout revient
    client.post("/reglages/fonctionnalites", data={"actives": list(fonctions.FONCTIONS)})
    fonctions.oublier()
    assert json.loads(db.etat_valeur(fonctions.CLE)) == []
    assert 'href="/actualites"' in client.get("/bibliotheque").text


def test_revisions_gardent_leur_choix_quand_les_cours_sont_coupes(client):
    # Révisions coupée d'abord, puis Cours coupés : la case grisée n'est pas envoyée, le choix reste « coupée »
    client.post("/reglages/fonctionnalites", data={"actives": ["actualites", "scolarite", "cours", "notes"]})
    client.post("/reglages/fonctionnalites", data={"actives": ["actualites", "scolarite", "notes"]})
    assert set(json.loads(db.etat_valeur(fonctions.CLE))) == {"cours", "revisions"}
    # Révisions allumée, puis Cours coupés : en rallumant les Cours, les Révisions reviennent
    client.post("/reglages/fonctionnalites", data={"actives": list(fonctions.FONCTIONS)})
    client.post("/reglages/fonctionnalites", data={"actives": ["actualites", "scolarite", "notes"]})
    assert json.loads(db.etat_valeur(fonctions.CLE)) == ["cours"]
    fonctions.oublier()
    assert fonctions.coupees() == {"cours", "revisions"}
    assert client.get("/reviser").status_code == 404 and client.get("/bibliotheque").status_code == 404


def test_reserve_a_l_admin(client, faux_comptes):
    i = faux_comptes.creer_compte("camille", auth.hacher("motdepasse-camille"), "invite", ["bibliotheque"])
    faux_comptes.comptes[i]["conditions_version"] = comptes.CONDITIONS_VERSION
    client.post("/deconnexion")
    client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "motdepasse-camille"})
    assert client.get("/reglages/fonctionnalites").status_code == 403
    assert client.post("/reglages/fonctionnalites", data={"actives": []}).status_code == 403
    assert db.etat_valeur(fonctions.CLE) is None


def test_droits_des_comptes_gardes_quand_on_coupe(client, faux_comptes):
    i = faux_comptes.creer_compte("camille", auth.hacher("motdepasse-camille"), "invite",
                                  ["bibliotheque", "actualites", "essentiel", "claude_demande"])
    client.post("/reglages/fonctionnalites", data={"actives": [f for f in fonctions.FONCTIONS if f != "actualites"]})
    fonctions.oublier()
    fiche = client.get(f"/comptes/{i}").text
    assert 'value="actualites"' not in fiche and 'value="bibliotheque"' in fiche
    # Le formulaire n'envoie plus les cases cachées : les droits Actualités restent sur le compte
    client.post(f"/comptes/{i}/modifier", data={"role": "invite", "droits": ["bibliotheque", "notes"], "actif": "1",
                                                "forfait": "demande"})
    assert set(faux_comptes.comptes[i]["droits"]) == {"bibliotheque", "notes", "actualites", "essentiel", "claude_demande"}
