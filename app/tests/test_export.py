"""Export complet des données d'un compte (export.py, Mon compte → Télécharger toutes mes données)."""
import datetime as dt
import io
import json
import zipfile

import pytest

from claunote import db, export, main
from tests.test_site import anonyme, client  # noqa: F401 (fixtures)


def _donnees(**plus):
    d = {"compte": {"id": 1, "identifiant": "anto", "nom": "Anto", "role": "admin", "droits": [],
                    "cree_le": dt.datetime(2026, 10, 1, tzinfo=dt.timezone.utc)},
         "documents": [{"id": 7, "kdrive_id": 70, "nom": "scan.pdf", "titre": "Les VLAN", "niveau": "BTS2",
                        "matiere": "Réseaux", "type": "Cours", "transcription": "Un VLAN sépare…", "resume": "VLAN",
                        "mots_cles": ["vlan", "802.1Q"], "date_doc": dt.date(2026, 11, 3)}],
         "notes": [{"id": 3, "titre": "OSPF", "contenu": "aire 0", "niveau": "BTS2", "matiere": "Réseaux",
                    "maj_le": dt.datetime(2026, 11, 4, tzinfo=dt.timezone.utc)}],
         "revisions": [{"id": 11, "genre": "fiche", "sujet": "VLAN / trunk", "contenu": "# VLAN\n\n- trunk",
                        "matiere": "Réseaux", "reperes": {"D1": 7}},
                       {"id": 12, "genre": "quiz", "sujet": "Quiz VLAN", "contenu": '{"questions": [{"q": "?"}]}'}],
         "cartes": [{"id": 1, "revision_id": 11, "recto": "802.1Q ?", "verso": "étiquetage", "source": "D1",
                     "origine": "carte", "prochaine": dt.date(2026, 12, 9)}],
         "revues_cartes": [], "campagnes": [{"id": 2, "titre": "BTS blanc", "consigne": "", "debut": dt.date(2026, 12, 1),
                                             "fin": dt.date(2026, 12, 5), "faits": ["2026-12-01:0"], "epreuves": [],
                                             "programme": {"jours": [{"date": "2026-12-01", "titre": "Réseaux",
                                                                      "taches": [{"titre": "Fiche VLAN"}, "Quiz"]}]}}],
         "conversations": [{"id": 5, "titre": "C'est quoi un trunk ?"}],
         "messages": [{"conversation_id": 5, "role": "eleve", "contenu": "C'est quoi un trunk ?"},
                      {"conversation_id": 5, "role": "ia", "contenu": "Un lien qui porte plusieurs VLAN."}],
         "pronote_notes": [{"matiere": "Maths", "le": dt.datetime(2026, 11, 2), "valeur": 15, "sur": 20}],
         "pronote_evenements": [], "formations": [], "matieres_publiques": [],
         "sujets": [{"id": 1, "nom": "Sécurité"}],
         "flux": [{"id": 1, "url": "https://ex.fr/rss?a=1&b=2", "titre": "Ex <Sécu>", "site": "https://ex.fr",
                   "categorie": "Sécurité", "sujet_id": None}],
         "articles_favoris": [{"titre": "Fuite", "lien": "https://ex.fr/a", "publie_le": dt.datetime(2026, 12, 1)}],
         "pieces_jointes": [{"id": 4, "nom": "../../etc/passwd", "contenu": b"%PDF-1.4", "revision_id": 11}],
         "profil": {"formation": "BTS SIO"}}
    d.update(plus)
    return d


def _zip(d, **k) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(b"".join(export.flux_zip(d, **k))))


def test_zip_complet_en_formats_ouverts():
    z = _zip(_donnees())
    noms = z.namelist()
    racine = noms[0].split("/")[0]
    assert racine.startswith("claunote-anto-") and all(n.startswith(racine + "/") for n in noms)
    rel = {n.split("/", 1)[1] for n in noms}
    assert "cours/BTS2/Réseaux/7-les-vlan.md" in rel
    assert "notes/BTS2/Réseaux/3-ospf.md" in rel
    assert "revisions/fiche/11-vlan-trunk.md" in rel and "revisions/quiz/12-quiz-vlan.json" in rel
    assert {"flashcards/flashcards.csv", "flashcards/flashcards.apkg", "campagnes/2-bts-blanc.md",
            "questions/5-c-est-quoi-un-trunk.md", "pronote/notes.csv", "actualites/abonnements.opml",
            "actualites/favoris.md", "donnees.json", "compte.json", "LISEZMOI.md"} <= rel
    assert z.testzip() is None
    lire = lambda chemin: z.read(f"{racine}/{chemin}").decode("utf-8-sig")  # noqa: E731
    assert "Un VLAN sépare" in lire("cours/BTS2/Réseaux/7-les-vlan.md")
    assert "- [x] Fiche VLAN" in lire("campagnes/2-bts-blanc.md") and "- [ ] Quiz" in lire("campagnes/2-bts-blanc.md")
    assert json.loads(lire("revisions/quiz/12-quiz-vlan.json"))["contenu"]["questions"]
    assert "802.1Q ?;étiquetage" in lire("flashcards/flashcards.csv")
    opml = lire("actualites/abonnements.opml")
    assert 'xmlUrl="https://ex.fr/rss?a=1&amp;b=2"' in opml and "Ex &lt;Sécu&gt;" in opml
    compte = json.loads(lire("compte.json"))
    assert compte["identifiant"] == "anto" and "hash" not in compte
    brut = json.loads(lire("donnees.json"))
    assert brut["pieces_jointes"][0].get("contenu") is None   # octets dans le fichier, pas dans le JSON


def test_noms_de_fichiers_surs():
    z = _zip(_donnees())
    for n in z.namelist():
        assert ".." not in n.split("/") and "\\" not in n and not n.startswith("/")
    assert any(n.endswith("revisions/pieces/4-etc passwd") for n in z.namelist())


def test_fichier_illisible_ne_casse_pas_l_export():
    class KD:
        def download(self, kid, chemin):
            if kid == 70:
                raise OSError("kDrive en panne")
            chemin.write_bytes(b"x")
            return chemin

    d = _donnees()
    d["documents"].append({"id": 8, "kdrive_id": 80, "nom": "tp.docx", "niveau": None, "matiere": None})
    z = _zip(d, kd=KD(), avec_originaux=True, lire_piece=lambda p: None)
    rel = {n.split("/", 1)[1] for n in z.namelist()}
    assert "cours/sans-niveau/sans-matiere/originaux/8-tp.docx" in rel
    racine = z.namelist()[0].split("/")[0]
    manquants = z.read(f"{racine}/manquants.txt").decode()
    assert "scan.pdf" in manquants and "pièce jointe" in manquants
    assert "n'ont pas pu être relus" in z.read(f"{racine}/LISEZMOI.md").decode()


def test_sans_originaux_le_dit():
    z = _zip(_donnees(), kd=None, avec_originaux=False)
    assert not any("/originaux/" in n for n in z.namelist())
    racine = z.namelist()[0].split("/")[0]
    assert "ne sont pas inclus" in z.read(f"{racine}/LISEZMOI.md").decode()


# --- Route : mot de passe, journal, en-têtes ---------------------------------------------------------------

def test_export_demande_le_mot_de_passe(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(export, "collecter", lambda i: _donnees())
    notes = []
    monkeypatch.setattr(main.securite, "noter", lambda t, *a, **k: notes.append((t, k)))
    # Le formulaire est sur Réglages › Mes données (plus sur Mon compte)
    page = client.get("/tes-donnees").text
    assert 'action="/compte/export"' in page and 'action="/compte/export"' not in client.get("/compte").text
    r = client.post("/compte/export", data={"mot_de_passe": "faux"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/tes-donnees?erreur_export=")
    assert not any(t == "export_donnees" for t, _ in notes)
    assert "Mot de passe incorrect" in client.get(r.headers["location"]).text
    r = client.post("/compte/export", data={"mot_de_passe": "claunote"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "no-store" in r.headers["cache-control"] and "claunote-anto-" in r.headers["content-disposition"]
    assert zipfile.ZipFile(io.BytesIO(r.content)).testzip() is None
    assert [t for t, _ in notes if t == "export_donnees"] and "content-encoding" not in r.headers


def test_export_refuse_sans_connexion(anonyme, monkeypatch):  # noqa: F811
    monkeypatch.setattr(export, "collecter", lambda i: pytest.fail("ne doit rien lire"))
    r = anonyme.post("/compte/export", data={"mot_de_passe": "claunote"}, follow_redirects=False)
    assert r.status_code in (303, 401, 403)


# --- Vraie base : seulement SES données, même pour un admin en « Tout voir » ---------------------------------

from tests.test_base_comptes import URL, base  # noqa: E402,F401,F811


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_collecter_ne_prend_que_ses_donnees(base):  # noqa: F811
    invite = db.creer_compte("camille", "h", "invite", ["notes", "reviser"])
    with db.pour_compte(1):
        a = db.creer(101, "admin.pdf")
        db.maj(a, statut="classe", niveau="BTS2", matiere="Réseaux", titre="Cours admin")
        db.creer_note("Note admin", "secret admin", "BTS2", "Réseaux")
    with db.pour_compte(invite):
        b = db.creer(102, "camille.pdf")
        db.maj(b, statut="classe", niveau="BTS2", matiere="Réseaux", titre="Cours camille")
        db.creer_note("Note camille", "à moi", "BTS2", "Réseaux")
    with db.connect() as c:   # le cours et les notes de l'admin publics : visibles chez camille, pas à elle
        c.execute("UPDATE documents SET public = true; UPDATE notes SET public = true")
    d = export.collecter(invite)
    assert [x["titre"] for x in d["documents"]] == ["Cours camille"]
    assert [x["titre"] for x in d["notes"]] == ["Note camille"]
    assert d["compte"]["identifiant"] == "camille" and "hash" not in d["compte"]
    with db.pour_compte(1, tout_voir=True):   # appelé depuis une requête admin en « Tout voir »
        d = export.collecter(1)
    assert [x["titre"] for x in d["documents"]] == ["Cours admin"]
    assert all("recherche" not in x for x in d["documents"])
    z = _zip(d)
    assert z.testzip() is None


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_chaque_table_d_un_compte_est_exportee_ou_ecartee_expres(base):  # noqa: F811
    with db.connect() as c:
        tables = {r["t"] for r in c.execute(
            """SELECT table_name AS t FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'compte_id'
               UNION SELECT conrelid::regclass::text FROM pg_constraint WHERE contype = 'f' AND confrelid = 'comptes'::regclass""")}
    assert tables == set(export.TABLES) | set(export.HORS_EXPORT) and not set(export.TABLES) & set(export.HORS_EXPORT)


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_export_souvenirs_duels_versions_et_supprimes(base):  # noqa: F811
    from claunote import supprimes
    camille = db.creer_compte("camille", "h", "invite", ["notes", "reviser"])
    with db.connect() as c:
        for i, texte in ((camille, "SOUVENIR-CAMILLE"), (1, "SOUVENIR-ADMIN")):
            c.execute("INSERT INTO souvenirs (compte_id, cle, genre, texte, source) VALUES (%s, 'k', 'preference', %s, 'moi')",
                      (i, texte))
    for n in range(31):   # plus que la page Duels n'en montre
        db.creer_duel(1, camille, None, f"DUEL-{n}.", [], 20)
    with db.pour_compte(camille):
        note = db.creer_note("Note", "ANCIENNE-VERSION", "BTS2", "Réseaux")["id"]
        with db.connect() as c:
            c.execute("UPDATE notes SET contenu = %s WHERE id = %s", ("x" * 2000, note))
        supprimes.mettre_de_cote("note", "Jetée", [("notes", db.creer_note("Jetée", "NOTE-SUPPRIMEE", "BTS2", "Réseaux")["id"])])
    d = export.collecter(camille)
    brut = export.en_json(d).decode()
    assert "SOUVENIR-CAMILLE" in brut and "SOUVENIR-ADMIN" not in brut
    assert "ANCIENNE-VERSION" in brut and "NOTE-SUPPRIMEE" in brut
    assert len(d["duels"]) == 31 and "presence" not in d["duels"][0]
    assert "embedding" not in brut and '"recherche"' not in brut
    assert _zip(d).testzip() is None
