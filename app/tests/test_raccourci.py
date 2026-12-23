"""Scanner avec Apple : le raccourci iOS dépose dans l'inbox avec le jeton de son compte, rien d'autre."""
import re

import pytest

from claunote import main, raccourci
from tests.test_site import anonyme, client  # noqa: F401 (fixtures)

CF = {"cf-connecting-ip": "203.0.113.7", "cf-ray": "abc-CDG", "cf-ipcountry": "FR"}


@pytest.fixture
def kd(monkeypatch):
    faits = []

    class FauxKD:
        def ensure_path(self, parent, parts):
            return 900 + len(parts)

        def upload(self, dir_id, nom, contenu, conflict="version"):
            faits.append((dir_id, nom, contenu))
            return {"id": 4242}

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    monkeypatch.setattr(main.db, "noter_depot", lambda kid, compte_id, nom=None: faits.append(("depot", kid, compte_id)))
    return faits


def _jeton(client):  # noqa: F811
    r = client.post("/raccourci/jeton")
    assert r.status_code == 200 and "montré une seule fois" in r.text
    return re.search(r"Bearer (\d+\.[A-Za-z0-9_-]+)", r.text).group(1)


def test_page_et_jeton_montre_une_fois(client):  # noqa: F811
    page = client.get("/raccourci").text
    assert "Créer mon jeton" in page and "/raccourci/envoi" in page and "Envoyer à Claunote" in page
    jeton = _jeton(client)
    assert jeton.startswith("1.")
    page = client.get("/raccourci").text
    assert jeton not in page and "Ouvrir Notes" in page and "Nouveau jeton" in page
    # revue des menus : fil d'Ariane au lieu de « ‹ Déposer », étape 2 repliée une fois le jeton en place, pas d'émojis
    assert 'href="/reglages/telephone">Téléphone</a> › Scanner avec Apple' in page and "‹ Déposer" not in page
    assert '<details class="carte repli" >' in page and "📷" not in page
    assert jeton.split(".")[1] not in str(client.etat)   # la base ne garde que l'empreinte
    assert any(j["type"] == "raccourci_cree" for j in client.journal)
    page = client.get("/deposer").text
    assert "Photo ou scan" in page and "capture=" not in page and "/raccourci" in page


def test_envoi_brut_par_internet_sans_cookie(client, kd):  # noqa: F811
    jeton = _jeton(client)
    client.cookies.clear()   # le raccourci n'a ni session ni appareil approuvé
    r = client.post("/raccourci/envoi", content=b"%PDF-1.7 scan", headers={
        **CF, "Authorization": f"Bearer {jeton}", "Content-Type": "application/pdf"})
    assert r.status_code == 200 and "1 scan envoyé" in r.text
    (dossier, nom, contenu), depot = kd[0], kd[1]
    assert re.fullmatch(r"scan-\d{4}-\d\d-\d\d-\d\d-\d\d-\d\d\.pdf", nom) and contenu == b"%PDF-1.7 scan"
    assert depot == ("depot", 4242, 1) and "scan" in client.appels
    assert raccourci.etat(1)["nb"] == 1


def test_envoi_formulaire_plusieurs_fichiers(client, kd):  # noqa: F811
    jeton = _jeton(client)
    client.cookies.clear()
    r = client.post("/raccourci/envoi", headers={"Authorization": jeton}, files=[
        ("fichier", ("Document numérisé.pdf", b"%PDF-a", "application/pdf")),
        ("fichier", ("IMG_0001", b"\xff\xd8", "image/jpeg"))])
    assert r.status_code == 200 and "2 scans envoyés" in r.text
    assert [f[1] for f in kd if f[0] != "depot"] == ["Document numérisé.pdf", "IMG_0001.jpg"]


def test_jeton_faux_retire_ou_remplace_refuse(client, kd):  # noqa: F811
    ancien = _jeton(client)
    nouveau = _jeton(client)
    client.cookies.clear()
    envoyer = lambda j: client.post("/raccourci/envoi", content=b"%PDF", headers={  # noqa: E731
        "Authorization": f"Bearer {j}", "Content-Type": "application/pdf"})
    assert envoyer(ancien).status_code == 401
    assert envoyer("1.faux-faux-faux-faux-faux-faux-faux-faux").status_code == 401
    assert envoyer("").status_code == 401
    assert envoyer(nouveau).status_code == 200
    assert sum(j["type"] == "raccourci_echec" for j in client.journal) == 3
    raccourci.retirer(1)
    assert envoyer(nouveau).status_code == 401
    assert not [f for f in kd if f[0] == "depot" and f[1] != 4242]


def test_trop_d_echecs_bloque_l_adresse(client):  # noqa: F811
    client.cookies.clear()
    for _ in range(12):
        r = client.post("/raccourci/envoi", content=b"x", headers={"Authorization": "Bearer 1.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"})
    assert r.status_code == 429


def test_jeton_ne_sert_qu_a_deposer(client):  # noqa: F811
    jeton = _jeton(client)
    client.cookies.clear()
    r = client.get("/bibliotheque", headers={"Authorization": f"Bearer {jeton}"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/connexion")
    assert client.get("/raccourci", follow_redirects=False).status_code == 303


def test_nom_du_scan():
    assert raccourci.nom_du_scan("a/b\\c.pdf", "application/pdf") == "a b c.pdf"
    assert raccourci.nom_du_scan("Note", "image/heic") == "Note.heic"
    assert raccourci.nom_du_scan("", "application/octet-stream").endswith(".pdf")


def test_paysage_bloque_sur_telephone_seulement(client):  # noqa: F811
    from tests.conftest import avec_style
    page = avec_style(client, "/deposer")
    assert "Tourne ton téléphone" in page
    assert "(orientation: landscape) and (pointer: coarse) and (max-height: 500px)" in page


def test_siri_ma_journee_et_widget(client, monkeypatch):  # noqa: F811
    """« Dis Siri, ma journée » : phrase lue ; le widget Scriptable reçoit le JSON ; le script est sur la page."""
    import datetime as dt

    from claunote import journee
    jour = dt.date(2026, 12, 8)
    h = lambda hh, mm: dt.datetime(2026, 12, 8, hh, mm, tzinfo=journee.PARIS)  # noqa: E731
    monkeypatch.setattr(journee.emploi_du_temps, "jours", lambda depuis, nb=14, donnees=None: [{"date": jour, "entreprise": False, "creneaux": [
        {"debut": h(8, 10), "fin": h(10, 5), "matiere": "RESEAUX", "salle": "B12"},
        {"debut": h(10, 20), "fin": h(12, 15), "matiere": "ANGLAIS", "statut": "Cours annulé"},
        {"debut": h(14, 0), "fin": h(16, 20), "matiere": "MATHS", "controle": True}]}])
    monkeypatch.setattr(journee.emploi_du_temps, "connu", lambda j, d=None: True)
    monkeypatch.setattr(main.db, "evenements_a_venir", lambda genre=None, jours=60, **_: (
        [{"le": h(14, 0), "matiere": "MATHS", "titre": "DS"}] if genre == "evaluation" else
        [{"le": h(8, 0), "matiere": "ANGLAIS", "titre": "Essay"}] if genre == "devoir" else []))
    monkeypatch.setattr(main.db, "a_revoir_detail", lambda nouvelles_max=None: {"cartes": 10, "points": 2})
    monkeypatch.setattr(journee, "jour_vise", lambda maintenant, quand="auto": jour)
    jeton = _jeton(client)
    page = client.post("/raccourci/jeton").text   # le script du widget arrive rempli avec le nouveau jeton
    nouveau = re.search(r"Bearer (\d+\.[A-Za-z0-9_-]+)", page).group(1)
    assert "/raccourci/jour" in page and "Scriptable" in page and f'const JETON = "Bearer {nouveau}"' in page
    assert jeton != nouveau
    client.cookies.clear()
    r = client.get("/raccourci/jour", headers={**CF, "Authorization": f"Bearer {nouveau}"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "2 cours de 8 h 10 à 16 h 20" in r.text and "salle B12" in r.text and "est annulé" in r.text
    assert "contrôle de" in r.text and "1 devoir à rendre" in r.text and "12 cartes à revoir" in r.text
    d = client.get("/raccourci/jour?format=json", headers={"Authorization": f"Bearer {nouveau}"}).json()
    assert [l["genre"] for l in d["lignes"]] == ["cours", "annule", "controle"] and d["a_revoir"] == 12
    assert client.get("/raccourci/jour", headers={"Authorization": f"Bearer {jeton}"}).status_code == 401


def test_siri_note_dictee(client, monkeypatch):  # noqa: F811
    ajouts = []
    monkeypatch.setattr(main.db, "ajouter_a_note_titree", lambda titre, m: ajouts.append((titre, m)) or 3)
    jeton = _jeton(client)
    client.cookies.clear()
    entete = {"Authorization": f"Bearer {jeton}"}
    r = client.post("/raccourci/note", data={"texte": "  revoir le  VLAN natif "}, headers=entete)
    assert r.status_code == 200 and "Notes dictées" in r.text
    assert ajouts[0][0] == "Notes dictées" and ajouts[0][1].endswith(" : revoir le VLAN natif")
    assert client.post("/raccourci/note", content="OSPF aire 0".encode(), headers={**entete, "Content-Type": "text/plain"}).status_code == 200
    assert client.post("/raccourci/note", json={"texte": "DHCP relais"}, headers=entete).status_code == 200
    assert [m.rsplit(" : ", 1)[1] for _, m in ajouts] == ["revoir le VLAN natif", "OSPF aire 0", "DHCP relais"]
    assert client.post("/raccourci/note", data={"texte": "  "}, headers=entete).status_code == 400
    assert client.post("/raccourci/note", data={"texte": "x"}, headers={"Authorization": "Bearer 1.faux"}).status_code == 401


def test_copie_corrigee_demande_une_photo(client):  # noqa: F811
    r = client.post("/reviser", data={"genre": "copie", "niveau_matiere": "BTS1|Réseaux", "sujet": "DS VLAN"})
    assert r.status_code == 400 and "photo de ta copie" in r.text
    assert "Copie corrigée" in client.get("/reviser/nouvelle").text


def test_ma_journee_dit_les_cours_annules_et_pas_les_devoirs_faits(monkeypatch):
    """L'emploi du temps gardé n'a que les cours maintenus : l'annulation vient du relevé des alertes."""
    import datetime as dt
    import json

    from claunote import db, journee
    h = lambda hh: dt.datetime(2026, 12, 8, hh, tzinfo=journee.PARIS)  # noqa: E731
    cours = lambda hh, m, **k: {"debut": h(hh).isoformat(), "fin": h(hh + 2).isoformat(), "matiere": m, **k}  # noqa: E731
    fenetre = {"du": h(0).isoformat(), "au": (h(0) + dt.timedelta(days=8)).isoformat()}
    etat = {"pronote_edt": json.dumps({**fenetre, "creneaux": [cours(8, "RESEAUX"), cours(14, "MATHS")]}),
            "pronote_cours": json.dumps({**fenetre, "cours": [
                cours(8, "RESEAUX"), cours(8, "RESEAUX", annule=True),   # annulé puis remplacé au même créneau
                cours(10, "ANGLAIS", annule=True), cours(14, "MATHS")]})}
    monkeypatch.setattr(db, "etat_valeur", etat.get)
    monkeypatch.setattr(journee.fonctions, "active", lambda f: f == "scolarite")
    monkeypatch.setattr(db, "evenements_a_venir", lambda genre, *a, **k: [{"le": h(14), "matiere": "MATHS", "titre": "DS"}]
                        if genre == "evaluation" else [{"le": h(0), "matiere": "CEJM", "titre": "Lire", "fait": True}])
    r = journee.resume(h(7))
    assert "2 cours de 8 h à 16 h" in r["phrase"] and "ANGLAIS est annulé" in r["phrase"] and "devoir" not in r["phrase"]
    assert [(l["texte"], l["genre"]) for l in r["lignes"]] == [("RESEAUX", "cours"), ("ANGLAIS", "annule"), ("MATHS", "controle")]
    assert r["devoirs"] == []
def test_page_dit_que_le_jeton_est_a_refaire(client):  # noqa: F811
    _jeton(client)
    assert "Jeton en place" in client.get("/raccourci").text
    client.post("/compte", data={"actuel": "claunote", "nouveau": "nouveau-mdp-2026", "confirmation": "nouveau-mdp-2026"})
    page = client.get("/raccourci").text
    assert "Jeton en place" not in page and "ne marche plus" in page and "Nouveau jeton" in page
    _jeton(client)
    assert "Jeton en place" in client.get("/raccourci").text
