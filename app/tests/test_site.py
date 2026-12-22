import random
import threading
import base64
import re
from datetime import date

from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient

from claunote import index, lecture, question
from claunote import appareils, db, main, securite, supprimes
from claunote.pages import acces as pages_acces
from claunote.pages import reviser as pages_reviser
from tests.conftest import patcher_site

DOC = {"id": 1, "kdrive_id": 77, "nom": "2025-03-12_vlan.pdf", "statut": "classe", "titre": "Les VLAN",
       "niveau": "BTS1", "matiere": "Réseaux", "type": "TP", "chapitre": "Commutation",
       "date_doc": date(2025, 3, 12), "mots_cles": ["vlan"], "resume": "Configurer des VLAN.",
       "transcription": "# TP VLAN\n<script>alert(1)</script>", "confiance": 0.9, "erreur": None,
       "kdrive_md_id": 78}


@pytest.fixture
def anonyme(monkeypatch):
    """Site sans session : seule la page de connexion répond."""
    appels = []
    monkeypatch.delenv("CLAUNOTE_UTILISATEUR", raising=False)
    monkeypatch.delenv("CLAUNOTE_MOT_DE_PASSE", raising=False)
    monkeypatch.delenv("CLAUNOTE_SECRET", raising=False)
    monkeypatch.setattr(db, "init", lambda: None)
    monkeypatch.setattr(db, "secret_session", lambda: "secret-de-test")
    etat = {}
    monkeypatch.setattr(db, "etat_valeur", lambda k: etat.get(k))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: etat.update({k: v}))
    monkeypatch.setattr(db, "nb_hors_cours", lambda: 2)
    monkeypatch.setattr(db, "nb_documents", lambda: 8)
    monkeypatch.setattr(db, "evenements_a_venir", lambda genre=None, jours=60, **_: [])
    monkeypatch.setattr(db, "documents_pronote", lambda limite=30: [])   # Scolarité les lit même sans Pronote relié
    monkeypatch.setattr(db, "notes_recentes", lambda limite=20: [])
    monkeypatch.setattr(db, "matieres_pronote", lambda: [])
    monkeypatch.setattr(db, "nb_cartes_a_revoir", lambda rev_id=None, nouvelles_max=None: 0)
    monkeypatch.setattr(db, "points_fiche", lambda rev_id: {"total": 0, "vus": 0, "a_revoir": 0})
    monkeypatch.setattr(db, "noter_ouverture", lambda rev_id: None)
    monkeypatch.setattr(db, "candidats_archivage", lambda: ([], []))
    monkeypatch.setattr(db, "archives", lambda: ([], []))
    monkeypatch.setattr(db, "bibliotheque", lambda: [{"niveau": "BTS1", "matiere": "Réseaux", "type": "TP", "n": 3}])
    monkeypatch.setattr(db, "a_verifier", lambda: [{**DOC, "id": 2, "statut": "a_verifier", "confiance": 0.4,
                                                    "note": "Le dossier « BTS1 » indique BTS1", "origine": "BTS1"}])
    monkeypatch.setattr(db, "nb_a_verifier", lambda: 1)
    monkeypatch.setattr(db, "nb_import_a_confirmer", lambda: 0)
    monkeypatch.setattr(db, "generations", lambda compte_id, suivies=(): {"actives": [], "finies": []})
    monkeypatch.setattr(db, "sensibles", lambda decision=None, jours=30: [])
    monkeypatch.setattr(db, "decoupages", lambda limite=10: [])
    monkeypatch.setattr(db, "nb_evaluations_proches", lambda: 0)
    monkeypatch.setattr(db, "document", lambda i: DOC if i == 1 else None)
    monkeypatch.setattr(db, "liste", lambda *a: [DOC])
    monkeypatch.setattr(db, "matieres", lambda: ["Réseaux"])
    monkeypatch.setattr(db, "recherche", lambda q, *a, **k: [{**DOC, "extrait": "les <b>VLAN</b> <i>x</i>"}])
    monkeypatch.setattr(db, "demander_scan", lambda **_: appels.append("scan"))
    monkeypatch.setattr(db, "maj", lambda i, **k: appels.append(("maj", i, k)))
    monkeypatch.setattr(db, "niveaux_matieres", lambda: [{"niveau": "BTS1", "matiere": "Réseaux"}])
    monkeypatch.setattr(db, "choisir_documents", lambda n, m, q="": [1] if q == "" or q == "vlan" else [])
    monkeypatch.setattr(db, "creer_revision", lambda *a, **k: appels.append(("rev",) + a + ((k,) if k.get("campagne_id") else ())) or 5)
    monkeypatch.setattr(db, "campagne_du_jour", lambda jour: None)
    monkeypatch.setattr(db, "campagnes", lambda limite=20: [])
    monkeypatch.setattr(db, "historique", lambda *a: ([], 0))
    monkeypatch.setattr(db, "compte_revisions", lambda: {"genres": {}, "attente": 0, "total": 0})
    monkeypatch.setattr(db, "matieres_revisions", lambda: ["Réseaux"])
    monkeypatch.setattr(db, "niveaux_matieres_comptes", lambda: [{"niveau": "BTS1", "matiere": "Réseaux", "n": 3}])
    monkeypatch.setattr(db, "documents_matiere", lambda n, m: [DOC] if m == "Réseaux" else [])
    monkeypatch.setattr(db, "documents", lambda ids: [DOC] if 1 in ids else [])
    monkeypatch.setattr(db, "file_analyse", lambda: [])
    monkeypatch.setattr(db, "fiabilite_locale", lambda: {"n": 20, "accords": 17, "taux": 0.85, "derniers": []})
    monkeypatch.setattr(db, "bilan_index", lambda: {"documents": 8, "indexes": 8, "passages": 30, "vecteurs": 30})
    monkeypatch.setattr(db, "nb_a_relire", lambda: 0)
    monkeypatch.setattr(db, "file_attente", lambda: {"scans": 0, "revisions": 0, "campagnes": 0, "reclassements": 0})
    monkeypatch.setattr(db, "matieres_par_annee", lambda: [{"niveau": "BTS1", "matiere": "Réseaux", "n": 3}])
    monkeypatch.setattr(db, "matieres_distinctes", lambda: {})
    monkeypatch.setattr(db, "formations", lambda: [])
    monkeypatch.setattr(db, "matieres_regles", lambda: {})
    monkeypatch.setattr(db, "cles_acces", lambda: [])
    # Notes : aucune par défaut (tests/test_notes.py les remplace par une fausse base)
    monkeypatch.setattr(db, "notes_du_document", lambda doc_id: [])
    monkeypatch.setattr(db, "notes_publiques_du_document", lambda doc_id: [])
    monkeypatch.setattr(db, "notes_a_lier", lambda niveau, matiere, doc_id: [])
    monkeypatch.setattr(db, "notes_par_matiere", lambda: {})   # pastilles « Notes · n » de l'onglet Cours (test_notes.py)
    monkeypatch.setattr(db, "notes_lisibles", lambda ids: [])
    monkeypatch.setattr(db, "notes_pour_revision", lambda *a, **k: [])
    monkeypatch.setattr(db, "notes_pour_question", lambda q, n, m, limite=3: [])
    monkeypatch.setattr(db, "partages_notes", lambda: [])
    monkeypatch.setattr(db, "notes", lambda *a, **k: [])
    monkeypatch.setattr(db, "document_partage", lambda doc_id: None)
    monkeypatch.setattr(db, "nb_notes", lambda: {"actives": 0, "libres": 0, "archivees": 0})
    monkeypatch.setattr(db, "souvenirs", lambda compte_id: [])   # mémoire perso de l'IA : vide (test_base_memoire.py)
    # Sécurité : journal en mémoire, alertes notées au lieu d'être envoyées ; cloudflared = le client de test
    journal, alertes = [], []
    securite.reinitialiser()
    main._falsifies.clear()
    monkeypatch.setattr(appareils, "ips_cloudflared", lambda age_max=60: {"testclient"})
    monkeypatch.setattr(appareils, "cloudflared_sans_entete", lambda request: False)   # le client de test fait aussi le VPN
    monkeypatch.setattr(db, "securite_noter", lambda *a: journal.append(dict(zip(
        ("type", "gravite", "ip", "pays", "internet", "chemin", "navigateur", "detail", "alerte"), a))) or len(journal))
    monkeypatch.setattr(db, "securite_ip_connue", lambda ip: any(j["type"] == "connexion_ok" and j["ip"] == ip
                                                                 for j in journal[:-1]))
    monkeypatch.setattr(db, "securite_alerte_envoyee", lambda i: None)
    monkeypatch.setattr(db, "securite_nb_alertes_depuis", lambda depuis: 0)
    monkeypatch.setattr(db, "notification_directe", lambda cle, titre, corps, url: alertes.append((titre, corps)) or None)
    monkeypatch.setattr(db, "abonnements", lambda: [])
    monkeypatch.setattr(db, "nb_actualites_nouvelles", lambda: 0)
    monkeypatch.setattr(db, "alertes_a_montrer", lambda: [])   # pop-up des alertes urgentes (base.html)
    monkeypatch.setattr(db, "alertes_vues", lambda ids=None: 0)
    monkeypatch.setattr(db, "articles", lambda *a, **k: ([], 0))
    monkeypatch.setattr(db, "tendances", lambda *a, **k: [])
    monkeypatch.setattr(db, "actualites_depuis", lambda depuis, limite=5: {"nouveaux": 0, "alertes": 0, "histoires": 0,
                                                                           "non_lus": 0, "a_la_une": []})
    monkeypatch.setattr(lecture, "etat", lambda: {})                 # service lecture absent
    monkeypatch.setattr(lecture, "classer", lambda *a, **k: None)
    monkeypatch.setattr(db, "pieces_jointes", lambda revision_id=None, campagne_id=None, contenu=False: [])
    monkeypatch.setattr(db, "ajouter_pieces", lambda f, revision_id=None, campagne_id=None:
                        appels.append(("pieces", [n for n, _ in f], revision_id, campagne_id)))
    with TestClient(main.app) as c:
        c.appels = appels
        c.etat = etat
        c.journal, c.alertes = journal, alertes
        yield c


@pytest.fixture
def client(anonyme):
    r = anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"}, follow_redirects=False)
    assert r.status_code == 303
    return anonyme


def test_bibliotheque(client):
    r = client.get("/bibliotheque")
    assert r.status_code == 200
    assert "BTS1" in r.text and "3 documents" in r.text and "1 document à vérifier" in r.text and '<span class="badge">1</span>' in r.text


def test_document_neutralise_le_html(client):
    r = client.get("/doc/1")
    assert r.status_code == 200 and "Configurer des VLAN." in r.text
    assert "<script>alert" not in r.text
    assert client.get("/doc/99").status_code == 404


def test_recherche_garde_seulement_le_surlignage(client):
    r = client.get("/recherche", params={"q": "vlan"})
    assert "<b>VLAN</b>" in r.text and "<i>x</i>" not in r.text


def test_scan_et_a_verifier(client):
    assert "Scan demandé" in client.post("/scan").text
    assert client.appels == ["scan"]
    r = client.get("/a-verifier")
    assert "confiance 40 %" in r.text and "indique BTS1" in r.text and "déposé dans « BTS1 »" in r.text


def test_a_verifier_tout_voir_montre_les_autres_sans_les_ranger(client, monkeypatch):
    monkeypatch.setattr(main.comptes, "tout_voir", lambda compte, chemin: True)
    monkeypatch.setattr(db, "a_verifier_ailleurs", lambda: [{"compte_id": 2, "qui": "Camille", "n": 3}])
    r = client.get("/a-verifier")
    assert "Chez les autres comptes" in r.text and "Camille : 3 documents" in r.text


def test_classer_sans_attendre_kdrive(client, monkeypatch):
    """Le site enregistre le classement et répond tout de suite ; le worker déplace les fichiers dans kDrive."""
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: (_ for _ in ()).throw(AssertionError("kDrive"))))
    r = client.post("/doc/1/classer", data={"niveau": "BTS2", "matiere": " Réseaux ", "type": "Cours"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert client.appels[-2:] == [("maj", 1, {"statut": "classe", "niveau": "BTS2", "matiere": "Réseaux", "type": "Cours",
                                              "confiance": 1.0, "note": None, "erreur": None, "relire": False,
                                              "a_ranger": True}), "scan"]


def test_page_reviser(client):
    r = client.get("/reviser")
    assert r.status_code == 200 and "/reviser/nouvelle" in r.text and "/campagne/nouvelle" in r.text
    assert "Mes révisions" in r.text and "Épreuve blanche" in r.text
    r = client.get("/reviser/nouvelle")
    assert 'value="BTS1|Réseaux"' in r.text and "Plan de révision" in r.text and 'name="consigne"' in r.text


def test_reviser_met_les_controles_proches_en_premier(client, monkeypatch):
    import datetime as dt
    le = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)
    monkeypatch.setattr(db, "evenements_a_venir", lambda genre=None, jours=60, **_: [
        {"id": "eval:1", "genre": "evaluation", "titre": "Contrôle VLAN", "matiere": "RESEAUX", "le": le,
         "revision_id": None, "revision_statut": None}] if genre == "evaluation" else [])
    r = client.get("/reviser")
    assert "À faire maintenant" in r.text and "Contrôle VLAN" in r.text and 'href="/reviser/controle/eval:1"' in r.text
    # Ce qui presse d'abord, puis la demande en une phrase (avec le contrôle en exemple), puis l'historique
    assert r.text.index("À faire maintenant") < r.text.index("Dis-moi ce que tu veux réviser") < r.text.index('id="deja"')
    assert "Une fiche pour le contrôle de Réseaux du" in r.text


def test_demander_une_fiche_depuis_un_document(client):
    r = client.post("/reviser", data={"genre": "fiche", "doc_id": "1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/revision/5"
    assert ("rev", "fiche", "Les VLAN", [1], None) in client.appels and "scan" in client.appels


def test_demander_par_matiere_avec_repli(client):
    r = client.post("/reviser", data={"genre": "quiz", "niveau_matiere": "BTS1|Réseaux", "sujet": "ospf"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert ("rev", "quiz", "ospf", [1], None) in client.appels


def test_revision_avec_fichiers_joints(client, monkeypatch):
    assert 'name="pieces"' in client.get("/reviser/nouvelle").text
    assert 'enctype="multipart/form-data"' in client.get("/reviser/nouvelle").text
    fichiers = [("pieces", ("Emploi du temps.jpg", b"\xff\xd8jpeg", "image/jpeg")),
                ("pieces", ("C:\\Users\\camille\\convoc.pdf", b"%PDF-1.4", "application/pdf"))]
    r = client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"}, files=fichiers,
                    follow_redirects=False)
    assert r.status_code == 303
    assert ("pieces", ["Emploi du temps.jpg", "convoc.pdf"], 5, None) in client.appels
    # Rien n'est envoyé dans l'inbox ni ajouté à la bibliothèque
    assert not [a for a in client.appels if a[0] == "maj"]
    r = client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"},
                    files=[("pieces", ("virus.exe", b"MZ", "application/octet-stream"))])
    assert r.status_code == 400 and "virus.exe" in r.text
    patcher_site(monkeypatch, "MAX_PIECE", 3)
    r = client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"},
                    files=[("pieces", ("gros.pdf", b"%PDF-1.4", "application/pdf"))])
    assert r.status_code == 400
    # Champ fichier vide (rien choisi) : accepté
    r = client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"},
                    files=[("pieces", ("", b"", "application/octet-stream"))], follow_redirects=False)
    assert r.status_code == 303


def test_piece_jointe_affichee(client, monkeypatch):
    pieces = {3: {"id": 3, "nom": "edt.png", "contenu": b"\x89PNG", "taille": 4},
              4: {"id": 4, "nom": "convoc.docx", "contenu": b"PK", "taille": 2}}
    monkeypatch.setattr(db, "piece_jointe", lambda i: pieces.get(i))
    r = client.get("/piece/3")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.headers["content-disposition"].startswith("inline")
    assert client.get("/piece/4").headers["content-disposition"].startswith("attachment")
    assert client.get("/piece/9").status_code == 404


def test_plan_sans_date_refuse(client):
    r = client.post("/reviser", data={"genre": "plan", "niveau_matiere": "BTS1|Réseaux"})
    assert r.status_code == 400


def test_voir_revision(client, monkeypatch):
    base = {"id": 5, "genre": "fiche", "sujet": "VLAN", "date_eval": None, "erreur": None,
            "reperes": {"D1": 1}, "statut": "pret", "contenu": "## L'essentiel\nUn VLAN [D1] <b>x</b>"}
    revs = {5: base, 6: {**base, "id": 6, "statut": "en_attente", "contenu": None},
            7: {**base, "id": 7, "genre": "quiz", "contenu": '[{"question": "Q?", "choix": ["a", "b"], '
                '"reponse": 1, "explication": "car", "source": "D1"}]'}}
    monkeypatch.setattr(db, "revision", lambda i: revs.get(i))
    r = client.get("/revision/5")
    assert '<a href="/doc/1">[D1]</a>' in r.text and "<b>x</b>" not in r.text and "Les VLAN" in r.text
    assert 'data-vivant="recharger"' in client.get("/revision/6").text  # rechargée quand elle est prête
    r = client.get("/revision/7")
    assert "Voir la réponse" in r.text and "B. b" in r.text
    assert client.get("/revision/99").status_code == 404


def test_revision_controle_hors_sujet_et_attente_opus(client, monkeypatch):
    import datetime as dt
    import json
    from claunote import modeles
    base = {"id": 5, "genre": "fiche", "sujet": "VLAN", "date_eval": None, "erreur": None, "reperes": {},
            "statut": "pret", "contenu": "## VLAN\nTexte"}
    revs = {5: {**base, "controle": {"ok": False, "ecarts": ["partie OSPF : routage"], "recentre": True}},
            6: {**base, "id": 6, "controle": {"ok": True, "ecarts": [], "recentre": True,
                                               "ecarts_avant": ["partie NAT"]}},
            7: {**base, "id": 7, "statut": "en_attente", "contenu": None}}
    monkeypatch.setattr(db, "revision", lambda i: revs.get(i))
    r = client.get("/revision/5").text
    assert "Peut-être hors sujet" in r and "partie OSPF : routage" in r
    assert "Recentrée automatiquement" in client.get("/revision/6").text and "partie NAT" in client.get("/revision/6").text
    assert "attend Opus 5.6" not in client.get("/revision/7").text
    reprise = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).isoformat()
    monkeypatch.delenv("CLAUDE_REPLI_CREATION", raising=False)
    monkeypatch.setattr(db, "etat_valeur", lambda cle: json.dumps({"modeles": {"opus": {"jusqu_a": reprise}}})
                        if cle == "service" else None)
    assert "attend Opus 5.6" in client.get("/revision/7").text
    monkeypatch.setitem(modeles.NOMS, "opus", "Opus 7")   # le nom suit le modèle réellement utilisé
    assert "attend Opus 7, en pause" in client.get("/revision/7").text
    assert modeles.obligatoire("fiche")


def test_logo_et_page_deposer(client):
    assert client.get("/static/logo.svg").status_code == 200
    r = client.get("/deposer")
    assert r.status_code == 200 and "webkitdirectory" in r.text and 'class="maj actif"' in r.text


def test_deposer_garde_les_dossiers(client, monkeypatch):
    faits = []

    class FauxKD:
        def ensure_path(self, parent, parts):
            faits.append(("path", parent, parts))
            return 900 + len(parts)

        def upload(self, dir_id, nom, contenu, conflict="version"):
            faits.append(("upload", dir_id, nom, contenu, conflict))
            return {"id": 1}

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    patcher_site(monkeypatch, "INBOX_ID", 10)
    fichiers = [("fichiers", ("Terminale/Maths/suites.pdf", b"%PDF-1", "application/pdf")),
                ("fichiers", ("Terminale/Maths/cours2.pdf", b"%PDF-2", "application/pdf")),
                ("fichiers", ("config.yml", b"x", "text/plain")),
                ("fichiers", ("Projet/node_modules/lib/doc.pdf", b"x", "application/pdf")),
                ("fichiers", ("Terminale/~$suites.docx", b"x", "application/octet-stream")),
                ("fichiers", ("../../photo.JPG", b"img", "image/jpeg"))]
    r = client.post("/deposer", files=fichiers, data={"niveau": ""})
    assert r.status_code == 200 and "3 fichiers envoyés" in r.text and "config.yml" in r.text
    assert "node_modules" in r.text and "~$suites.docx" in r.text
    assert ("path", 10, ["Terminale", "Maths"]) in faits and ("path", 10, []) in faits
    assert [f for f in faits if f[0] == "path"].count(("path", 10, ["Terminale", "Maths"])) == 1
    assert ("upload", 902, "suites.pdf", b"%PDF-1", "rename") in faits
    assert ("upload", 900, "photo.JPG", b"img", "rename") in faits
    assert "scan" in client.appels


def test_deposer_un_tres_gros_fichier_par_morceaux(client, monkeypatch):
    faits = []

    class FauxKD:
        def ensure_path(self, parent, parts):
            return 900

        def upload(self, dir_id, nom, contenu, conflict="version"):
            faits.append(("upload", nom))

        def upload_flux(self, dir_id, nom, fichier, taille, conflict="rename"):
            faits.append(("flux", nom, taille, fichier.read(3)))

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    patcher_site(monkeypatch, "GROS_FICHIER", 10)
    client.post("/deposer?paquet=1", files=[("fichiers", ("annee-bts1.pdf", b"%PDF-" + b"x" * 50, "application/pdf")),
                                            ("fichiers", ("petit.pdf", b"%PDF", "application/pdf"))])
    assert faits == [("flux", "annee-bts1.pdf", 55, b"%PD"), ("upload", "petit.pdf")]


def test_deposer_par_paquets_en_json(client, monkeypatch):
    class FauxKD:
        def ensure_path(self, parent, parts):
            return 900

        def upload(self, dir_id, nom, contenu, conflict="version"):
            return {"id": 1}

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    r = client.post("/deposer?paquet=1", files=[("fichiers", ("BTS1/Dev/cours.docx", b"PK", "application/octet-stream")),
                                                ("fichiers", ("BTS1/Dev/app.json", b"x", "application/json"))])
    assert r.json() == {"envoyes": ["BTS1/Dev/cours.docx"], "ignores": ["BTS1/Dev/app.json"]}
    page = client.get("/deposer").text
    assert '".docx"' in page and '"node_modules"' in page  # mêmes filtres côté navigateur


def test_page_import(client, monkeypatch):
    inutile = {"kdrive_id": 5, "lot": "Cours", "chemin": "Cours/Dev/.vscode", "nom": ".vscode", "categorie": "code",
               "decision": "inutile", "raison": "dossier « .vscode » d'outil de développement", "dossier": True}
    page = {"kdrive_id": 7, "lot": "Cours", "chemin": "Cours/Maths/IMG_1.jpg", "nom": "IMG_1.jpg", "ordre": 0}
    page2 = {**page, "kdrive_id": 8, "nom": "scan2.pdf", "ordre": 1}
    bilan = {"lot": "Cours", "le": None, "total": 9, "documents": 4, "en_attente": 2, "variantes": 1,
             "pages_fusionnees": 3, "fusions": 1, "inutiles": 1, "inutiles_traites": 0,
             "resume": "Rangé par année scolaire puis par matière.", "compris": {"Cours/2023-2024": {"niveau": "BTS1"}}}
    monkeypatch.setattr(db, "import_bilan", lambda: [bilan])
    monkeypatch.setattr(db, "import_dossiers", lambda lot: {"Cours/2023-2024": 3, "Cours/2023-2024/Réseaux/TP": 1})
    monkeypatch.setattr(db, "import_fichiers", lambda d, ids=None: [inutile] if d == "inutile" else [])
    monkeypatch.setattr(db, "import_groupes", lambda sur: ["Cours/Maths/img"])
    monkeypatch.setattr(db, "import_groupe", lambda g: [page, page2])
    r = client.get("/import")
    assert r.status_code == 200
    assert ".vscode" in r.text and "Supprimer la sélection" in r.text
    assert "/import/fichier/7" in r.text and 'name="coupes" value="1"' in r.text
    assert "Rangé par année scolaire" in r.text and "BTS1" in r.text and "Réseaux" in r.text and "TP" in r.text


def test_page_import_personnels_et_gros_scans(client, monkeypatch):
    doute = {"id": 3, "kdrive_id": 9, "nom": "scan-impots.pdf", "chemin": "Vrac/scan-impots.pdf", "categorie": "impots",
             "raisons": ["en-tête : « avis d imposition »"], "pages": None, "decision": "doute", "le": None}
    jete = {**doute, "id": 4, "nom": "RIB.pdf", "categorie": "banque", "raisons": ["nom du fichier « RIB.pdf »"],
            "decision": "corbeille"}
    gros = {"kdrive_id": 11, "nom": "annee-bts1.pdf", "chemin": "annee-bts1.pdf", "pages": 312, "statut": "fait",
            "coupes": {}, "maj_le": None,
            "plan": {"documents": [{"pages": [1, 2, 3], "titre": "Les VLAN", "matiere": "Réseaux"}],
                     "sensibles": {"sur": {"pages": [40], "categorie": "banque", "raisons": ["IBAN valide"]}},
                     "blanches": [4, 5]}}
    for nom in ("import_bilan", "import_groupes"):
        monkeypatch.setattr(db, nom, lambda *a, **k: [])
    monkeypatch.setattr(db, "import_fichiers", lambda d, ids=None: [])
    monkeypatch.setattr(db, "sensibles", lambda decision=None, jours=30: [doute] if decision == "doute" else [jete])
    monkeypatch.setattr(db, "decoupages", lambda limite=10: [gros])
    r = client.get("/import")
    assert r.status_code == 200
    assert "Documents personnels ?" in r.text and "scan-impots.pdf" in r.text and "impôts" in r.text
    assert "RIB.pdf" in r.text and "mis à la corbeille" in r.text
    assert "annee-bts1.pdf" in r.text and "Les VLAN" in r.text and "312 pages" in r.text
    assert "pages 40 personnelles (corbeille)" in r.text and "2 pages blanches" in r.text


def test_choix_personnels(client, monkeypatch):
    marques, choix = [], []
    monkeypatch.setattr(db, "sensible_choisir", lambda ids, d: choix.append((ids, d)) or [{"kdrive_id": 9}])
    monkeypatch.setattr(db, "import_marquer", lambda ids, d, **k: marques.append((ids, d)) or len(ids))
    r = client.post("/import/personnels", data={"ids": ["3"], "action": "supprimer"}, follow_redirects=False)
    assert r.status_code == 303 and "corbeille" in r.headers["location"]
    assert choix == [([3], "supprime")] and marques == [([9], "supprimer")]
    client.post("/import/personnels", data={"ids": ["3"], "action": "analyser"}, follow_redirects=False)
    assert choix[-1] == ([3], "analyser") and marques[-1] == ([9], "analyser")
    assert client.post("/import/personnels", data={"ids": ["3"], "action": "x"}).status_code == 400


def test_choix_import(client, monkeypatch):
    marques = []
    lignes = [{"kdrive_id": 5, "nom": "a.yml", "dossier": False}, {"kdrive_id": 6, "nom": "b.pdf", "dossier": False}]
    monkeypatch.setattr(db, "import_fichiers", lambda d, ids=None: [l for l in lignes if l["kdrive_id"] in ids])
    monkeypatch.setattr(db, "import_marquer", lambda ids, d, **k: marques.append((ids, d)) or len(ids))
    r = client.post("/import/choix", data={"ids": ["5", "6"], "action": "supprimer"}, follow_redirects=False)
    assert r.status_code == 303 and marques[-1] == ([5, 6], "supprimer") and "corbeille" in r.headers["location"]
    client.post("/import/choix", data={"ids": ["5", "6"], "action": "analyser"}, follow_redirects=False)
    assert marques[-1] == ([6], "analyser")  # le .yml ne s'analyse pas
    assert client.post("/import/choix", data={"ids": ["5"], "action": "tout"}).status_code == 400


def test_decouper_les_scans(client, monkeypatch):
    marques = []
    pages = [{"kdrive_id": 10 + i, "ordre": i} for i in range(5)]
    monkeypatch.setattr(db, "import_groupe", lambda g: pages)
    monkeypatch.setattr(db, "import_marquer", lambda ids, d, **k: marques.append((ids, d, k)))
    r = client.post("/import/decouper", data={"groupe": "C/img", "coupes": ["2", "4"]}, follow_redirects=False)
    assert r.status_code == 303 and "3+documents" in r.headers["location"]
    assert ([10], "page", {"groupe": "C/img#1", "ordre": 0, "sur": True}) in marques
    assert ([13], "page", {"groupe": "C/img#2", "ordre": 1, "sur": True}) in marques
    assert ([14], "analyser", {"groupe": None}) in marques
    marques.clear()
    client.post("/import/decouper", data={"groupe": "C/img", "action": "separer"}, follow_redirects=False)
    assert [m[1] for m in marques] == ["analyser"] * 5


def test_apercu_import_seulement_pour_les_fichiers_du_tri(client, monkeypatch):
    monkeypatch.setattr(db, "import_connus", lambda ids: {})
    assert client.get("/import/fichier/123").status_code == 404


def test_deposer_avec_niveau(client, monkeypatch):
    faits = []

    class FauxKD:
        def ensure_path(self, parent, parts):
            faits.append(parts)
            return 5

        def upload(self, *a, **k):
            return {}

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    client.post("/deposer", files=[("fichiers", ("a.pdf", b"1", "application/pdf"))], data={"niveau": "BTS2"})
    assert faits == [["BTS2"]]
    assert client.post("/deposer", files=[("fichiers", ("a.pdf", b"1"))], data={"niveau": "Master"}).status_code == 400


class FauxPronote:
    etat_ = {"connecte": False}
    appels = []

    def __init__(self, *a, **k):
        pass

    def etat(self):
        return self.etat_

    def connexion_qr(self, qr, pin):
        FauxPronote.appels.append(("qr", qr, pin))
        if pin == "0000":
            from claunote.pronote import ErreurPronote
            raise ErreurPronote("Pronote a refusé la connexion : code PIN incorrect.")
        FauxPronote.etat_ = {"connecte": True, "nom": "MARTIN Camille", "classe": "BTS SIO 2"}

    def deconnexion(self):
        FauxPronote.appels.append(("deconnexion",))
        FauxPronote.etat_ = {"connecte": False}


@pytest.fixture
def agenda(client, monkeypatch):
    from datetime import datetime, timedelta
    from claunote import pronote
    FauxPronote.etat_, FauxPronote.appels = {"connecte": False}, []
    monkeypatch.setattr(pronote, "Client", FauxPronote)
    monkeypatch.setattr(pronote, "synchroniser", lambda: {"connecte": True, "evenements": 2, "preparees": [], "erreurs": []})
    bientot = datetime.now(pronote.PARIS).replace(hour=8, minute=0) + timedelta(days=5)
    evs = {"cours:c1": {"id": "cours:c1", "genre": "evaluation", "matiere": "SISR - RESEAUX", "titre": "Évaluation de Sisr",
                        "description": "", "le": bientot, "fait": False, "revision_id": None, "revision_statut": None},
           "devoir:d1": {"id": "devoir:d1", "genre": "evaluation", "matiere": "ANGLAIS", "titre": "Unit 4",
                         "description": "Test <b>unit 4</b>", "le": bientot, "fait": False, "revision_id": None,
                         "revision_statut": None},
           "devoir:d2": {"id": "devoir:d2", "genre": "devoir", "matiere": "CEJM", "titre": "Lire",
                         "description": "Lire le dossier 4", "le": bientot, "fait": True, "revision_id": None}}
    monkeypatch.setattr(db, "evenements_a_venir", lambda genre, jours, **_: [e for e in evs.values() if e["genre"] == genre])
    monkeypatch.setattr(db, "evenement", lambda i: evs.get(i))
    monkeypatch.setattr(db, "notes_recentes", lambda limite=20: [
        {"le": bientot, "matiere": "MATHEMATIQUES", "commentaire": "DS suites", "coefficient": 2.0,
         "valeur": {"genre": 0, "points": 15.5}, "sur": {"genre": 0, "points": 20},
         "moyenne_classe": {"genre": 0, "points": 11}}])
    monkeypatch.setattr(db, "etat_valeur", lambda k: "2026-10-23T14:00" if k == "pronote_synchro" else None)
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: client.appels.append(("etat", k, v)))
    monkeypatch.setattr(db, "documents_pronote", lambda limite=30: [
        {"le": bientot, "matiere": "SISR - RESEAUX", "nom": "cours-vlan.pdf", "titre": "Chapitre 3", "categorie": "Cours",
         "statut": "depose", "url": None, "erreur": None, "doc_id": 12, "doc_statut": "classe", "doc_titre": "Les VLAN"},
        {"le": bientot, "matiere": "SISR - RESEAUX", "nom": "Packet Tracer", "titre": "", "categorie": "Cours",
         "statut": "lien", "url": "https://www.netacad.com/pt", "erreur": None, "doc_id": None, "doc_statut": None,
         "doc_titre": None},
        {"le": bientot, "matiere": "CEJM", "nom": "piege", "titre": "", "categorie": "", "statut": "lien",
         "url": "javascript:alert(1)", "erreur": None, "doc_id": None, "doc_statut": None, "doc_titre": None},
        {"le": bientot, "matiere": "CEJM", "nom": "dossier4.pdf", "titre": "Lire", "categorie": "Travail à faire",
         "statut": "depose", "url": None, "erreur": None, "doc_id": None, "doc_statut": None, "doc_titre": None}])
    monkeypatch.setattr(pronote, "preparer", lambda e: 42 if e["matiere"] == "SISR - RESEAUX" else None)
    client.evs = evs
    return client


def test_agenda_connexion_qr(agenda):
    r = agenda.get("/agenda")
    assert r.status_code == 200 and "Connecter Pronote" in r.text and "/static/jsQR.js" in r.text
    r = agenda.post("/agenda/connexion-qr", data={"qr": '{"jeton":"j"}', "pin": "0000"})
    assert "code PIN incorrect" in r.text and "Connecter Pronote" in r.text
    r = agenda.post("/agenda/connexion-qr", data={"qr": ' {"jeton":"j"} ', "pin": "1234"})
    assert ("qr", '{"jeton":"j"}', "1234") in FauxPronote.appels
    assert "Connecté à Pronote : 2 évaluation(s)" in r.text and "MARTIN Camille" in r.text
    assert ("etat", "pronote_documents", "oui") in agenda.appels and "scan" in agenda.appels   # documents seuls


def test_agenda_connecte(agenda, monkeypatch):
    FauxPronote.etat_ = {"connecte": True, "nom": "MARTIN Camille", "classe": "BTS SIO 2"}
    r = agenda.get("/agenda")
    assert 'aria-label="Évaluations et devoirs à venir"' in r.text and "tes cours&nbsp;: Réseaux" in r.text
    # Refonte : évaluations et devoirs sur une seule frise, compte Pronote replié en bas
    assert r.text.index("Évaluation de Sisr") < r.text.index("Lire le dossier 4") < r.text.index('id="pronote"')
    assert "pas de cours classés pour cette matière" in r.text  # anglais
    assert "Test &lt;b&gt;unit 4&lt;/b&gt;" in r.text
    assert "15,5/20" in r.text and "coef 2" in r.text and "ven. 23/10 à 14 h 00" in r.text
    assert '<li class="avenir-fait">' in r.text
    # Les notes sont sous l'onglet Résultats, les profs et leurs documents restent sur la page
    assert "ven. 23/10 à 14 h 00" in r.text and 'href="/agenda/resultats"' in r.text
    monkeypatch.setattr(db, "resultats_donnees", lambda: {"periodes": [], "notes": []})
    notes = agenda.get("/agenda/resultats").text
    assert "15,5/20" in notes and "coef 2" in notes
    assert '<li class="fait">' in r.text
    assert '<a href="/doc/12">Les VLAN</a>' in r.text and "classé" in r.text
    assert 'href="https://www.netacad.com/pt"' in r.text and "javascript:" not in r.text
    assert "en analyse…" in r.text


def test_agenda_css_sans_reste_colle(agenda):
    """Un reste de règle collé avalait la suivante : la barre de défilement des jours n'était plus cachée."""
    import tinycss2
    css = re.search(r"<style>(\s*\.agenda-synchro.*?)</style>", agenda.get("/agenda").text, re.S).group(1)
    regles = [tinycss2.serialize(r.prelude).strip() for r in tinycss2.parse_stylesheet(css, True, True)]
    assert ".edt-jours::-webkit-scrollbar" in regles and not any(";" in r for r in regles)


def test_agenda_coefficient_a_virgule(agenda, monkeypatch):
    FauxPronote.etat_ = {"connecte": True}
    [n] = db.notes_recentes()
    monkeypatch.setattr(db, "notes_recentes", lambda limite=20: [{**n, "coefficient": 1.0499999523162842}])   # REAL en base
    monkeypatch.setattr(db, "resultats_donnees", lambda: {"periodes": [], "notes": []})
    assert "coef 1,05<" in agenda.get("/agenda/resultats").text


def test_agenda_emploi_du_temps(agenda, monkeypatch):
    import json
    from datetime import datetime, timedelta
    from claunote import pronote
    FauxPronote.etat_ = {"connecte": True, "nom": "MARTIN Camille", "classe": "BTS SIO 2"}
    c1 = agenda.evs["cours:c1"]["le"]                       # le contrôle de réseaux, dans 5 jours à 8 h
    demain = (datetime.now(pronote.PARIS) + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    creneau = lambda d, h, m, disp=False: {"debut": d.isoformat(), "fin": (d + timedelta(hours=h)).isoformat(),
                                           "matiere": m, "dispense": disp, "genre": "lesson", "salle": "B12", "prof": "M. Prof"}
    edt = {"du": (demain - timedelta(days=1)).replace(hour=0).isoformat(), "au": (demain + timedelta(days=20)).isoformat(),
           "creneaux": [creneau(demain, 2, "SISR - RESEAUX"), creneau(c1, 2, "SISR - RESEAUX"),
                        creneau(c1 + timedelta(days=1), 4, "MATHEMATIQUES", True)]}
    valeurs = {"pronote_synchro": "2026-10-23T14:00", "pronote_edt": json.dumps(edt)}
    monkeypatch.setattr(db, "etat_valeur", lambda k: valeurs.get(k))
    monkeypatch.setattr(db, "a_revoir_par_matiere", lambda: {"Réseaux": {"cartes": 5, "paquet": 7, "fiche": None}})
    r = agenda.get("/agenda")
    assert r.status_code == 200 and "Emploi du temps" in r.text and "B12 · M. Prof" in r.text
    assert "Contrôle</span>" in r.text and "En entreprise" in r.text and "Dispensé" in r.text
    assert "À revoir avant tes cours de demain" in r.text and 'href="/cartes/session?paquet=7"' in r.text
    # Jour en entreprise : mallette dessinée (plus d'émoji 💼 collé au nom du jour, illisible sur l'onglet choisi)
    assert "💼" not in r.text and r.text.count('class="edt-marque"><svg') == 1 and "en entreprise\"" in r.text
    # Journée en entreprise = un seul bloc ; carte Aujourd'hui avec le jour suivant
    assert r.text.count('class="edt-bloc-entreprise"') == 1 and 'aria-label="Aujourd\'hui"' in r.text


def test_agenda_service_absent(agenda, monkeypatch):
    from claunote import pronote

    class Panne(FauxPronote):
        def etat(self):
            raise pronote.ErreurPronote("Le service Pronote ne répond pas (ConnectError).")
    monkeypatch.setattr(pronote, "Client", Panne)
    from claunote import db
    synchro = db.etat_valeur
    monkeypatch.setattr(db, "etat_valeur", lambda k: None)
    r = agenda.get("/agenda")
    assert "ne tourne pas" in r.text and "docker compose up" in r.text and "ConnectError" not in r.text
    # déjà synchronisé : l'agenda de la dernière synchro reste lisible
    monkeypatch.setattr(db, "etat_valeur", synchro)
    r = agenda.get("/agenda")
    assert "dernière synchronisation" in r.text and "Unit 4" in r.text


def test_agenda_preparer(agenda):
    r = agenda.post("/agenda/preparer", data={"ev_id": "cours:c1"}, follow_redirects=False)
    assert r.headers["location"] == "/revision/42"
    # Pas de cours : formulaire de révision prérempli
    r = agenda.post("/agenda/preparer", data={"ev_id": "devoir:d1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/reviser/nouvelle?sujet=Unit+4&genre=fiche&date_eval=")
    agenda.evs["cours:c1"]["revision_id"] = 7
    assert agenda.post("/agenda/preparer", data={"ev_id": "cours:c1"}, follow_redirects=False).headers["location"] == "/revision/7"
    assert agenda.post("/agenda/preparer", data={"ev_id": "x"}).status_code == 404


def test_reviser_prerempli(client):
    r = client.get("/reviser", params={"sujet": "VLAN", "matiere": "Réseaux", "genre": "plan", "date_eval": "2030-01-02"})
    assert str(r.url).startswith("http://testserver/reviser/nouvelle?")  # anciens liens : vers le formulaire
    assert 'value="VLAN"' in r.text and "selected" in r.text and 'value="2030-01-02"' in r.text
    assert 'value="plan" checked' in r.text


def test_deconnexion(agenda):
    FauxPronote.etat_ = {"connecte": True, "nom": "X"}
    agenda.post("/agenda/deconnexion")
    assert ("deconnexion",) in FauxPronote.appels


# --- Connexion ----------------------------------------------------------------

def test_pages_protegees(anonyme):
    r = anonyme.get("/revision/5?x=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/connexion?suite=%2Frevision%2F5%3Fx%3D1"
    assert anonyme.post("/scan").status_code == 401
    assert anonyme.post("/scan", headers={"HX-Request": "true"}).headers["HX-Redirect"] == "/connexion"
    assert anonyme.get("/cartes/anki", follow_redirects=False).status_code == 303
    for public in ("/connexion", "/static/logo.svg", "/manifest.webmanifest", "/sw.js", "/hors-ligne"):
        assert anonyme.get(public).status_code == 200, public
    assert "Bibliothèque" not in anonyme.get("/connexion").text  # pas de menu avant connexion
    # Ressemblent à une page publique mais exigent la connexion (ancien test par préfixe « /appareil »)
    for prive in ("/appareils/code", "/appareils/abc/retirer", "/connexionx", "/installerx", "/certificat.crtx"):
        assert anonyme.post(prive).status_code == 401, prive


def test_connexion_et_deconnexion(anonyme):
    r = anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "faux", "suite": "/cartes"})
    assert r.status_code == 401 and "incorrect" in r.text
    r = anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote", "suite": "/cartes"},
                     follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/cartes"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie
    assert "Mot de passe par défaut" in anonyme.get("/bibliotheque", follow_redirects=False).text
    anonyme.post("/deconnexion")
    assert anonyme.get("/", follow_redirects=False).status_code == 303


def test_connexion_pas_de_redirection_externe(anonyme):
    for suite in ("https://mechant.example", "//mechant.example", "/\\mechant.example"):
        r = anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote", "suite": suite},
                         follow_redirects=False)
        assert r.headers["location"] == "/"


def test_identifiants_du_env(monkeypatch, anonyme, faux_comptes):
    """Installation d'avant les comptes : l'admin reprend l'identifiant et le mot de passe du .env."""
    from claunote import auth
    faux_comptes.comptes[1].update(hash=None, identifiant="admin")   # pas encore migré
    monkeypatch.setenv("CLAUNOTE_UTILISATEUR", "camille")
    monkeypatch.setenv("CLAUNOTE_MOT_DE_PASSE", auth.hacher("s3cret"))
    with TestClient(main.app) as c:
        assert c.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"}).status_code == 401
        r = c.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "s3cret"}, follow_redirects=False)
        assert r.status_code == 303
        assert "Tu utilises le mot de passe par défaut" not in c.get("/").text


def test_blocage_apres_5_echecs(anonyme):
    for _ in range(5):
        anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "faux"})
    r = anonyme.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"}, follow_redirects=False)
    assert r.status_code == 401 and "Trop d&#39;essais" in r.text


# --- Flashcards, Anki, PWA ----------------------------------------------------

CARTE = {"id": 31, "revision_id": 8, "recto": "Qu'est-ce qu'un VLAN ?", "verso": "Un réseau virtuel\n<b>isolé</b>",
         "source": "D1", "facilite": 2.5, "intervalle": 0, "repetitions": 0, "prochaine": date(2026, 10, 23),
         "vue_le": None, "sujet": "VLAN", "reperes": {"D1": 1}}


@pytest.fixture
def cartes(client, monkeypatch):
    monkeypatch.setattr(db, "paquets", lambda: [{"id": 8, "sujet": "VLAN", "cree_le": date(2026, 10, 23),
                                                 "total": 1, "a_revoir": 1, "nouvelles": 1}])
    monkeypatch.setattr(db, "prochaine_carte", lambda paquet=None, nouvelles_max=None: CARTE if paquet in (None, 8) else None)
    monkeypatch.setattr(db, "cartes", lambda rev_id=None: [CARTE] if rev_id in (None, 8) else [])
    monkeypatch.setattr(db, "carte", lambda i: CARTE if i == 31 else None)
    monkeypatch.setattr(db, "revision", lambda i: {"id": i, "genre": "cartes", "sujet": "VLAN", "statut": "pret"})
    monkeypatch.setattr(db, "maj_carte", lambda *a, lue=None: client.appels.append(("carte",) + a) or True)
    return client


def test_page_cartes(cartes):
    r = cartes.get("/cartes")
    assert "1 carte à revoir" in r.text and "/cartes/session?paquet=8" in r.text and "/cartes/anki?paquet=8" in r.text


def test_session_et_notation(cartes):
    r = cartes.get("/cartes/session?paquet=8")
    assert "Qu'est-ce qu'un VLAN ?" in r.text.replace("&#39;", "'")
    assert "Un réseau virtuel<br>&lt;b&gt;isolé&lt;/b&gt;" in r.text and 'href="/doc/1"' in r.text
    assert "1 min" in r.text and "10 min" in r.text
    assert "plus rien à revoir" in cartes.get("/cartes/session?paquet=9").text
    r = cartes.post("/cartes/31/noter", data={"note": "4", "paquet": "8"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/cartes/session?paquet=8"
    _, cid, note, m = cartes.appels[-1]
    assert (cid, note, m["repetitions"]) == (31, 4, 1) and m["fsrs"]["state"] == 1   # en apprentissage
    assert cartes.post("/cartes/31/noter", data={"note": "2"}).status_code == 400
    assert cartes.post("/cartes/99/noter", data={"note": "4"}).status_code == 200   # supprimée entre-temps : la suite, pas une erreur


def test_export_anki(cartes):
    import sqlite3
    import tempfile
    import zipfile
    from pathlib import Path
    r = cartes.get("/cartes/anki?paquet=8")
    assert r.status_code == 200 and 'filename="claunote-vlan.apkg"' in r.headers["content-disposition"]
    with tempfile.TemporaryDirectory() as tmp:
        apkg = Path(tmp) / "x.apkg"
        apkg.write_bytes(r.content)
        zipfile.ZipFile(apkg).extract("collection.anki2", tmp)
        champs = sqlite3.connect(Path(tmp) / "collection.anki2").execute("SELECT flds FROM notes").fetchone()[0]
    recto, verso, source = champs.split("\x1f")
    assert recto == "Qu&#x27;est-ce qu&#x27;un VLAN ?" and verso == "Un réseau virtuel<br>&lt;b&gt;isolé&lt;/b&gt;"
    assert source == "Les VLAN"
    assert cartes.get("/cartes/anki?paquet=9").status_code == 404


def test_revision_flashcards(cartes, monkeypatch):
    monkeypatch.setattr(db, "revision", lambda i: {"id": 8, "genre": "cartes", "sujet": "VLAN", "statut": "pret",
                                                   "contenu": "[]", "reperes": {"D1": 1}, "date_eval": None})
    r = cartes.get("/revision/8")
    assert "1 flashcard" in r.text and "/cartes/session?paquet=8" in r.text
    assert 'value="cartes"' in cartes.get("/reviser").text


def test_pwa(anonyme):
    m = anonyme.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    assert m.json()["start_url"] == "/" and len(m.json()["icons"]) == 3
    assert "/static/site.js?v=" in anonyme.get("/connexion").text and 'rel="manifest"' in anonyme.get("/connexion").text
    assert "serviceWorker" in (Path(main.__file__).parent / "static" / "site.js").read_text()
    assert anonyme.get("/static/icone-512.png").status_code == 200


# --- Compte, reclassement, hors cours, actions de masse -------------------------

def test_changer_mot_de_passe(client, faux_comptes):
    assert "Mot de passe par défaut" in client.get("/bibliotheque").text
    r = client.post("/compte", data={"actuel": "faux", "nouveau": "nouveau-mdp-2026", "confirmation": "nouveau-mdp-2026"})
    assert r.status_code == 400 and "actuel incorrect" in r.text
    r = client.post("/compte", data={"actuel": "claunote", "nouveau": "court", "confirmation": "court"})
    assert "12 caractères" in r.text
    r = client.post("/compte", data={"actuel": "claunote", "nouveau": "nouveau-mdp-2026", "confirmation": "autre-mdp-2026"})
    assert "différents" in r.text
    r = client.post("/compte", data={"actuel": "claunote", "nouveau": "nouveau-mdp-2026", "confirmation": "nouveau-mdp-2026"})
    assert r.status_code == 200 and "Mot de passe changé" in r.text
    assert faux_comptes.comptes[1]["hash"].startswith("scrypt:") and not faux_comptes.comptes[1]["mdp_defaut"]
    # Cet appareil reste connecté, l'ancien mot de passe ne marche plus
    page = client.get("/bibliotheque", follow_redirects=False)
    assert page.status_code == 200 and "Mot de passe par défaut" not in page.text
    client.post("/deconnexion")
    assert client.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"}).status_code == 401
    r = client.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "nouveau-mdp-2026"}, follow_redirects=False)
    assert r.status_code == 303


def test_mot_de_passe_du_site_prioritaire(anonyme, faux_comptes):
    """Mot de passe déjà choisi sur la page Compte avant les comptes : c'est lui que l'admin garde."""
    from claunote import auth
    faux_comptes.comptes[1]["hash"] = None   # pas encore migré
    anonyme.etat["mot_de_passe"] = auth.hacher("choisi-sur-le-site")
    with TestClient(main.app) as c:
        assert c.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"}).status_code == 401
        assert c.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "choisi-sur-le-site"},
                      follow_redirects=False).status_code == 303


class FauxKD:
    def __init__(self):
        self.moves = []

    def ensure_path(self, parent, parts):
        self.moves.append(("path", parts))
        return 500

    def move(self, fid, dest):
        self.moves.append(("move", fid, dest))


def test_reclasser_depuis_la_page_du_document(client, monkeypatch):
    kd = FauxKD()
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: kd))
    r = client.get("/doc/1")
    assert "Modifier le classement" in r.text and 'name="retour" value="/doc/1"' in r.text
    r = client.post("/doc/1/classer", data={"niveau": "BTS2", "matiere": "Réseaux", "type": "Cours", "retour": "/doc/1"},
                    follow_redirects=False)
    assert r.headers["location"] == "/doc/1"
    r = client.post("/doc/1/hors-cours", data={"retour": "/doc/1"}, follow_redirects=False)
    assert r.headers["location"] == "/doc/1" and not kd.moves      # rangé par le worker, pas pendant la requête
    assert client.appels[-2:] == [("maj", 1, {"statut": "hors_cours", "note": None, "erreur": None, "a_ranger": True}), "scan"]
    r = client.post("/doc/1/classer", data={"niveau": "BTS2", "matiere": "x", "type": "Cours",
                                            "retour": "https://ailleurs.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_page_hors_cours(client, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(db, "hors_cours", lambda limite=100: [{"id": 4, "nom": "bulletin.pdf", "titre": "Bulletin T1",
                                                    "resume": "Notes du 1er trimestre", "date_doc": None,
                                                    "cree_le": dt.datetime(2026, 10, 23, 12, 0, tzinfo=dt.timezone.utc),
                                                    "origine": None}])
    r = client.get("/hors-cours")
    assert "Bulletin T1" in r.text and "23/10/2026 14:00" in r.text and "Remettre dans les cours" in r.text
    assert "2 documents" in client.get("/bibliotheque").text


@pytest.fixture
def organiser(client, monkeypatch):
    import datetime as dt
    vu = {}
    doc = {"id": 1, "nom": "a.pdf", "titre": "Les VLAN", "statut": "a_verifier", "niveau": None, "matiere": "Réseaux",
           "type": "TP", "origine": "Scans/lot 3", "cree_le": dt.datetime(2026, 10, 23, 13, 5, tzinfo=dt.timezone.utc),
           "a_ranger": False, "erreur": None}
    monkeypatch.setattr(db, "organiser", lambda filtres, limite=25, decalage=0: vu.update(
        filtres=filtres, limite=limite, decalage=decalage) or ([doc], 60))
    monkeypatch.setattr(db, "ids_filtres", lambda filtres: vu.update(tous=filtres) or [1, 2, 3])
    monkeypatch.setattr(db, "maj_masse", lambda ids, **k: vu.setdefault("masse", []).append((ids, k)) or len(ids))
    monkeypatch.setattr(db, "completer_classement", lambda ids: vu.setdefault("completer", []).append(ids))
    client.vu = vu
    return client


def test_page_organiser_filtre_par_heure_d_ajout(organiser):
    import datetime as dt
    r = organiser.get("/organiser", params={"du": "2026-10-23T14:00", "au": "2026-10-23T16:00", "niveau": "-"})
    assert r.status_code == 200 and "Les VLAN" in r.text and "Scans/lot 3" in r.text and "23/10/2026 15:05" in r.text
    f = organiser.vu["filtres"]
    assert f["du"].isoformat() == "2026-10-23T14:00:00+02:00" and f["au"].hour == 16 and f["niveau"] == "-"
    assert f["du"].utcoffset() == dt.timedelta(hours=2)
    assert organiser.get("/organiser", params={"du": "hier"}).status_code == 400


def test_organiser_pagination(organiser):
    r = organiser.get("/organiser", params={"page": 2, "statut": "classe"})
    assert organiser.vu["limite"] == 25 and organiser.vu["decalage"] == 25
    assert "page 2/3" in r.text and "26–50 sur 60" in r.text and "Sélectionner les 60 résultats" in r.text
    assert "page=1" in r.text and "page=3" in r.text and "statut=classe" in r.text
    organiser.get("/organiser", params={"par": 100})
    assert organiser.vu["limite"] == 100
    organiser.get("/organiser", params={"par": 7})
    assert organiser.vu["limite"] == 25
    organiser.get("/organiser", params={"page": 9})  # au-delà de la fin : dernière page
    assert organiser.vu["decalage"] == 50


def test_action_sur_tous_les_resultats(organiser):
    r = organiser.post("/organiser", data={"action": "niveau", "nouveau_niveau": "BTS2", "tous": "1",
                                           "requete": "du=2026-10-23T14%3A00&niveau=&statut=classe&par=25"},
                       follow_redirects=False)
    assert organiser.vu["masse"][-1] == ([1, 2, 3], {"niveau": "BTS2"})
    assert organiser.vu["tous"]["statut"] == "classe" and organiser.vu["tous"]["du"].hour == 14
    assert "3+documents" in r.headers["location"]


def test_supprimer(organiser, monkeypatch):
    supprimes, corbeille = [], []
    monkeypatch.setattr(db, "mettre_a_la_corbeille", corbeille.extend)
    monkeypatch.setattr(db, "supprimer", lambda i: supprimes.append(i))
    r = organiser.post("/doc/1/supprimer", data={"retour": "/a-verifier"}, follow_redirects=False)
    assert r.headers["location"] == "/a-verifier" and corbeille == [77, 78] and supprimes == [1]
    assert organiser.post("/doc/99/supprimer").status_code == 404
    r = organiser.post("/organiser", data={"ids": ["1", "99"], "action": "supprimer", "requete": "par=25"},
                       follow_redirects=False)
    assert "1+document+supprim" in r.headers["location"] and supprimes == [1, 1]


def test_actions_de_masse(organiser):
    requete = "du=2026-10-23T14%3A00&au=&niveau=&matiere=&type=&statut=&texte="
    r = organiser.post("/organiser", data={"ids": ["1", "2"], "action": "niveau", "nouveau_niveau": "BTS2",
                                           "nouveau_type": "TP", "requete": requete}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/organiser?du=2026-10-23T14%3A00")
    assert "2+documents+modifi" in r.headers["location"]
    assert organiser.vu["masse"][-1] == ([1, 2], {"niveau": "BTS2"}) and organiser.vu["completer"][-1] == [1, 2]
    assert "scan" in organiser.appels
    organiser.post("/organiser", data={"ids": ["1"], "action": "ia"})
    assert organiser.vu["masse"][-1] == ([1], {"statut": "reclasser"})
    organiser.post("/organiser", data={"ids": ["1"], "action": "matiere", "nouvelle_matiere": " Maths "})
    assert organiser.vu["masse"][-1] == ([1], {"matiere": "Maths"})
    organiser.post("/organiser", data={"ids": ["1"], "action": "hors_cours"})
    assert organiser.vu["masse"][-1] == ([1], {"statut": "hors_cours"})
    organiser.post("/organiser", data={"ids": ["1"], "action": "cours"})
    assert organiser.vu["masse"][-1] == ([1], {"statut": "a_verifier"})
    assert organiser.post("/organiser", data={"ids": ["1"], "action": "niveau", "nouveau_niveau": "Master"}).status_code == 400
    assert organiser.post("/organiser", data={"ids": ["1"], "action": "matiere"}).status_code == 400
    assert organiser.post("/organiser", data={"ids": ["1"], "action": "effacer"}).status_code == 400


def test_plus_de_page_aujourd_hui_actualites_dans_les_onglets(client):
    """« Aujourd'hui » a disparu : l'accueil mène aux Actualités, qui prennent sa place dans les onglets."""
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/actualites"
    r = client.get("/bibliotheque")
    assert "Aujourd'hui" not in r.text
    nav = r.text.split('class="onglets verre"')[1].split("</nav>")[0]
    assert nav.index("/actualites") < nav.index("/bibliotheque") < nav.index("/reviser") < nav.index("/agenda")
    assert '<span class="compteur">8</span>' in nav           # nombre total de cours sur l'onglet Cours
    # Menu Plus réduit : Ajouter, Ranger, Réglages (Activité et Tout voir sont dans Réglages)
    plus = nav.split('id="plus"')[1]
    assert "Ajouter<small>" in plus and "Ranger<small>" in plus and 'href="/reglages"' in plus
    assert "Activité<small>" not in plus and "tout-voir" not in plus


def test_page_reglages_mene_a_tout(client):
    r = client.get("/reglages")
    assert r.status_code == 200
    for url in ("/compte", "/notifications", "/tes-donnees", "/comptes", "/securite", "/etat",
                "/reglages/installation", "/comptes/tout-voir", "/deconnexion",
                "/reglages/profil", "/reglages/apparence", "/reglages/telephone", "/mise-a-jour"):
        assert f'"{url}"' in r.text, url
    # Administration : 5 entrées ; Cursus et Fonctionnalités sont des onglets de Configuration du site
    admin = r.text.split("Administration</h2>")[1].split("</div>")[0]
    assert admin.count('class="ligne-reglage"') == 5
    for titre in ("Comptes", "Sécurité", "Serveur", "Mise à jour", "Configuration du site"):
        assert f"<strong>{titre}</strong>" in admin, titre
    assert "Activité" not in r.text and "Installation du site" not in r.text
    # Ce qui a quitté la page reste à un toucher, sur la page qui le regroupe
    for groupe, urls in {"/reglages/telephone": ("/installer", "/raccourci", "/raccourci#siri-widget"),
                         "/reglages/profil": ("/reglages/memoire",), "/tes-donnees": ("/supprimes",),
                         "/reglages/installation": ("/cursus", "/reglages/fonctionnalites")}.items():
        page = client.get(groupe).text
        assert all(f'href="{u}"' in page for u in urls), groupe
    # Serveur = onglets État · Ressources · Sauvegardes · Analyses · Erreurs ; Comptes = onglets Comptes · Demandes IA
    onglets = client.get("/comptes").text.split('class="onglets-page"')[1].split("</nav>")[0]
    assert '"/comptes"' in onglets and '"/demandes"' in onglets
    # Les pages de réglages ont un retour vers Réglages au lieu d'une rangée d'onglets
    page = client.get("/compte").text
    assert 'href="/reglages">Réglages</a> ›' in page and 'class="onglets-page"' not in page


def test_reglages_sans_administration_pour_un_invite(client, faux_comptes):
    from claunote import auth
    from claunote import comptes
    i = faux_comptes.creer_compte("camille", auth.hacher("motdepasse-camille"), "invite", ["bibliotheque"])
    faux_comptes.comptes[i]["conditions_version"] = comptes.CONDITIONS_VERSION
    client.post("/deconnexion")
    client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "motdepasse-camille"})
    r = client.get("/reglages")
    assert r.status_code == 200 and "/notifications" in r.text and "Administration" not in r.text and "/comptes" not in r.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/bibliotheque"
    assert client.get("/reglages/installation").status_code == 403
    assert client.get("/cursus").status_code == 403
    assert client.post("/cursus/ajouter", data={"modele": "master"}).status_code == 403
    assert i


def test_page_cursus_admin(client, monkeypatch):
    """Administration › Cursus : l'admin définit formations, années et options ; garde-fous affichés."""
    from claunote import cursus
    monkeypatch.setattr(cursus, "_cache", {"brut": object(), "cursus": None, "erreur_le": 0.0})
    monkeypatch.setattr(db, "niveaux_utilises", lambda: {"BTS1": 12})
    r = client.get("/cursus")
    assert r.status_code == 200 and "Adapte-le" in r.text and "BTS1 = 1re année" in r.text
    r = client.post("/cursus/ajouter", data={"modele": "master"})
    assert r.status_code == 200 and "Cursus enregistré." in r.text and "M2 = 2e année" in r.text
    assert cursus.codes()[-2:] == ["M1", "M2"] and "Adapte-le" not in r.text
    r = client.post("/cursus/3/modifier", data={"nom": "Master MEEF", "options": "1er degré, 2nd degré",
                                                "annees": "M1 = Master 1\nM2 = Master 2 ; master deux"})
    assert "Master MEEF option" not in r.text and cursus.suggestions("M1") == ["Master MEEF 1er degré", "Master MEEF 2nd degré"]
    r = client.post("/cursus/2/modifier", data={"nom": "BTS", "annees": "BTS-A\nBTS2"})
    assert "Impossible de retirer ou de recoder BTS1 (12 éléments)" in r.text and "BTS1" in cursus.codes()
    r = client.post("/cursus/3/deplacer", data={"sens": "-1"})
    assert [f["nom"] for f in cursus.lire()["formations"]][2] == "Master MEEF"
    client.post("/cursus/0/supprimer")
    assert cursus.codes()[0] == "Seconde"
    r = client.get("/reglages")
    assert "Lycée général et technologique, Master MEEF, BTS · 7 années" in r.text


def test_documents_en_erreur(client, monkeypatch):
    moves = []
    erreur = {**DOC, "id": 3, "statut": "erreur", "titre": None, "nom": "scan_flou.pdf", "niveau": None,
              "matiere": None, "type": None, "erreur": "pas de JSON dans la réponse : 'Je ne peux pas'"}
    monkeypatch.setattr(db, "a_verifier", lambda: [erreur, {**DOC, "id": 2, "statut": "a_verifier", "note": None,
                                                            "origine": None, "confiance": 0.5}])
    r = client.get("/a-verifier")
    assert "En erreur" in r.text and "scan_flou.pdf" in r.text and "réussi à lire le document" in r.text
    assert "Classer à la main" in r.text and "/doc/3/supprimer" in r.text and "/doc/3/hors-cours" in r.text
    assert "À confirmer" in r.text and "Tout réessayer" not in r.text  # un seul en erreur

    class KD:
        def move(self, fid, dest):
            moves.append((fid, dest))

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: KD()))
    monkeypatch.setattr(db, "document", lambda i: {**DOC, "statut": "erreur"} if i == 3 else DOC)
    client.post("/doc/3/reessayer")
    assert moves == [] and client.appels[-2] == ("maj", 3, {"statut": "nouveau", "erreur": None})
    client.post("/doc/1/reessayer")  # déjà rangé : remis dans l'inbox
    assert moves == [(77, main.INBOX_ID)]
    # Dossier Inbox choisi dans l'assistant (base, pas .env), donc connu après le démarrage : c'est lui qui sert
    monkeypatch.setattr(main, "INBOX_ID", 502)
    client.post("/doc/1/reessayer")
    assert moves[-1] == (77, 502)
    monkeypatch.setattr(db, "reessayer_erreurs", lambda: 2)
    assert client.post("/a-verifier/reessayer-tout", follow_redirects=False).status_code == 303


def _introuvable(code=404):
    demande = httpx.Request("GET", "https://kdrive")
    return httpx.HTTPStatusError(str(code), request=demande, response=httpx.Response(code, request=demande))


def test_reessayer_un_document_disparu_de_kdrive(client, monkeypatch):
    present = []

    class KD:
        def move(self, fid, dest):
            raise _introuvable()

        def stat(self, fid):
            if not present:
                raise _introuvable()
            return {"id": fid}
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: KD()))
    monkeypatch.setattr(db, "document", lambda i: DOC)
    r = client.post("/doc/1/reessayer")
    assert r.status_code == 404 and "plus à sa place" in r.text
    assert not any(a[0] == "maj" for a in client.appels)   # rien relancé : il n'y a plus de fichier
    present.append(1)   # le fichier est là : c'est l'inbox qui est introuvable, une panne à voir comme telle
    assert client.post("/doc/1/reessayer").status_code == 500


def test_apercu_import_d_une_image_disparue(client, monkeypatch):
    class KD:
        def download(self, fid, dest):
            raise _introuvable(codes[0])
    codes = [404]
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: KD()))
    monkeypatch.setattr(db, "import_connus", lambda ids: {7: "document"})
    monkeypatch.setattr(db, "import_fichiers", lambda d, ids=None: [{"nom": "page1.jpg"}])
    r = client.get("/import/fichier/7")
    assert r.status_code == 404 and "plus à sa place" in r.text
    codes[0] = 403   # un refus n'est pas un fichier disparu
    assert client.get("/import/fichier/7").status_code == 500


def test_explication_erreur():
    assert "30 minutes" in main.explication_erreur("Claude Code trop long (30 min)")[0]
    assert "abîmé" in main.explication_erreur("fichier .docx illisible : File is not a zip file")[0]
    assert "limite" in main.explication_erreur("usage limit reached")[0]
    assert main.explication_erreur(None)[0] == "L'analyse a échoué."


def test_installer_et_certificat_sans_connexion(anonyme, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUNOTE_HOTE", "10.8.0.5")
    monkeypatch.setattr(pages_acces, "CA", tmp_path / "root.crt")
    monkeypatch.setattr(pages_acces, "CA_URL", "http://127.0.0.1:9/root.crt")   # Caddy absent
    monkeypatch.setitem(pages_acces._ca_cache, "pem", None)
    r = anonyme.get("/installer")
    assert r.status_code == 200 and "https://10.8.0.5/" in r.text and "pas encore créé" in r.text
    assert anonyme.get("/certificat.crt").status_code == 404
    der = b"\x30\x82certificat"
    (tmp_path / "root.crt").write_text("-----BEGIN CERTIFICATE-----\n"
                                       + base64.b64encode(der).decode() + "\n-----END CERTIFICATE-----\n")
    r = anonyme.get("/certificat.crt")
    assert r.content == der and r.headers["content-type"] == "application/x-x509-ca-cert"
    assert "Télécharger le certificat" in anonyme.get("/installer").text
    assert anonyme.get("/notifications", follow_redirects=False).status_code == 303  # le reste demande la connexion


def test_installer_par_cloudflare_sans_certificat(anonyme, monkeypatch, tmp_path):
    """Par l'adresse Internet (Cloudflare fournit le HTTPS) : pas d'étape certificat, et le certificat n'est pas servi."""
    monkeypatch.setenv("CLAUNOTE_TUNNEL_APPAREILS", "0")
    monkeypatch.setenv("CLAUNOTE_HOTE", "10.8.0.5")
    monkeypatch.setattr(pages_acces, "CA", tmp_path / "root.crt")
    monkeypatch.setitem(pages_acces._ca_cache, "pem", None)
    (tmp_path / "root.crt").write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    cf = {"cf-ray": "abc-CDG", "cf-ipcountry": "FR"}
    r = anonyme.get("/installer", headers=cf)
    assert r.status_code == 200 and "certificat" not in r.text.lower() and "Installer l'appli" in r.text
    assert anonyme.get("/certificat.crt", headers=cf).status_code == 404
    local = anonyme.get("/installer").text      # par le VPN : certificat proposé, iPhone et Android expliqués
    assert "Télécharger le certificat" in local and "Certificat CA" in local and "Profil téléchargé" in local


def test_page_notifications(client, monkeypatch):
    abos = []
    monkeypatch.setattr(db, "abonnements", lambda: list(abos))
    monkeypatch.setattr(db, "enregistrer_abonnement", lambda *a: abos.append(dict(zip(
        ("endpoint", "p256dh", "auth", "appareil"), a), cree_le=None)))
    monkeypatch.setattr(db, "retirer_abonnement", lambda e: abos.clear())
    monkeypatch.setattr(db, "notifications_recentes", lambda limite=10: [])
    monkeypatch.setattr(db, "etat_initialiser", lambda k, v: client.etat.setdefault(k, v))
    r = client.get("/notifications")
    assert r.status_code == 200 and "Rappel du jour" in r.text and "applicationServerKey" in r.text
    assert client.post("/notifications/test").text.startswith("Aucun appareil")
    assert client.post("/notifications/abonnement", json={"endpoint": "e"}).status_code == 400
    client.post("/notifications/abonnement", json={"endpoint": "https://web.push.apple.com/x",
                                                   "keys": {"p256dh": "p", "auth": "a"}, "appareil": "iPhone (appli)"})
    # Une adresse interne (Ollama, la base…) n'est pas un appareil : le site l'appellerait à chaque notification
    assert client.post("/notifications/abonnement", json={"endpoint": "http://ollama:11434/api", "keys": {
        "p256dh": "p", "auth": "a"}}).status_code == 400 and len(abos) == 1
    assert abos[0]["appareil"] == "iPhone (appli)" and "iPhone (appli)" in client.get("/notifications").text
    monkeypatch.setattr(main.notifications, "envoyer_a_tous", lambda *a: (1, []))
    assert client.post("/notifications/test").text == "Envoyée sur 1 appareil."
    r = client.post("/notifications/reglages", data={"heure": "19:00", "silence_debut": "22:30", "silence_fin": "07:00",
                                                     "pronote": "true"}, follow_redirects=False)
    assert r.status_code == 303
    p = main.notifications.preferences()
    assert p["heure"] == "19:00" and p["pronote"] is True and p["rappel"] is False and p["revisions"] is False
    assert client.post("/notifications/reglages", data={"heure": "25h"}).status_code == 400
    client.post("/notifications/desabonnement", json={"endpoint": "https://web.push.apple.com/x"})
    assert abos == []


REV = {"id": 5, "genre": "examen", "sujet": "Suites", "date_eval": None, "erreur": None, "reperes": {"D1": 1},
       "statut": "pret", "contenu": "# Épreuve\n## Exercice 1\nCalculer [D1]\n\n## Corrigé\nRéponse",
       "matiere": "Maths", "niveau": "BTS2", "campagne_id": None, "campagne_titre": None, "consigne": "Sans calculatrice",
       "fait_le": None, "score": None, "cree_le": None}


def test_epreuve_blanche_et_pdf(client, monkeypatch):
    monkeypatch.setattr(db, "revision", lambda i: REV if i == 5 else None)
    r = client.get("/revision/5")
    assert "Voir le corrigé" in r.text and r.text.index("Exercice 1") < r.text.index("Réponse")
    assert "Sans calculatrice" in r.text and "data-partager" in r.text and "/revision/5/pdf?corrige=0" in r.text
    r = client.get("/revision/5/pdf")
    assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF-")
    assert "inline" in r.headers["content-disposition"]
    sujet = client.get("/revision/5/pdf?corrige=0&telecharger=1")
    assert "attachment" in sujet.headers["content-disposition"] and "sujet" in sujet.headers["content-disposition"]
    assert len(sujet.content) < len(r.content)  # sans la page du corrigé
    monkeypatch.setattr(db, "revision", lambda i: {**REV, "statut": "en_attente"})
    assert client.get("/revision/5/pdf").status_code == 404


def test_sources_web_affichees(client, monkeypatch):
    web = [{"repere": "W1", "titre": "Légifrance", "url": "https://www.legifrance.gouv.fr/a?b=1&c=2"}]
    monkeypatch.setattr(db, "revision", lambda i: {**REV, "genre": "fiche", "contenu": "Le contrat [D1] [W1] [W9]",
                                                   "sources_web": web})
    r = client.get("/revision/5")
    assert 'href="https://www.legifrance.gouv.fr/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">[W1]' in r.text
    assert "[W9]" in r.text and "Complété avec le web · 1" in r.text and "www.legifrance.gouv.fr · web" in r.text
    assert client.get("/revision/5/pdf").content.startswith(b"%PDF-")


def test_quiz_pdf_et_score(client, monkeypatch):
    quiz = {**REV, "genre": "quiz", "contenu": '[{"question": "Q?", "choix": ["a", "b"], "reponse": 1, '
                                                '"explication": "car", "source": "D1"}]'}
    monkeypatch.setattr(db, "revision", lambda i: quiz)
    vu = []
    monkeypatch.setattr(db, "marquer_fait", lambda i, fait=True, score=None: vu.append((i, fait, score)))
    assert client.get("/revision/5/pdf").content.startswith(b"%PDF-")
    r = client.post("/revision/5/fait", data={"bonnes": "1", "total": "1"}, follow_redirects=False)
    assert r.status_code == 303 and vu == [(5, True, {"bonnes": 1, "total": 1})]
    client.post("/revision/5/fait", data={"fait": "0"}, follow_redirects=False)
    assert vu[-1] == (5, False, None)


def test_supprimer_et_relancer_revision(client, monkeypatch):
    vu = []
    monkeypatch.setattr(db, "revision", lambda i: {**REV, "campagne_id": 3})
    monkeypatch.setattr(supprimes, "mettre_de_cote", lambda genre, titre, ids: vu.append(("suppr", *ids[0])) or 8)
    monkeypatch.setattr(db, "relancer_revision", lambda i: vu.append(("relance", i)))
    r = client.post("/revision/5/supprimer", follow_redirects=False)
    assert r.headers["location"] == "/campagne/3" and "%2Fsupprimes%2F8%2Frestaurer" in r.headers["set-cookie"]
    assert client.post("/revision/5/relancer", follow_redirects=False).headers["location"] == "/revision/5"
    assert vu == [("suppr", "revisions", 5), ("relance", 5)] and "scan" in client.appels


def test_historique_filtre(client, monkeypatch):
    vu = {}
    lignes = [{"id": 5, "genre": "quiz", "sujet": "VLAN", "statut": "pret", "date_eval": None,
               "cree_le": date(2026, 10, 20), "niveau": "BTS1", "matiere": "Réseaux", "fait_le": None,
               "score": {"bonnes": 7, "total": 10}, "campagne_id": 2, "campagne_titre": "BTS blanc"}]
    monkeypatch.setattr(db, "historique", lambda *a: vu.update(args=a) or (lignes, 45))
    import datetime as dt
    monkeypatch.setattr(main.templates.env, "filters", {**main.templates.env.filters,
                                                        "paris": lambda d: d.strftime("%d/%m/%Y 00:00")})
    r = client.get("/reviser", params={"filtre": "quiz", "m": "Réseaux", "q": "vl", "page": 2})
    assert vu["args"] == ("quiz", "Réseaux", "vl", 20, 20)
    assert "7/10" in r.text and "BTS blanc" in r.text and "Page 2 / 3" in r.text and "20/10/2026" in r.text
    # Filtre en direct : seulement la liste
    r = client.get("/reviser", params={"filtre": "inconnu"}, headers={"HX-Request": "true", "HX-Target": "historique"})
    assert vu["args"][0] == "" and r.text.lstrip().startswith('<div id="historique">') and "<h1>" not in r.text


def test_nouvelle_revision_avec_contexte_et_cours(client):
    r = client.post("/reviser", data={"genre": "examen", "niveau_matiere": "BTS1|Réseaux", "sujet": "VLAN",
                                      "consigne": "  2 h  ", "doc_ids": ["1", "x"]}, follow_redirects=False)
    assert r.status_code == 303 and ("rev", "examen", "VLAN", [1], None) in client.appels
    r = client.get("/reviser/documents", params={"niveau_matiere": "BTS1|Réseaux", "nom": "docs:BTS1|Réseaux"})
    assert 'name="docs:BTS1|Réseaux" value="1"' in r.text and "Les VLAN" in r.text
    assert "Les VLAN" in client.get("/reviser/nouvelle?doc=1").text


def test_creer_campagne(client, monkeypatch):
    monkeypatch.setattr(db, "creer_campagne", lambda *a: client.appels.append(("campagne",) + a) or 9)
    r = client.get("/campagne/nouvelle")
    assert 'value="BTS1|Réseaux"' in r.text and 'name="genres" value="examen" checked' in r.text
    donnees = {"titre": "BTS blanc", "consigne": "Maths lundi", "debut": "2026-11-02", "fin": "2026-11-06",
               "matieres": ["BTS1|Réseaux"], "genres": ["examen", "fiche", "plan"], "sujet:BTS1|Réseaux": "vlan"}
    r = client.post("/campagne", data=donnees, follow_redirects=False)
    assert r.headers["location"] == "/campagne/9"
    assert ("campagne", "BTS blanc", "Maths lundi", date(2026, 11, 2), date(2026, 11, 6), []) in client.appels
    revs = [a for a in client.appels if a[0] == "rev"]
    assert revs == [("rev", "examen", "Réseaux : vlan", [1], date(2026, 11, 6), {"consigne": "Maths lundi", "campagne_id": 9}),
                    ("rev", "fiche", "Réseaux : vlan", [1], None, {"consigne": "Maths lundi", "campagne_id": 9})]
    r = client.post("/campagne", data=donnees, files=[("pieces", ("planning.pdf", b"%PDF-1.4", "application/pdf"))],
                    follow_redirects=False)
    assert ("pieces", ["planning.pdf"], None, 9) in client.appels
    assert 'name="pieces"' in client.get("/campagne/nouvelle").text
    assert client.post("/campagne", data={**donnees, "fin": "2026-10-01"}).status_code == 400
    assert client.post("/campagne", data={**donnees, "genres": ["plan"]}).status_code == 400


def test_campagne_plusieurs_annees_et_dates_d_epreuves(client, monkeypatch):
    """Maths cochée en BTS1 et BTS2 : un seul jeu de supports sur les cours des deux années, à la date saisie."""
    monkeypatch.setattr(db, "niveaux_matieres_comptes", lambda: [
        {"niveau": "BTS1", "matiere": "Maths", "n": 2}, {"niveau": "BTS2", "matiere": "Mathématiques", "n": 1}])
    monkeypatch.setattr(db, "choisir_documents", lambda n, m, q="": {"BTS1": [1, 2], "BTS2": [3]}[n])
    monkeypatch.setattr(db, "creer_campagne", lambda *a: client.appels.append(("campagne",) + a) or 9)
    page = client.get("/campagne/nouvelle").text
    assert page.count('data-concept="mathematique"') == 2 and 'id="epreuves"' in page
    r = client.post("/campagne", data={
        "titre": "BTS blanc", "consigne": "", "debut": "2026-11-02", "fin": "2026-11-06",
        "matieres": ["BTS1|Maths", "BTS2|Mathématiques"], "genres": ["examen", "fiche"],
        "epreuve_matiere": ["Mathématiques", "CEJM"], "epreuve_date": ["2026-11-03", "2026-11-04"],
        "epreuve_heure": ["08:00", "x"]}, follow_redirects=False)
    assert r.status_code == 303
    campagne = next(a for a in client.appels if a[0] == "campagne")
    assert campagne[-1] == [{"cle": "mathematique", "matiere": "Mathématiques", "date": "2026-11-03", "heure": "08:00"}]
    revs = [a for a in client.appels if a[0] == "rev"]
    assert [(g, s, ids, d) for _, g, s, ids, d, _ in revs] == [
        ("examen", "Mathématiques", [3, 1, 2], date(2026, 11, 3)), ("fiche", "Mathématiques", [3, 1, 2], None)]
    assert "plusieurs années (BTS1, BTS2)" in revs[0][-1]["consigne"]


def test_page_campagne(client, monkeypatch):
    import datetime as dt
    from claunote import pronote
    jour = dt.datetime.now(pronote.PARIS).date()   # « aujourd'hui » de la page : heure de Paris, pas UTC (23 h-minuit)
    campagne = {"id": 9, "titre": "BTS blanc", "consigne": "Maths lundi", "debut": jour, "fin": jour + dt.timedelta(days=2),
                "statut": "pret", "erreur": None, "faits": [f"{jour}:0"],
                "programme": {"conseil": "Courage !", "jours": [{"date": jour.isoformat(), "titre": "Réseaux", "taches": [
                    {"matiere": "Réseaux", "quoi": "Faire l'épreuve", "duree": 120, "support": "examen"},
                    {"matiere": "Réseaux", "quoi": "Relire la fiche", "duree": 20, "support": "fiche"}]}]}}
    revs = [{"id": 5, "genre": "examen", "sujet": "Réseaux", "statut": "pret", "niveau": "BTS1", "matiere": "Réseaux",
             "fait_le": None, "score": None, "erreur": None, "doc_ids": [1]},
            {"id": 6, "genre": "fiche", "sujet": "Réseaux", "statut": "en_attente", "niveau": "BTS1", "matiere": "Réseaux",
             "fait_le": None, "score": None, "erreur": None, "doc_ids": [1]}]
    monkeypatch.setattr(db, "campagne", lambda i: campagne if i == 9 else None)
    monkeypatch.setattr(db, "revisions_campagne", lambda i: revs)
    campagne["epreuves"] = [{"cle": "reseau", "matiere": "Réseaux", "date": jour.isoformat(), "heure": "08:00"}]
    r = client.get("/campagne/9")
    assert "Épreuves :" in r.text and "<strong>Réseaux</strong>" in r.text and "08 h 00" in r.text
    assert "Courage !" in r.text and "1</strong>/2 tâches" in r.text and 'id="aujourdhui"' in r.text
    assert 'href="/revision/5"' in r.text and "Génération en cours · 1/2" in r.text and 'data-vivant="recharger"' in r.text
    assert "/campagne/9/pdf" in r.text
    vu = []
    monkeypatch.setattr(db, "basculer_tache", lambda i, cle, fait=None: vu.append(cle) or True)
    r = client.post("/campagne/9/tache", data={"cle": f"{jour}:1"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and vu == [f"{jour}:1"] and '"fait": true' in r.headers["HX-Trigger"]
    assert client.post("/campagne/9/tache", data={"cle": "x"}).status_code == 400
    monkeypatch.setattr(db, "revision", lambda i: {**REV, "id": i, "matiere": "Réseaux"} if i == 5 else None)
    pdf = client.get("/campagne/9/pdf")
    assert pdf.content.startswith(b"%PDF-") and "BTS-blanc.pdf" in pdf.headers["content-disposition"]
    monkeypatch.setattr(supprimes, "mettre_de_cote", lambda genre, titre, ids: vu.append(("suppr", ids)) or 1)
    client.post("/campagne/9/supprimer", data={"garder": "true"})
    assert vu[-1] == ("suppr", [("campagnes", 9)])    # programme seul : les supports restent
    client.post("/campagne/9/supprimer")
    assert vu[-1] == ("suppr", [("campagnes", 9), ("revisions", 5), ("revisions", 6)])
    assert client.get("/campagne/1").status_code == 404


def test_bandeau_et_page_etat(client, monkeypatch):
    import datetime as dt
    import json
    maintenant = dt.datetime.now(dt.timezone.utc)
    reprise = (maintenant + dt.timedelta(hours=2)).replace(second=0, microsecond=0)
    client.etat["service"] = json.dumps({
        "vu": maintenant.isoformat(), "demarre": maintenant.isoformat(), "activite": "Analyse de « a.pdf »",
        "claude": {"etat": "limite", "message": "5-hour limit reached", "jusqu_a": reprise.isoformat(),
                   "depuis": maintenant.isoformat()},
        "kdrive": {"etat": "ok"}, "modeles": {}})
    monkeypatch.setattr(db, "file_attente", lambda: {"scans": 12, "revisions": 1, "campagnes": 0, "reclassements": 0})
    monkeypatch.setattr(db, "bilan_ia", lambda h, *a: [{"modele": "sonnet", "appels": 4, "escalades": 1, "minutes": 9,
                                                    "jetons_sortie": 0}])
    monkeypatch.setattr(db, "appels_ia", lambda n, *a: [])
    heure = reprise.astimezone(main.pronote.PARIS)
    page = client.get("/bibliotheque").text
    assert "Limite de ton forfait Claude atteinte" in page and f"{heure:%H} h {heure:%M}" in page
    page = client.get("/etat").text
    assert "Limite d'usage atteinte" in page and "12</strong> fichiers à analyser" in page
    assert "Épreuve blanche" in page and "Opus" in page and "Limite de ton forfait" not in page
    # Onglets de Serveur (État · Ressources · Sauvegardes · Analyses · Erreurs, #200), retour vers Réglages ;
    # le disque est sur Ressources (plus sur État, ni dans Comptes)
    assert 'href="/reglages">Réglages</a> ›' in page
    onglets = page.split('class="onglets-page"')[1].split("</nav>")[0]
    assert all(u in onglets for u in ('"/etat"', '"/etat/ressources"', '"/etat/sauvegardes"', '"/analyses"', '"/etat/erreurs"'))
    assert '"/mise-a-jour"' not in onglets and 'aria-label="Mise à jour' not in onglets   # sa ligne à elle, dans Réglages
    assert 'id="disque"' not in page and 'id="sante"' not in page
    page = client.get("/etat/ressources").text
    assert 'id="disque"' in page and 'hx-post="/etat/nettoyer"' in page

    # Worker muet depuis 10 min : on le dit, avec la commande pour le relancer
    client.etat["service"] = json.dumps({"vu": (maintenant - dt.timedelta(minutes=10)).isoformat(),
                                         "claude": {"etat": "ok"}, "kdrive": {"etat": "ok"}})
    assert "Le worker ne répond plus" in client.get("/bibliotheque").text
    client.etat["service"] = json.dumps({"vu": maintenant.isoformat(), "claude": {"etat": "ok"},
                                         "kdrive": {"etat": "ok"}})
    assert 'class="carte bandeau"' not in client.get("/bibliotheque").text


def test_kdrive_en_panne_page_claire(client, monkeypatch):
    from claunote.kdrive import KDriveIndisponible

    class KD:
        def download(self, *a):
            raise KDriveIndisponible("kDrive répond 503")
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: KD()))
    r = client.get("/doc/1/fichier")
    assert r.status_code == 503 and "kDrive ne répond pas" in r.text


def test_powerpoint_jamais_dans_la_page(client, monkeypatch, tmp_path):
    pptx = {**DOC, "nom": "2025-03-12_vlan.pptx", "variante_kdrive_id": None, "variante_nom": None}
    monkeypatch.setattr(db, "document", lambda i: pptx)
    page = client.get("/doc/1").text
    assert "<iframe" not in page and "Télécharger le PPTX" in page
    # Avec son PDF à côté : l'aperçu montre le PDF
    monkeypatch.setattr(db, "document", lambda i: {**pptx, "variante_kdrive_id": 8, "variante_nom": "2025-03-12_vlan.pdf"})
    page = client.get("/doc/1").text
    assert 'src="/doc/1/fichier?variante=1"' in page and "télécharger le PPTX" in page

    class KD:
        def download(self, fid, dest):
            dest.write_bytes(b"PK")
            return dest
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: KD()))
    r = client.get("/doc/1/fichier")
    assert r.headers["content-disposition"].startswith("attachment")  # téléchargé, pas ouvert dans la page
    r = client.get("/doc/1/fichier?variante=1")
    assert r.headers["content-disposition"].startswith("inline") and r.headers["content-type"] == "application/pdf"


def test_rafraichissement_invisible(client, monkeypatch):
    page = client.get("/bibliotheque").text
    assert 'id="contenu" data-vivant="remplacer" data-empreinte="' in page and "/static/site.js?v=" in page
    assert "X-Rafraichir" in (Path(main.__file__).parent / "static" / "site.js").read_text()
    assert 'id="maj-o-plus"' in page and 'id="maj-bandeau"' in page
    empreinte = page.split('data-empreinte="')[1][:16]
    assert client.get("/bibliotheque").text.split('data-empreinte="')[1][:16] == empreinte  # même contenu, même empreinte
    page = client.get("/deposer").text
    assert 'id="contenu">' in page and "data-vivant" not in page.split('id="contenu"')[1][:5]  # formulaire : jamais touché


def test_bibliotheque_plus_recent_en_haut(client, monkeypatch):
    monkeypatch.setattr(db, "bibliotheque", lambda: [
        {"niveau": "3e", "matiere": "Maths", "type": "Cours", "n": 1},
        {"niveau": "BTS2", "matiere": "CEJM", "type": "Cours", "n": 2},
        {"niveau": "Terminale", "matiere": "Maths", "type": "Cours", "n": 3}])
    page = client.get("/bibliotheque").text
    assert page.index("<h2>BTS2</h2>") < page.index("<strong>Terminale</strong>") < page.index("<strong>3e</strong>")   # années passées repliées


# --- Demander (chat) et matières en double --------------------------------------

@pytest.fixture
def chat(client, monkeypatch):
    """Faux stockage des conversations ; l'IA répond tout de suite (le fil est lancé sans attendre)."""
    convs, msgs = {}, {}

    def creer(titre, niveau=None, matiere=None):
        i = len(convs) + 1
        convs[i] = {"id": i, "titre": titre, "niveau": niveau or None, "matiere": matiere or None, "nb": 0,
                    "maj_le": None}
        return i

    def ajouter(conv_id, role, contenu="", statut="pret", reperes=None, web=None, modele=None, passage=None):
        i = len(msgs) + 1
        msgs[i] = {"id": i, "conversation_id": conv_id, "role": role, "contenu": contenu, "statut": statut,
                   "reperes": reperes or {}, "sources_web": web or [], "modele": modele, "erreur": None}
        return i

    def maj(i, statut, contenu="", reperes=None, web=None, modele=None, erreur=None, role=None, detail=None):
        msgs[i].update(statut=statut, contenu=contenu, reperes=reperes or {}, sources_web=web or [], modele=modele,
                       erreur=erreur, role=role or msgs[i]["role"], detail=detail)

    cherches = []
    monkeypatch.setattr(db, "creer_conversation", creer)
    monkeypatch.setattr(db, "conversation", lambda i: convs.get(i))
    monkeypatch.setattr(db, "conversations", lambda limite=20: list(convs.values()))
    monkeypatch.setattr(db, "ajouter_message", ajouter)
    monkeypatch.setattr(db, "message", lambda i: msgs.get(i))
    monkeypatch.setattr(db, "messages", lambda c: [m for m in msgs.values() if m["conversation_id"] == c])
    monkeypatch.setattr(db, "maj_message", maj)
    passage = {"id": 50, "document_id": 1, "rang": 0, "texte": "Les VLAN segmentent un switch.",
               "extrait": "les **VLAN**", **{k: DOC[k] for k in ("nom", "titre", "niveau", "matiere", "type", "statut")}}
    monkeypatch.setattr(db, "chercher_passages", lambda q, v, niveau=None, matiere=None, limite=8, tags=None:
                        cherches.append((q, niveau, matiere)) or ([passage] if "vlan" in q else []))
    monkeypatch.setattr(db, "cours_pour_question", lambda *a, **k: [])
    monkeypatch.setattr(index, "vecteur_question", lambda q: None)
    monkeypatch.setattr(main.local, "disponible", lambda: "modèle local pas installé")
    monkeypatch.setattr(db, "noter_controle", lambda *a: client.appels.append(("controle",) + a))

    class FilImmediat:
        def __init__(self, target, args, **k):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(threading, "Thread", FilImmediat)
    client.convs, client.msgs, client.cherches = convs, msgs, cherches
    return client


def test_demander_sans_ia(chat):
    r = chat.post("/demander", data={"question": "C'est quoi un VLAN ?", "mode": "local", "portee": "BTS1|Réseaux"},
                  follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/demander/1"
    assert chat.convs[1]["matiere"] == "Réseaux" and chat.cherches == [("est | quoi | un | vlan", "BTS1", "Réseaux")]
    r = chat.get("/demander/1")
    assert r.status_code == 200
    assert "C&#39;est quoi un VLAN ?" in r.text or "C'est quoi un VLAN ?" in r.text
    assert '<a href="/doc/1">[D1]</a>' in r.text and "<strong>VLAN</strong>" in r.text
    assert "Tes documents · sans IA" in r.text and "Demander à l'IA" in r.text


def test_demander_ia_dans_une_conversation(chat, monkeypatch):
    chat.post("/demander", data={"question": "vlan ?", "mode": "local"})
    vu = {}

    def repondre(q, historique, passages, portee="", agenda="", brouillon=None, passage=None):
        vu.update(q=q, historique=[m["contenu"][:6] for m in historique], docs=[p["document_id"] for p in passages],
                  brouillon=brouillon)
        return "Un trunk transporte plusieurs VLAN [D1].", {"D1": 1}, [], "sonnet", None

    monkeypatch.setattr(question, "repondre_ia", repondre)
    r = chat.post("/demander", data={"question": "Et un trunk vlan ?", "mode": "ia", "conversation": 1},
                  headers={"HX-Request": "true"})
    assert r.status_code == 200  # fragment ajouté au fil
    assert "Et un trunk vlan ?" in r.text and "Claude · Sonnet" in r.text and '<a href="/doc/1">[D1]</a>' in r.text
    assert vu["historique"] == ["vlan ?", "Voici "] and vu["docs"] == [1] and vu["brouillon"] is None


def test_demander_repli_sans_ia_si_limite(chat, monkeypatch):
    from claunote.agent import LimiteAtteinte

    def limite(*a, **k):
        raise LimiteAtteinte("usage limit reached")

    monkeypatch.setattr(question, "repondre_ia", limite)
    chat.post("/demander", data={"question": "vlan", "mode": "ia"})
    reponse = chat.msgs[2]
    assert reponse["role"] == "local" and reponse["statut"] == "pret" and "limite de ton forfait" in reponse["contenu"]


def test_demander_ia_en_pause_repond_sans_ia(chat, monkeypatch):
    patcher_site(monkeypatch, "_claude_en_pause", lambda: "limite de ton forfait Claude atteinte")
    monkeypatch.setattr(question, "repondre_ia", lambda *a, **k: pytest.fail("Claude ne doit pas être appelé"))
    chat.post("/demander", data={"question": "vlan", "mode": "ia"})
    assert chat.msgs[2]["role"] == "local"
    assert "L'IA est en pause" in chat.get("/demander/1").text


def test_demander_reponse_en_attente_puis_prete(chat):
    conv = chat.convs[db.creer_conversation("x")]
    i = db.ajouter_message(conv["id"], "ia", statut="en_attente")
    assert 'hx-trigger="every 2s"' in chat.get(f"/demander/message/{i}").text
    db.maj_message(i, "pret", "Réponse prête", modele="haiku")
    r = chat.get(f"/demander/message/{i}")
    assert "every 2s" not in r.text and "Réponse prête" in r.text


def test_demander_a_l_ia_apres_reponse_locale(chat, monkeypatch):
    chat.post("/demander", data={"question": "vlan", "mode": "local"})
    monkeypatch.setattr(question, "repondre_ia", lambda q, h, c, p="", a="", b=None, passage=None: (f"IA : {q}", {}, [], "sonnet", None))
    r = chat.post("/demander/message/2/ia")
    assert "IA : vlan" in r.text and chat.msgs[3]["contenu"] == "vlan"


def test_demander_question_vide(chat):
    assert chat.post("/demander", data={"question": "   "}).status_code == 400


def test_matieres_en_double(client, monkeypatch):
    monkeypatch.setattr(db, "matieres_par_annee", lambda: [
        {"niveau": "BTS1", "matiere": "Maths", "n": 2}, {"niveau": "BTS1", "matiere": "Mathématiques", "n": 9},
        {"niveau": "BTS1", "matiere": "Réseaux", "n": 3}])
    monkeypatch.setattr(db, "organiser", lambda filtres, limite=25, decalage=0: ([], 0))
    assert "1 groupe de matières en double" in client.get("/bibliotheque").text
    assert '/organiser/matieres" class="" >Matières<span class="badge">1</span>' in client.get("/organiser").text
    r = client.get("/organiser/matieres")
    assert r.status_code == 200 and "Évident" in r.text and 'value="Mathématiques"' in r.text


def test_fusionner_matieres(client, monkeypatch):
    fusions = []
    monkeypatch.setattr(db, "fusionner_matieres", lambda n, a, b: fusions.append((n, a, b)) or 2)
    r = client.post("/organiser/matieres/fusionner",
                    data={"niveau": "BTS1", "noms": ["Maths", "Mathématiques"], "nom": " Mathématiques "},
                    follow_redirects=False)
    assert r.status_code == 303 and "Maths+%E2%86%92+Math%C3%A9matiques" in r.headers["location"]
    assert fusions == [("BTS1", ["Maths", "Mathématiques"], "Mathématiques")] and "scan" in client.appels
    assert client.post("/organiser/matieres/fusionner", data={"niveau": "BTS1", "noms": ["Maths"], "nom": "Maths"}
                       ).status_code == 400


def test_matieres_avis_ia(client, monkeypatch):
    monkeypatch.setattr(db, "titres_par_matiere", lambda: {})
    monkeypatch.setattr(main.matieres, "demander_ia", lambda comptes, titres, essai_local=None: [
        {"niveau": "BTS1", "noms": [{"nom": "Réseaux", "n": 3}, {"nom": "SISR", "n": 1}], "nom": "Réseaux",
         "sur": False, "raisons": ["option réseaux"], "source": "ia"}])
    r = client.post("/organiser/matieres/ia")
    assert "Vu par l'IA" in r.text and "option réseaux" in r.text


# --- Analyses : pause, arrêt, mode sans Claude, file ------------------------------------

def test_page_analyses(client, monkeypatch):
    monkeypatch.setattr(db, "file_analyse", lambda: [
        {"kdrive_id": 5, "nom": "tp.pdf", "chemin": "BTS1/tp.pdf", "lot": "BTS1", "taille": 2_000_000,
         "decision": "analyser", "moteur": "local", "essais": 2, "cree_le": None, "doc_id": None},
        {"kdrive_id": 6, "nom": "x.pdf", "chemin": "x.pdf", "lot": "", "taille": 0, "decision": "suspendu",
         "moteur": None, "essais": 0, "cree_le": None, "doc_id": None}])
    monkeypatch.setattr(db, "file_attente", lambda: {"scans": 1, "revisions": 0, "campagnes": 0, "reclassements": 0})
    monkeypatch.setattr(db, "nb_a_relire", lambda: 3)
    client.etat["service"] = '{"vu": "2099-01-01T00:00:00+00:00", "en_cours": ["Analyse de « a.pdf »"], ' \
                             '"local": {"ocr": true, "pret": false, "message": "Ollama n\'est pas installé"}}'
    r = client.get("/analyses")
    assert r.status_code == 200
    assert "1 analyse en cours" in r.text and "Analyse de « a.pdf »" in r.text
    assert "modèle local</span>" in r.text and "2 échecs" in r.text and "en attente</span>" in r.text
    assert "3 documents à relire avec Claude" in r.text and "OCR Tesseract : installé" in r.text
    # Fichier confié à Claude alors que le réglage l'interdit : la file dit pourquoi il n'avance pas
    monkeypatch.setattr(db, "file_analyse", lambda: [
        {"kdrive_id": 5, "nom": "tp.pdf", "chemin": "tp.pdf", "lot": "", "taille": 0, "decision": "analyser",
         "moteur": "claude", "essais": 0, "cree_le": None, "doc_id": None}])
    assert "Claude</span>" in client.get("/analyses").text
    client.etat["analyse_locale"] = "toujours"
    assert "Claude (coupé par le réglage « Local uniquement »)</span>" in client.get("/analyses").text
    assert "85 %</strong>" in r.text and "8 / 8 documents découpés en 30 passages" in r.text


def test_pause_arret_et_reprise(client):
    r = client.post("/analyses/controle", data={"action": "arreter"}, follow_redirects=False)
    assert r.status_code == 303 and client.etat["analyses_pause"] == "oui" and client.etat["analyses_arreter"] == "oui"
    assert '<span class="badge">pause</span>' in client.get("/reglages").text
    client.post("/analyses/controle", data={"action": "reprendre"})
    assert client.etat.get("analyses_pause") is None
    assert client.post("/analyses/controle", data={"action": "autre"}).status_code == 400


def test_reglages_analyse_locale(client):
    client.post("/analyses/reglages", data={"mode": "toujours"})
    assert client.etat["analyse_locale"] == "toujours" and client.etat["relire_avec_claude"] == "non"
    client.post("/analyses/reglages", data={"mode": "auto", "relire": "1"})
    assert client.etat["relire_avec_claude"] == "oui"
    assert client.post("/analyses/reglages", data={"mode": "n'importe"}).status_code == 400


def test_actions_de_masse_sur_la_file(client, monkeypatch):
    faits = []
    monkeypatch.setattr(db, "file_choisir", lambda ids, action: faits.append((ids, action)) or len(ids))
    r = client.post("/analyses/file", data={"ids": [5, 6], "action": "local"}, follow_redirects=False)
    assert faits == [([5, 6], "local")] and "2+fichiers" in r.headers["location"] and "scan" in client.appels
    assert client.post("/analyses/file", data={"action": "local"}).status_code == 400
    assert client.post("/analyses/file", data={"ids": [5], "action": "rien"}).status_code == 400


def _local_pret(monkeypatch, reponse, confiance=0.9, aide=False):
    monkeypatch.setattr(main.local, "disponible", lambda: None)
    monkeypatch.setattr(question, "repondre_local", lambda q, h, p, a="", portee="", passage=None: {
        "reponse": reponse, "confiance": confiance, "aide": aide, "demande": "", "reperes": {"D1": 1}})


def test_demander_local_d_abord_sur_de_lui(chat, monkeypatch):
    _local_pret(monkeypatch, "Un VLAN segmente un switch [D1].")
    monkeypatch.setattr(random, "random", lambda: 0.99)  # pas de contrôle par échantillon
    monkeypatch.setattr(question, "repondre_ia", lambda *a, **k: pytest.fail("Claude ne doit pas être appelé"))
    chat.post("/demander", data={"question": "vlan", "mode": "ia"})
    m = chat.msgs[2]
    assert m["modele"] == "local" and m["contenu"] == "Un VLAN segmente un switch [D1]." and "90%" in m["detail"]
    assert "Modèle local · confiance 90%" in chat.get("/demander/1").text


def test_demander_local_doute_claude_verifie(chat, monkeypatch):
    _local_pret(monkeypatch, "Peut-être 802.11 ?", confiance=0.4, aide=True)
    vu = {}

    def repondre_ia(q, h, p, portee="", agenda="", brouillon=None, passage=None):
        vu["brouillon"] = brouillon
        return "C'est 802.1Q [D1].", {"D1": 1}, [], "sonnet", False

    monkeypatch.setattr(question, "repondre_ia", repondre_ia)
    chat.post("/demander", data={"question": "vlan norme", "mode": "ia"})
    m = chat.msgs[2]
    assert vu["brouillon"]["reponse"] == "Peut-être 802.11 ?" and m["contenu"] == "C'est 802.1Q [D1]."
    assert m["detail"] == "Brouillon du modèle local, corrigé et complété par Claude"
    assert ("controle", "question", False, "vlan norme") in chat.appels


def test_demander_claude_en_pause_le_local_repond(chat, monkeypatch):
    patcher_site(monkeypatch, "_claude_en_pause", lambda: "limite de ton forfait Claude atteinte")
    _local_pret(monkeypatch, "Je crois que oui.", confiance=0.5, aide=True)
    monkeypatch.setattr(question, "repondre_ia", lambda *a, **k: pytest.fail("Claude ne doit pas être appelé"))
    chat.post("/demander", data={"question": "vlan", "mode": "ia"})
    m = chat.msgs[2]
    assert m["role"] == "ia" and m["modele"] == "local" and "n'est pas sûr de lui" in m["contenu"]


def test_demander_reglage_claude_d_abord(chat, monkeypatch):
    _local_pret(monkeypatch, "réponse locale")
    monkeypatch.setattr(main.local, "reglages", lambda: {"mode": "auto", "relire": True, "pause": False})
    monkeypatch.setattr(question, "repondre_local", lambda *a, **k: pytest.fail("pas de modèle local"))
    monkeypatch.setattr(question, "repondre_ia", lambda *a, **k: ("Claude", {}, [], "sonnet", None))
    chat.post("/demander", data={"question": "vlan", "mode": "ia"})
    assert chat.msgs[2]["contenu"] == "Claude"


def test_date_de_synchro_lisible():
    import datetime as dt
    maintenant = dt.datetime.now(main.pronote.PARIS)
    assert main.quand(maintenant.replace(hour=11, minute=5).isoformat(timespec="minutes")) == "aujourd'hui à 11 h 05"
    assert main.quand("2026-10-19T08:30+02:00") == "lun. 19/10 à 08 h 30"
    assert main.quand(None) == "" and main.quand("pas une date") == "pas une date"


def test_matieres_laisser_tel_quel(client, monkeypatch):
    gardes, oublis = [], []
    monkeypatch.setattr(db, "garder_distinctes", lambda niveau, noms: gardes.append((niveau, sorted(noms))) or 1)
    monkeypatch.setattr(db, "oublier_distinctes", lambda: oublis.append(1) or 2)
    r = client.post("/organiser/matieres/garder", data={"niveau": "BTS1", "tous": ["Maths", "Mathématiques"],
                                                        "noms": ["Maths"]}, follow_redirects=False)
    assert r.status_code == 303 and gardes == [("BTS1", ["Maths", "Mathématiques"])] and "restent+s%C3%A9par%C3%A9es" in r.headers["location"]
    assert client.post("/organiser/matieres/garder", data={"niveau": "BTS1", "tous": ["Maths"]}).status_code == 400
    r = client.post("/organiser/matieres/reproposer", follow_redirects=False)
    assert oublis == [1] and "2+choix" in r.headers["location"]


def test_matieres_page_propose_laisser_tel_quel(client, monkeypatch):
    monkeypatch.setattr(db, "matieres_par_annee", lambda: [
        {"niveau": "BTS1", "matiere": "Maths", "n": 2}, {"niveau": "BTS1", "matiere": "Mathématiques", "n": 9}])
    monkeypatch.setattr(db, "matieres_distinctes", lambda: {"BTS2": {frozenset(("A", "B"))}})
    r = client.get("/organiser/matieres")
    assert 'formaction="/organiser/matieres/garder"' in r.text and "Laisser tel quel" in r.text
    assert '<input type="hidden" name="tous" value="Maths">' in r.text and "1 paire de matières laissée telle quelle" in r.text
    monkeypatch.setattr(db, "matieres_distinctes", lambda: {"BTS1": {frozenset(("Maths", "Mathématiques"))}})
    r = client.get("/organiser/matieres")
    assert 'formaction="/organiser/matieres/garder"' not in r.text and "Aucun doublon évident" in r.text


def test_supprimer_sans_attendre_kdrive(client, monkeypatch):
    corbeille = []
    monkeypatch.setattr(db, "mettre_a_la_corbeille", corbeille.extend)
    monkeypatch.setattr(db, "supprimer", lambda i: client.appels.append(("supprimer", i)))
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: (_ for _ in ()).throw(AssertionError("kDrive"))))
    r = client.post("/doc/1/supprimer", follow_redirects=False)
    assert r.status_code == 303 and corbeille == [77, 78] and client.appels[-2:] == [("supprimer", 1), "scan"]


def test_reponse_locale_gardee_si_claude_ne_peut_pas_verifier(client, monkeypatch):
    """Contrôle par Claude impossible (panne, limite) : la réponse du modèle local reste, marquée non vérifiée."""
    from claunote import agent, question
    ecrit = []
    monkeypatch.setattr(pages_reviser, "_passages", lambda q, conv, n=10: [])
    monkeypatch.setattr(pages_reviser, "_agenda_texte", lambda: "")
    monkeypatch.setattr(pages_reviser, "_local_libre", lambda: None)
    patcher_site(monkeypatch, "_claude_en_pause", lambda: None)
    monkeypatch.setattr(main.local, "reglages", lambda: {"mode": "local"})
    monkeypatch.setattr(main.local, "CONTROLE", 1.0)                       # contrôle à chaque fois
    monkeypatch.setattr(question, "repondre_local", lambda *a: {"reponse": "Un VLAN segmente.", "reperes": {},
                                                                "confiance": 0.9, "aide": False})
    monkeypatch.setattr(question, "repondre_ia", lambda *a: (_ for _ in ()).throw(agent.ClaudeIndisponible("panne")))
    monkeypatch.setattr(db, "maj_message", lambda *a, **k: ecrit.append((a, k)))
    pages_reviser._repondre_ia(9, "C'est quoi un VLAN ?", {"niveau": None, "matiere": None}, [])
    (msg_id, statut, contenu, *_), k = ecrit[-1]
    assert statut == "pret" and "non vérifiée par Claude" in contenu and "Un VLAN segmente." in contenu
    assert k["modele"] == "local" and "non vérifié" in k["detail"]


def test_eteindre_et_rallumer_les_modeles_locaux(client, monkeypatch, tmp_path):
    from claunote import local, maj
    monkeypatch.setattr(maj, "DOSSIER", tmp_path)   # service maj absent : la commande à lancer est donnée
    client.etat["analyse_locale"] = "local"
    r = client.post("/analyses/locaux", data={"action": "eteindre"}, follow_redirects=False)
    assert r.status_code == 303 and client.etat["modeles_locaux"] == "eteints" and "scan" in client.appels
    assert "docker+compose+stop+ollama+lecture" in r.headers["location"] and (tmp_path / "locaux_eteints").exists()
    r = local.reglages()
    assert (r["mode"], r["choisi"], r["eteints"]) == ("jamais", "local", True)
    page = client.get("/analyses").text
    assert "Modèles locaux éteints" in page and "Rallumer les modèles locaux" in page
    assert 'value="local" checked' in page   # le réglage choisi est gardé pour le rallumage
    client.post("/analyses/locaux", data={"action": "allumer"})
    assert client.etat.get("modeles_locaux") is None and local.reglages()["mode"] == "local"
    assert (tmp_path / "locaux_allumer").exists() and not (tmp_path / "locaux_eteints").exists()
    assert "Éteindre les modèles locaux" in client.get("/analyses").text
    assert client.post("/analyses/locaux", data={"action": "autre"}).status_code == 400


def test_revision_complement_hors_cours(client, monkeypatch):
    vu = {}
    monkeypatch.setattr(db, "creer_revision", lambda *a, **k: vu.update(k) or 5)
    client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux", "sujet": "VLAN"},
                follow_redirects=False)
    assert vu["strict"] is False  # par défaut : l'IA complète ce que les cours ne couvrent pas
    client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux", "sujet": "VLAN", "strict": "1"},
                follow_redirects=False)
    assert vu["strict"] is True
    assert 'name="strict"' in client.get("/reviser/nouvelle").text
    base = {"id": 5, "genre": "fiche", "sujet": "Suites", "date_eval": None, "erreur": None, "reperes": {"D1": 1},
            "statut": "pret", "contenu": "## Suites [IA]\n> **Hors de tes cours** : pas encore vu.\n\nUn VLAN [D1]."}
    quiz = {**base, "id": 7, "genre": "quiz", "contenu": '[{"question": "Q?", "choix": ["a", "b"], '
            '"reponse": 1, "explication": "car", "source": "IA"}]'}
    monkeypatch.setattr(db, "revision", lambda i: {5: base, 7: quiz, 8: {**base, "id": 8, "contenu": "Un VLAN [D1]."}}[i])
    r = client.get("/revision/5")
    assert 'class="ajout-ia"' in r.text and "Complété hors de tes cours" in r.text
    assert 'class="encadre e-ia"' in r.text and "[IA]" not in r.text
    assert "Complété hors de tes cours" in client.get("/revision/7").text
    assert "Complété hors de tes cours" not in client.get("/revision/8").text


def test_revision_cite_une_autre_matiere(client, monkeypatch):
    """Un cours d'une autre matière lu avant le web : badge en haut, matière dans les sources."""
    rev = {"id": 5, "genre": "fiche", "sujet": "Binaire", "date_eval": None, "erreur": None, "statut": "pret",
           "doc_ids": [1], "matiere": "Réseau", "reperes": {"D1": 1, "D2": 2, "D3": 3},
           "contenu": "Masque [D1], vu en Maths [D2]."}
    monkeypatch.setattr(db, "revision", lambda i: rev)
    monkeypatch.setattr(db, "documents", lambda ids: [
        {"id": i, "titre": f"Cours {i}", "nom": "x.pdf", "type": "cours", "matiere": m, "transcription": "t"}
        for i, m in ((1, "Réseau"), (2, "Maths"), (3, "Anglais")) if i in ids])
    r = client.get("/revision/5")
    assert "Aussi vu en Maths" in r.text and "Anglais" not in r.text.split("Aussi vu en")[1].split("<")[0]
    assert "autre matière : Maths" in r.text and "autre matière : Anglais" not in r.text   # D3 fourni mais pas cité
    rev["contenu"] = "Masque [D1]."
    assert "Aussi vu en" not in client.get("/revision/5").text


def test_reviser_en_une_phrase(client, monkeypatch):
    """Une phrase → ce qui a été compris (avec une question si la matière manque) → révision ou campagne."""
    monkeypatch.setattr(db, "niveaux_matieres_comptes", lambda: [
        {"niveau": "BTS1", "matiere": "Réseaux", "n": 3}, {"niveau": "BTS2", "matiere": "Réseaux", "n": 2},
        {"niveau": "BTS2", "matiere": "CEJM", "n": 4}])
    monkeypatch.setattr(db, "recherche", lambda q, *a, **k: [])
    assert "Dis-moi ce que tu veux réviser" in client.get("/reviser").text
    r = client.post("/reviser/demande", data={"texte": "une fiche de réseaux sur les vlan"})
    assert "Voilà ce que j&#39;ai compris" in r.text or "Voilà ce que j'ai compris" in r.text
    assert "Fiche en Réseaux (BTS2) sur « vlan »" in r.text and 'value="BTS2|Réseaux" checked' in r.text
    assert 'name="genres" value="fiche" checked' in r.text and 'name="sujet" value="vlan"' in r.text
    # Appel par la page (htmx) : seulement le bloc, sans l'en-tête du site
    bloc = client.post("/reviser/demande", data={"texte": "quiz"}, headers={"HX-Request": "true"}).text
    assert "<header>" not in bloc and "C'est pour quelle matière ?" in bloc and 'value="BTS2|CEJM"' in bloc
    assert client.post("/reviser/demande", data={"texte": " "}, follow_redirects=False).headers["location"] == "/reviser"

    appels = []
    monkeypatch.setattr(db, "choisir_documents", lambda n, m, q="": [1] if n == "BTS2" else [2])
    monkeypatch.setattr(db, "creer_revision", lambda *a, **k: appels.append((a, k)) or len(appels))
    monkeypatch.setattr(db, "creer_campagne", lambda *a: appels.append(("campagne", a)) or 9)
    base = {"texte": "une fiche de réseaux sur les vlan", "sujet": "vlan", "date_eval": ""}
    r = client.post("/reviser/lancer", data={**base, "genres": ["fiche"], "matieres": ["BTS2|Réseaux"]}, follow_redirects=False)
    assert r.headers["location"] == "/revision/1"
    (genre, libelle, ids, date), options = appels[0]
    assert (genre, libelle, ids, date) == ("fiche", "Réseaux : vlan", [1], None)
    assert "une fiche de réseaux sur les vlan" in options["consigne"] and options["strict"] is False
    # Deux supports, la même matière sur deux années : deux révisions sur tous ses cours
    appels.clear()
    r = client.post("/reviser/lancer", data={**base, "genres": ["fiche", "quiz"], "matieres": ["BTS1|Réseaux", "BTS2|Réseaux"]},
                    follow_redirects=False)
    assert r.headers["location"] == "/reviser#deja" and [a[0][0] for a in appels] == ["fiche", "quiz"]
    assert appels[0][0][2] == [1, 2] and "plusieurs années (BTS1, BTS2)" in appels[0][1]["consigne"]
    # Plusieurs matières : une campagne
    appels.clear()
    r = client.post("/reviser/lancer", data={**base, "sujet": "", "titre": "BTS blanc", "genres": ["fiche"],
                                             "matieres": ["BTS2|Réseaux", "BTS2|CEJM"]}, follow_redirects=False)
    assert r.headers["location"] == "/campagne/9" and appels[0][0] == "campagne" and appels[0][1][0] == "BTS blanc"
    assert [a[0][1] for a in appels[1:]] == ["Réseaux", "CEJM"]
    assert client.post("/reviser/lancer", data={**base, "genres": [], "matieres": ["BTS2|CEJM"]}).status_code == 400
    assert client.post("/reviser/lancer", data={**base, "genres": ["plan"], "matieres": ["BTS2|CEJM"]}).status_code == 400


def test_modifier_une_fiche_par_une_demande(client, monkeypatch):
    """« Ajoute un exemple… » : la demande part en file, la fiche actuelle reste lisible, l'historique est gardé."""
    fiche = {"id": 5, "genre": "fiche", "sujet": "Suites", "date_eval": None, "erreur": None, "reperes": {"D1": 1},
             "statut": "pret", "contenu": "## 1. SUITES\n- **q** = raison [D1]", "retouche": None, "retouches": []}
    quiz = {**fiche, "id": 7, "genre": "quiz", "contenu": "[]"}
    revs = {5: fiche, 7: quiz}
    vu = []
    monkeypatch.setattr(db, "revision", lambda i: revs.get(i))
    monkeypatch.setattr(db, "demander_retouche", lambda i, d: vu.append((i, d)) or True)
    monkeypatch.setattr(db, "finir_retouche", lambda i, *a, **k: vu.append(("annule", i)))
    page = client.get("/revision/5").text
    assert 'action="/revision/5/modifier"' in page and 'href="#modifier"' in page
    r = client.post("/revision/5/modifier", data={"demande": "  ajoute un exemple chiffré "}, follow_redirects=False)
    assert r.status_code == 303 and vu == [(5, "ajoute un exemple chiffré")] and "scan" in client.appels
    client.post("/revision/5/modifier", data={"demande": "   "})
    assert len(vu) == 1   # demande vide : rien
    assert client.post("/revision/7/modifier", data={"demande": "x"}).status_code == 400   # pas un quiz
    assert client.post("/revision/9/modifier", data={"demande": "x"}).status_code == 404
    # Modification en cours : bandeau, ancienne version affichée, pas de formulaire
    revs[5] = {**fiche, "statut": "en_attente", "retouche": "ajoute un exemple chiffré"}
    page = client.get("/revision/5").text
    assert "Claunote modifie ta fiche" in page and "raison" in page and 'action="/revision/5/modifier"' not in page
    client.post("/revision/5/annuler-modification")
    assert vu[-1] == ("annule", 5)
    # Ratée : l'erreur est dite, la version d'avant reste ; l'historique apparaît
    revs[5] = {**fiche, "erreur": "La modification n'a pas marché : x", "retouches": [{"demande": "plus court"}]}
    page = client.get("/revision/5").text
    assert "La modification n&#39;a pas marché" in page and "raison" in page and "plus court" in page


def test_renommer_une_revision(client, monkeypatch):
    fiche = {"id": 5, "genre": "fiche", "sujet": "Maths : existe parce que…", "date_eval": None, "erreur": None,
             "reperes": {}, "statut": "pret", "contenu": "## 1. SUITES", "retouche": None, "retouches": []}
    vu = []
    monkeypatch.setattr(db, "revision", lambda i: fiche if i == 5 else None)
    monkeypatch.setattr(db, "renommer_revision", lambda i, s: vu.append((i, s)))
    assert 'action="/revision/5/renommer"' in client.get("/revision/5").text
    r = client.post("/revision/5/renommer", data={"sujet": "  Maths :   matrices et Boole "}, follow_redirects=False)
    assert r.status_code == 303 and vu == [(5, "Maths : matrices et Boole")]
    client.post("/revision/5/renommer", data={"sujet": "  "})
    assert len(vu) == 1
    assert client.post("/revision/9/renommer", data={"sujet": "x"}).status_code == 404



# --- Formation par année, réorganisation des matières -------------------------------------

REF_SISR = {"formation": "BTS SIO option SISR", "source": "https://exemple.fr/ref", "resume": "Réseaux et systèmes.",
            "matieres": [{"nom": "Mathématiques", "officiel": "Mathématiques pour l'informatique", "description": "",
                          "contenus": ["Logique"], "epreuve": "E2"},
                         {"nom": "Réseaux", "officiel": "Réseaux", "description": "", "contenus": [], "epreuve": ""}],
            "correspondances": [{"actuelle": "SISR", "cible": "Réseaux", "raison": "option réseaux"}]}


def test_page_matieres_par_annee(client, monkeypatch):
    monkeypatch.setattr(db, "matieres_par_annee", lambda: [
        {"niveau": "BTS1", "matiere": "Maths", "n": 2}, {"niveau": "BTS1", "matiere": "SISR", "n": 4},
        {"niveau": "BTS1", "matiere": "Réseaux", "n": 3}, {"niveau": "Terminale", "matiere": "SES", "n": 1}])
    monkeypatch.setattr(db, "formations", lambda: [
        {"niveau": "BTS1", "nom": "BTS SIO SISR", "statut": "pret", "referentiel": REF_SISR, "erreur": None},
        {"niveau": "BTS2", "nom": "BTS SIO SISR", "statut": "en_cours", "referentiel": None, "erreur": None}])
    monkeypatch.setattr(db, "matieres_regles", lambda: {("BTS1", "Archi"): "Réseaux"})
    r = client.get("/organiser/matieres")
    assert r.status_code == 200
    t = r.text
    assert 'id="annee-BTS1"' in t and 'id="annee-BTS2"' in t and 'id="annee-Terminale"' in t
    assert "Référentiel prêt" in t and "Référentiel en recherche" in t and "texte officiel" in t
    assert "<option selected>Réseaux</option>" in t and "option réseaux" in t     # SISR → Réseaux proposé
    assert "<option selected>Mathématiques</option>" in t                         # Maths → Mathématiques
    assert "« Archi » → <strong>Réseaux</strong>" in t
    assert 'data-vivant="remplacer"' in t                                          # se met à jour pendant la recherche


def test_definir_formation(client, monkeypatch):
    vu = []
    monkeypatch.setattr(db, "definir_formation", lambda n, nom: vu.append((n, nom)))
    r = client.post("/organiser/formation", data={"niveau": "BTS1", "nom": "  BTS SIO   option SISR "},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#annee-BTS1")
    assert vu == [("BTS1", "BTS SIO option SISR")] and "scan" in client.appels
    assert client.post("/organiser/formation", data={"niveau": "CM2", "nom": "x"}).status_code == 400


def test_reorganiser_matieres(client, monkeypatch):
    fusions = []
    monkeypatch.setattr(db, "fusionner_matieres", lambda n, a, b: fusions.append((n, a, b)) or len(a))
    r = client.post("/organiser/reorganiser", data={
        "niveau": "BTS1", "ancienne": ["Maths", "SISR", "Archi", "Anglais", "Bureautique"],
        "cible": ["Mathématiques", "Réseaux", "Réseaux", main.GARDER, main.AUTRE],
        "autre": ["", "", "", "", "  Outils  numériques "]}, follow_redirects=False)
    assert r.status_code == 303
    assert fusions == [("BTS1", ["Maths"], "Mathématiques"), ("BTS1", ["SISR", "Archi"], "Réseaux"),
                       ("BTS1", ["Bureautique"], "Outils numériques")]
    assert "4+documents" in r.headers["location"] and "scan" in client.appels
    r = client.post("/organiser/reorganiser", data={"niveau": "BTS1", "ancienne": ["Maths"], "cible": [main.GARDER],
                                                    "autre": [""]}, follow_redirects=False)
    assert "rien+%C3%A0+changer" in r.headers["location"]
    assert client.post("/organiser/reorganiser", data={"niveau": "BTS1", "ancienne": ["a", "b"], "cible": ["c"],
                                                       "autre": [""]}).status_code == 400


def test_supprimer_regle(client, monkeypatch):
    vu = []
    monkeypatch.setattr(db, "supprimer_regle", lambda n, s: vu.append((n, s)) or 1)
    r = client.post("/organiser/regles/supprimer", data={"niveau": "BTS1", "source": "Archi"}, follow_redirects=False)
    assert r.status_code == 303 and vu == [("BTS1", "Archi")]


def test_deposer_avec_matiere(client, monkeypatch):
    faits = []

    class FauxKD:
        def ensure_path(self, parent, parts):
            faits.append(parts)
            return 900

        def upload(self, dir_id, nom, contenu, conflict="version"):
            return {"id": 1}

    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: FauxKD()))
    monkeypatch.setattr(db, "formations", lambda: [{"niveau": "BTS1", "nom": "x", "statut": "pret", "referentiel": REF_SISR}])
    page = client.get("/deposer").text
    assert '<option data-niveau="BTS1" hidden>Mathématiques</option>' in page
    client.post("/deposer?paquet=1", data={"niveau": "BTS1", "matiere": "Réseaux/../x"},
                files=[("fichiers", ("tp.pdf", b"%PDF-1", "application/pdf"))])
    assert faits == [["BTS1", "Réseaux .. x"]]
    faits.clear()
    client.post("/deposer?paquet=1", data={"niveau": "", "matiere": "Réseaux"},
                files=[("fichiers", ("tp.pdf", b"%PDF-1", "application/pdf"))])
    assert faits == [[]]   # sans année, la matière n'est pas gardée


def test_archives(client, monkeypatch):
    import datetime as dt
    appels = []
    monkeypatch.setattr(db, "candidats_archivage", lambda: ([{
        "id": 4, "genre": "cartes", "sujet": "Ports TCP", "matiere": "Réseaux", "statut": "pret", "date_eval": None,
        "cree_le": dt.datetime(2026, 1, 5, tzinfo=dt.timezone.utc), "ouverte_le": None, "fait_le": None,
        "garder_jusqu_au": None, "nb_cartes": 12, "cartes_dues": 12, "derniere_revue": None,
        "evaluation_a_venir": False}], []))
    monkeypatch.setattr(db, "archiver", lambda r=(), k=(): appels.append(("archiver", r, k)))
    monkeypatch.setattr(db, "garder", lambda r=(), k=(), j=60: appels.append(("garder", r, k)))
    monkeypatch.setattr(db, "restaurer", lambda r=(), k=(), j=60: appels.append(("restaurer", r, k)))
    monkeypatch.setattr(db, "supprimer_archives", lambda r=(), k=(): appels.append(("supprimer", r, k)))
    page = client.get("/archives")
    assert page.status_code == 200 and "Ports TCP" in page.text and "Jamais commencé" in page.text
    assert "1 support ne sert plus" in client.get("/reviser").text      # proposé sur Réviser
    r = client.post("/archives/archiver", data={"cle": ["revision:4", "campagne:2"], "retour": "/reviser"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reviser"
    client.post("/archives/garder", data={"cle": "revision:4", "retour": "//ailleurs.example"}, follow_redirects=False)
    client.post("/archives/restaurer", data={"cle": "campagne:2"}, follow_redirects=False)
    assert appels == [("archiver", [4], [2]), ("garder", [4], []), ("restaurer", [], [2])]
    assert client.post("/archives/inconnu", data={}).status_code == 404


def test_agenda_se_reconnecter(agenda):
    """Connexion expirée : le site le dit et propose le QR code ; connecté : « Se reconnecter » reste à portée."""
    FauxPronote.etat_ = {"connecte": False, "expire": True}
    page = agenda.get("/agenda").text
    assert "Pronote s&#39;est déconnecté" in page or "Pronote s'est déconnecté" in page
    assert 'id="form-qr"' in page and "EduConnect" in page and 'getElementById("image-qr")' in page
    FauxPronote.etat_ = {"connecte": True, "nom": "MARTIN Camille"}
    page = agenda.get("/agenda").text
    assert "Se reconnecter à Pronote" in page and page.count('id="form-qr"') == 1 and 'getElementById("image-qr")' in page
    r = agenda.post("/agenda/connexion-qr", data={"qr": '{"url": "https://x"}', "pin": "1234"})
    assert r.status_code == 200 and ("qr", '{"url": "https://x"}', "1234") in FauxPronote.appels


def test_pronote_deconnecte_previent_une_fois(monkeypatch):
    from claunote import notifications as nt
    envoyes = {}
    monkeypatch.setattr(db, "notifier_compte", lambda i, cle, *a, **k: envoyes.setdefault(cle, (i, a)))
    nt.pronote_deconnecte(1)
    nt.pronote_deconnecte(1)
    nt.pronote_deconnecte(4)
    assert len(envoyes) == 2 and {v[0] for v in envoyes.values()} == {None, 4}
    assert all(v[1][2] == "/agenda#reconnexion" for v in envoyes.values())


def test_kdrive_seul_cours_et_pieces_lus_par_le_cache(client, monkeypatch, tmp_path):
    """« kDrive seul » : un cours déjà ouvert est relu sur la VM ; une pièce rangée sur kDrive s'affiche toujours."""
    from tests.test_kdrive_seul import FauxKDrive
    for k, v in {"STOCKAGE": "kdrive", "KDRIVE_TOKEN": "t", "KDRIVE_ID": "1", "KDRIVE_ETUDES_ID": "1",
                 "KDRIVE_INBOX_ID": "2", "CACHE_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    kd = FauxKDrive()
    cours = kd.upload(1, "cours.pdf", b"%PDF cours")["id"]
    piece = kd.upload(1, "3-edt.png", b"\x89PNG")["id"]
    monkeypatch.setattr(main.KDrive, "from_env", classmethod(lambda cls: kd))
    monkeypatch.setattr(main.KDrive, "distant", classmethod(lambda cls: kd))
    monkeypatch.setattr(db, "document", lambda i: {**DOC, "kdrive_id": cours, "nom": "cours.pdf"})
    for _ in range(2):
        r = client.get("/doc/1/fichier")
        assert r.status_code == 200 and r.content == b"%PDF cours"
    assert kd.telechargements == 1 and (tmp_path / "kdrive").is_dir()
    monkeypatch.setattr(db, "piece_jointe", lambda i: {"id": 3, "nom": "edt.png", "contenu": None, "taille": 4,
                                                       "kdrive_id": piece} if i == 3 else None)
    r = client.get("/piece/3")
    assert r.status_code == 200 and r.content == b"\x89PNG" and r.headers["content-type"] == "image/png"


def test_agenda_pronote_bloque_et_lien_ical(agenda, monkeypatch):
    import json
    from datetime import datetime, timedelta
    from claunote import ical, pronote
    FauxPronote.etat_ = {"connecte": True, "nom": "MARTIN Camille", "classe": "BTS SIO 2"}
    valeurs = {"pronote_synchro": "2026-10-23T14:00"}
    monkeypatch.setattr(db, "etat_valeur", lambda k: valeurs.get(k))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: valeurs.pop(k, None) if v is None else valeurs.update({k: v}))
    r = agenda.get("/agenda")
    assert "Calendrier de secours (iCal)" in r.text and "pour le moment" not in r.text
    jusqu = datetime.now(pronote.PARIS) + timedelta(hours=2)
    valeurs["pronote_pause"] = json.dumps({"jusqu": jusqu.isoformat(), "niveau": 1, "bloque": True})
    r = agenda.get("/agenda")
    assert "Pronote bloque Claunote pour le moment" in r.text and jusqu.strftime("%H:%M") in r.text
    assert "Ajoute le lien iCal de Pronote" in r.text and "disabled" in r.text
    # 3 échecs de suite de CE compte : ni l'adresse IP de la maison, ni les autres comptes
    valeurs["pronote_pause"] = json.dumps({"jusqu": jusqu.isoformat(), "niveau": 1, "bloque": False})
    r = agenda.get("/agenda")
    assert "Pronote répond mal pour le moment" in r.text and "adresse IP" not in r.text and "tous les comptes" not in r.text
    # Lien collé : vérifié, gardé, et lu tout de suite puisque Pronote est en pause
    from tests.test_ical import ICS
    monkeypatch.setattr(ical, "telecharger", lambda url, client=None: ICS)
    lus = []
    monkeypatch.setattr(ical, "synchroniser", lambda compte_id=None: lus.append(1) or 2)
    r = agenda.post("/agenda/ical", data={"lien": "webcal://l.index-education.net/pronote/ical/x.ics?icalsecurise=S"})
    assert "Lien iCal enregistré" in r.text and lus == [1]
    assert valeurs["pronote_ical"] == "https://l.index-education.net/pronote/ical/x.ics?icalsecurise=S"
    assert "l.index-education.net/pronote/ical/x.ics?…" in r.text and "icalsecurise=S" not in r.text
    assert "l'emploi du temps vient du lien iCal" in r.text
    r = agenda.post("/agenda/ical", data={"lien": "http://pas-https"})
    assert "commence par https://" in r.text
    r = agenda.post("/agenda/ical", data={"retirer": "1"})
    assert "Lien iCal retiré" in r.text and "pronote_ical" not in valeurs


def test_agenda_sans_pronote_mais_avec_lien_ical(agenda, monkeypatch):
    import json
    from datetime import datetime, timedelta
    from claunote import pronote
    demain = (datetime.now(pronote.PARIS) + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    edt = {"du": (demain - timedelta(days=1)).isoformat(), "au": (demain + timedelta(days=20)).isoformat(),
           "creneaux": [{"debut": demain.isoformat(), "fin": (demain + timedelta(hours=2)).isoformat(),
                         "matiere": "SISR - RESEAUX", "dispense": False, "genre": "lesson", "salle": "B12", "prof": ""}]}
    valeurs = {"pronote_ical": "https://l.fr/x.ics", "pronote_edt": json.dumps(edt)}
    monkeypatch.setattr(db, "etat_valeur", lambda k: valeurs.get(k))
    r = agenda.get("/agenda")
    assert "Connecter Pronote" in r.text and "Emploi du temps" in r.text and "B12" in r.text
    # Vacances : emploi du temps connu, mais vide sur 2 semaines
    valeurs["pronote_edt"] = json.dumps({**edt, "creneaux": []})
    assert "Pas de cours dans les deux semaines qui viennent." in agenda.get("/agenda").text
    del valeurs["pronote_edt"]
    assert "arrive à la prochaine synchronisation" in agenda.get("/agenda").text


def test_logo_anime_pendant_une_creation(client, monkeypatch):
    """Une création IA de CE compte en cours : anneau qui tourne à la place du papillon, sur toutes les pages,
    avec ce qui est en cours pour l'info-bulle (survol / appui long) et le lecteur d'écran."""
    r = client.get("/reviser")
    assert 'data-etat=""' in r.text and 'class="anneau"' in r.text and 'id="bulle-logo"' in r.text   # rien en cours
    assert "cocon" not in r.text                                        # l'ancien cocon a disparu
    vus = []
    monkeypatch.setattr(db, "generations", lambda compte_id, suivies=(): vus.append((compte_id, list(suivies)))
                        or {"actives": ["r5"], "finies": [], "quoi": {"r5": "Création de la fiche « <b>VLAN</b> »"}})
    for page in ("/reviser", "/bibliotheque", "/agenda"):
        r = client.get(page)
        assert r.status_code == 200 and 'data-etat="genere"' in r.text and 'data-actives="r5"' in r.text
        assert "Création de la fiche « &lt;b&gt;VLAN&lt;/b&gt; »…" in r.text     # lecteur d'écran, échappé
        assert "<b>VLAN</b>" not in r.text and "\\u003cb\\u003eVLAN" in r.text  # data-quoi : JSON échappé
    monkeypatch.setattr(db, "generations", lambda compte_id, suivies=(): vus.append((compte_id, list(suivies)))
                        or {"actives": [], "finies": ["r5"]})
    r = client.get("/generations?suivies=r5,c2")
    assert r.json() == {"actives": [], "finies": ["r5"]} and r.headers["cache-control"] == "no-store"
    assert vus[-1] == (1, ["r5", "c2"])                                 # toujours le compte connecté


def test_generations_sans_connexion(anonyme):
    assert anonyme.get("/generations", follow_redirects=False).status_code in (303, 401)


def test_scripts_d_animation_versionnes(client):
    # Après une mise à jour, le navigateur et Cloudflare doivent reprendre les nouveaux fichiers (pas l'ancien en cache)
    page = client.get("/bibliotheque").text
    assert "/static/animations.js?v=" in page and "/static/vendor/anime.min.js?v=" in page
    assert main.statique("absent.js") == "/static/absent.js"
    assert "/static/htmx.min.js?v=" in page and "/static/geste.js?v=" in page
    assert "/static/finitions.js?v=" in page
    assert "/static/haptique.js?v=" in page


def test_finitions_premium(client):
    """Échelle commune et profondeur en sombre ; icônes au trait à la place des émojis ; états vides illustrés."""
    page = client.get("/bibliotheque").text
    assert "--elev-1:" in page and "--anneau:" in page and page.count("--elev-1:") >= 3   # clair + sombre (auto et forcé)
    assert "⚠️ Mot de passe" not in page and "Mot de passe par défaut" in page
    assert "📁" not in page and '<div class="carte lignes-matieres pied-cours">\n  <a href="/bibliotheque/carte"><svg' in page
    assert "Échelle d" not in page and "Brouillon" not in page   # commentaires en Jinja, jamais envoyés


def test_etat_vide_illustre(client, monkeypatch):
    monkeypatch.setattr(main.db, "bibliotheque", lambda: [])
    monkeypatch.setattr(main.db, "nb_hors_cours", lambda: 0)
    page = client.get("/bibliotheque").text
    assert 'class="carte vide"' in page and 'class="vide-icone"' in page and "Ajouter des documents" in page


def test_fichiers_fixes_gardes_en_cache(client):
    """Adresse versionnée : gardée un an (la version suivante a une autre adresse) ; sinon une heure."""
    r = client.get(main.statique("htmx.min.js"))
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/static/logo.svg").headers["cache-control"] == "public, max-age=3600"
    assert "immutable" not in client.get("/bibliotheque").headers.get("cache-control", "")


def test_recherche_sans_limite_par_pages(client, monkeypatch):
    """Plus de 30 documents trouvés : tous accessibles, page par page (avant : les 30 premiers seulement)."""
    docs = [{**DOC, "id": i, "titre": f"VLAN {i}", "extrait": "x"} for i in range(1, 46)]
    monkeypatch.setattr(db, "recherche", lambda q, limite=30, decalage=0: docs[decalage:decalage + limite])
    monkeypatch.setattr(db, "recherche_total", lambda q: len(docs))
    r = client.get("/recherche", params={"q": "vlan"}).text            # « Tout » : les meilleurs, et le lien vers la suite
    assert "VLAN 4<" in r and "VLAN 5<" not in r and "Voir les 45" in r and "dans=cours" in r
    r = client.get("/recherche", params={"q": "vlan", "dans": "cours"}).text
    assert "45 cours contiennent tous les mots · 1–30" in r and "VLAN 30" in r and "VLAN 31<" not in r and "page=2" in r
    r = client.get("/recherche", params={"q": "vlan", "dans": "cours", "page": 2}).text
    assert "31–45" in r and "VLAN 45" in r and "Résultats suivants" not in r and "Précédents" in r


def test_menu_plus_de_l_entete_reserve_a_base():
    """Le style « .menu-plus » d'une page (menu ••• d'une révision) écrasait le bouton ••• de l'en-tête (points écrasés)."""
    from pathlib import Path
    dossier = Path(main.__file__).parent / "templates"
    fautifs = [f.name for f in dossier.glob("*.html") if f.name != "base.html" and "menu-plus" in f.read_text()]
    assert fautifs == []


def test_reponses_compressees_pour_le_tunnel(client):
    """Par le tunnel Cloudflare, rien ne compressait les pages avant la sortie de la VM : gzip dans l'appli."""
    r = client.get("/bibliotheque", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip"
    r = client.get("/bibliotheque", headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200 and "content-encoding" not in r.headers


def test_profil_de_page_pour_l_admin_seulement(client, faux_comptes):
    """?profil=1 (pyinstrument) : l'admin voit où passe le temps de la page ; un invité voit la page normale."""
    r = client.get("/bibliotheque?profil=1")
    assert r.status_code == 200 and "pyinstrument" in r.text.lower() and r.headers["cache-control"] == "no-store"
    assert "BTS1" not in r.text   # le rapport, pas la page
    assert "cours.py" in r.text and "bibliotheque" in r.text   # la page `def` est mesurée dans son propre fil (threadpool)
    from claunote import auth, comptes
    i = faux_comptes.creer_compte("camille", auth.hacher("motdepasse-camille"), "invite", ["bibliotheque"])
    faux_comptes.comptes[i]["conditions_version"] = comptes.CONDITIONS_VERSION
    client.post("/deconnexion")
    client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "motdepasse-camille"})
    r = client.get("/bibliotheque?profil=1")
    assert r.status_code == 200 and "pyinstrument" not in r.text.lower()


def test_recherche_globale_une_barre_pour_tout(client, monkeypatch):
    """Une barre : cours, notes, révisions et Actualités ; « ≈ par le sens » quand les mots ne suffisaient pas ;
    le public d'un autre compte mène à sa page partagée ; une rubrique ouverte montre tous ses résultats."""
    from claunote import recherche as rg
    monkeypatch.setattr(rg, "vecteur", lambda q: [0.1] * 768)
    monkeypatch.setattr(db, "global_mots", lambda genre, q, limite=40: {"note": [7], "revision": [3]}[genre])
    monkeypatch.setattr(db, "global_sens", lambda genre, v, limite=20: {"note": [(8, 0.2), (7, 0.3)], "revision": [],
                                                                         "article": [(11, 0.1), (12, 0.9)]}[genre])
    monkeypatch.setattr(db, "articles", lambda *a, **k: ([], 0))
    maintenant = main.dt.datetime.now(main.dt.timezone.utc)
    lignes = {
        "note": {7: {"id": 7, "titre": "VLAN", "contenu": "", "niveau": "BTS2", "matiere": "Réseaux", "maj_le": maintenant,
                     "compte_id": 1, "auteur": "admin", "extrait": "le <b>trunk</b>"},
                 8: {"id": 8, "titre": "802.1Q", "contenu": "", "niveau": None, "matiere": None, "maj_le": maintenant,
                     "compte_id": 2, "auteur": "camille", "extrait": "étiquette"}},
        "revision": {3: {"id": 3, "genre": "fiche", "sujet": "Trunk et VLAN", "matiere": "Réseaux", "niveau": "BTS2",
                         "cree_le": maintenant, "compte_id": 1, "extrait": None}},
        "article": {11: {"id": 11, "titre": "Faille dans les switchs", "titre_ia": "", "source": "Numerama",
                         "publie_le": maintenant, "extrait": "VLAN hopping"}}}
    monkeypatch.setattr(db, "global_lignes", lambda genre, ids, q="": {i: lignes[genre][i] for i in ids if i in lignes[genre]})
    t = client.get("/recherche", params={"q": "trunk"}).text
    for rubrique in ("Cours", "Notes", "Révisions", "Actualités"):
        assert f"<h2>{rubrique}</h2>" in t
    assert 'href="/notes/7"' in t and 'href="/partages/note/8"' in t and "</svg> camille" in t
    assert 'href="/revision/3"' in t and 'href="/actualites/11/lire"' in t and "/actualites/12/" not in t   # trop loin
    assert t.count("≈ par le sens") == 2                         # la note 8 et l'article 11 (la note 7 a les mots)
    assert "dans=notes" in t and "<b>trunk</b>" in t
    t = client.get("/recherche", params={"q": "trunk", "dans": "notes"}).text
    assert 'href="/notes/7"' in t and "<h2>Cours</h2>" not in t and 'aria-current="page">Notes' in t
    assert client.get("/recherche", params={"q": "trunk", "dans": "pirate"}).status_code == 200   # rubrique inconnue = Tout


def test_recherche_fusion_mots_et_sens():
    from claunote import recherche as rg
    ordre = rg.fusion([1, 2], [(3, 0.1), (1, 0.2), (4, 0.7)])
    assert ordre[0] == (1, False) and (3, True) in ordre and 4 not in [i for i, _ in ordre]   # 4 : trop loin
    assert len(rg.fusion([], [(i, 0.1) for i in range(30)])) == rg.SENS_MAX


def test_pages_menu_centrees(client):
    """Réglages et ses sous-pages : colonne centrée (main.etroite), plus de liste calée à gauche sur PC."""
    for url in ("/reglages", "/compte", "/reglages/apparence"):
        assert '<main class="etroite">' in client.get(url).text, url
    assert '<main class="">' in client.get("/bibliotheque").text
    assert "main.etroite { max-width: 760px; }" in client.get("/reglages").text


def test_revue_cours_noms_fils_et_onglets(client, monkeypatch):
    """Revue des menus (Cours) : un seul nom « Cours », fil d'Ariane commun, bon onglet allumé, liste incomplète
    renvoyée vers Cours, /health réservée à l'admin."""
    from claunote import comptes
    t = client.get("/bibliotheque").text
    assert "<h1>Cours</h1>" in t and "<h1>Bibliothèque</h1>" not in t
    r = client.get("/liste?matiere=R%C3%A9seau", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/bibliotheque"
    assert comptes.droit_requis("/health") == "admin"
    # Onglet allumé : la recherche globale n'allume aucun onglet (Hors cours = Plus, vérifié dans un navigateur)
    t = client.get("/recherche?q=x").text
    assert 'class="maj actif"' not in t


def test_revue_reviser_pastilles_et_campagne():
    """Revue des menus (Réviser) : accueil en pastilles, étapes de campagne numérotées par CSS (pas de trou),
    fiche : Modifier / Carte mentale / Renommer dans le menu •••."""
    from pathlib import Path
    t = Path(__file__).resolve().parent.parent / "claunote" / "templates"
    reviser = (t / "reviser.html").read_text()
    assert '<nav class="liens-rapides"' in reviser and "Autrement :" not in reviser
    campagne = (t / "campagne_nouvelle.html").read_text()
    assert '<span class="num">' not in campagne and "counter-increment: etape" in campagne
    revision = (t / "revision.html").read_text()
    barre = revision.split('<div class="barre-actions">')[1].split('<details class="menu-actions">')[0]
    assert "carte-mentale" not in barre and "#modifier" not in barre
    assert "data-renommer" in revision


def test_notifications_selon_les_droits(client, faux_comptes, monkeypatch):
    """Sans le droit « Scolarité », rien sur Pronote ; sans Actualités ni Réviser, pas leurs réglages non plus."""
    from claunote import auth, comptes
    monkeypatch.setattr(db, "abonnements", lambda: [])
    monkeypatch.setattr(db, "notifications_recentes", lambda limite=10: [])
    monkeypatch.setattr(db, "etat_initialiser", lambda k, v: client.etat.setdefault(k, v))
    admin = client.get("/notifications").text
    assert "<strong>Pronote</strong>" in admin and "Caler sur l'emploi du temps" in admin and "/securite" in admin
    i = faux_comptes.creer_compte("camille", auth.hacher("motdepasse-camille"), "invite", ["bibliotheque", "reviser"])
    faux_comptes.comptes[i]["conditions_version"] = comptes.CONDITIONS_VERSION
    client.post("/deconnexion")
    client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "motdepasse-camille"})
    r = client.get("/notifications").text
    assert "Rappel du jour" in r and "Révision prête" in r
    for absent in ("<strong>Pronote</strong>", "Caler sur l'emploi du temps", "<strong>Actualités</strong>",
                   "Alertes graves même la nuit", "/securite", "contrôle"):
        assert absent not in r, absent
    # Les réglages cachés gardent leur valeur (ils reviennent si l'admin rend le droit)
    client.post("/notifications/reglages", data={"heure": "19:00", "silence_debut": "22:00", "silence_fin": "07:30",
                                                 "rappel": "true"})
    with db.pour_compte(i):
        p = main.notifications.preferences()
    assert p["rappel"] is True and p["revisions"] is False and p["pronote"] is True and p["actualites"] is True


def test_synchroniser_pas_deux_fois_en_dix_minutes(agenda, monkeypatch):
    """Chaque synchro = des requêtes à Pronote depuis l'IP de la maison : le bouton ne relance pas tout de suite."""
    import datetime as dt
    from claunote import pronote
    appels = []
    monkeypatch.setattr(pronote, "synchroniser", lambda: appels.append(1) or {"connecte": True, "evenements": 2})
    monkeypatch.setattr(pronote, "synchro_recente", lambda: dt.timedelta(minutes=3))
    r = agenda.post("/agenda/synchroniser")
    assert "Déjà synchronisé il y a 3 min" in r.text and appels == []
    monkeypatch.setattr(pronote, "synchro_recente", lambda: dt.timedelta(minutes=11))
    r = agenda.post("/agenda/synchroniser")
    assert "Synchronisé : 2 évaluation(s)" in r.text and appels == [1]


def test_cursus_double_envoi_ne_retire_qu_une_formation(client, monkeypatch):
    from claunote import cursus
    monkeypatch.setattr(cursus, "_cache", {"brut": object(), "cursus": None, "erreur_le": 0.0})
    monkeypatch.setattr(db, "niveaux_utilises", lambda: {})
    page = client.get("/cursus").text
    noms = [f["nom"] for f in cursus.lire()["formations"]]
    repere = cursus.repere(cursus.lire()["formations"][0])
    assert page.count(f'name="repere" value="{repere}"') == 4   # monter, descendre, modifier, retirer
    client.post("/cursus/0/supprimer", data={"repere": repere})
    r = client.post("/cursus/0/supprimer", data={"repere": repere})
    assert "Le cursus a changé entre-temps" in r.text and [f["nom"] for f in cursus.lire()["formations"]] == noms[1:]
    client.post("/cursus/0/modifier", data={"nom": "Écrasée", "annees": "X1", "repere": repere})
    client.post("/cursus/0/deplacer", data={"sens": "1", "repere": repere})
    assert [f["nom"] for f in cursus.lire()["formations"]] == noms[1:]


def test_extrait_de_recherche_garde_les_nombres_et_les_signes():
    from claunote import main
    assert str(main.surligner("Réforme de 2024. Le <b>VLAN</b> a - b > c")) == "Réforme de 2024. Le <b>VLAN</b> a - b &gt; c"
    assert str(main.surligner("## Titre\n- un\n  2. deux\n> - trois\n2024. Fin")) == "Titre un deux trois 2024. Fin"


def test_reglages_ne_comptent_pas_les_comptes_supprimes(client, faux_comptes):
    i = faux_comptes.creer_compte("camille", "h", "invite", [])
    assert "2 comptes" in client.get("/reglages").text
    db.fermer_compte(i)
    page = client.get("/reglages").text
    assert "2 comptes" not in page and "1 compte" in page
