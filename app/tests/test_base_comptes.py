"""Séparation des données par compte, sur une vraie base PostgreSQL (row-level security).

Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE : son schéma public est effacé.
    CLAUNOTE_TEST_DB=postgresql://claunote:test@localhost/claunote_test python -m pytest tests/test_base_comptes.py
(en CI : service postgres du workflow Tests).
"""
import os

import psycopg
import pytest

from claunote import db

URL = os.environ.get("CLAUNOTE_TEST_DB")
pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


@pytest.fixture
def base(monkeypatch):
    monkeypatch.undo()   # les vraies fonctions de db, pas les faux comptes en mémoire
    monkeypatch.setenv("DATABASE_URL", URL)
    db.fermer()
    db._pool = None
    db._etat_connexion.clear()
    # Une connexion d'un fil encore en route (test précédent) lisait des tables pendant l'effacement : interblocage.
    # Fermée avant d'ouvrir celles de ce test
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() "
                  "AND usename = current_user AND pid <> pg_backend_pid()")
    with db.connect() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db._etat["le"] = 0   # cache d'état (2 s) d'un test précédent : vide
    db.init()
    db.init()   # rejouable : le site et le worker l'exécutent à chaque démarrage
    yield
    db.fermer()
    db._pool = None


def _documents():
    with db.connect() as c:
        return sorted(r["nom"] for r in c.execute("SELECT nom FROM documents").fetchall())


def test_chaque_compte_ne_voit_que_ses_donnees(base):
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    autre = db.creer_compte("dominique", "h", "invite", ["bibliotheque"])
    d_admin = db.creer(100, "admin.pdf")                    # le worker, sans compte : document de l'admin (1)
    with db.pour_compte(invite):
        d_invite = db.creer(200, "camille.pdf")
        with db.connect() as c:
            c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, 0, 'vlan')", (d_invite,))
            c.execute("INSERT INTO revisions (genre, sujet, doc_ids) VALUES ('fiche', 'VLAN', %s) RETURNING id",
                      ([d_invite],))
        assert _documents() == ["camille.pdf"]
        assert db.document(d_admin) is None                 # même avec l'identifiant exact
        with db.connect() as c:                             # ni lire ni modifier les lignes d'un autre
            assert c.execute("UPDATE documents SET nom = 'x' WHERE id = %s RETURNING id", (d_admin,)).fetchone() is None
            with pytest.raises(Exception):
                c.execute("INSERT INTO documents (kdrive_id, nom, compte_id) VALUES (300, 'pirate.pdf', 1)")
    with db.pour_compte(autre):
        assert _documents() == []
    with db.pour_compte(1):
        assert _documents() == ["admin.pdf"]
    with db.pour_compte(1, tout_voir=True):                 # « Tout voir » de l'admin
        assert _documents() == ["admin.pdf", "camille.pdf"]
    # Les lignes filles suivent leur parent, même écrites par le worker (sans compte)
    with db.connect() as c:
        c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, 1, 'ip')", (d_invite,))
        assert {r["compte_id"] for r in c.execute("SELECT compte_id FROM passages").fetchall()} == {invite}
        assert c.execute("SELECT compte_id FROM revisions").fetchone()["compte_id"] == invite


def test_supprimer_un_compte_supprime_ses_donnees(base):
    invite = db.creer_compte("camille", "h", "invite", [])
    db.creer(100, "admin.pdf")
    with db.pour_compte(invite):
        db.creer(200, "camille.pdf")
    db.supprimer_compte(invite)
    assert _documents() == ["admin.pdf"]


def test_fermer_un_compte_garde_ses_donnees(base):
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(invite):
        db.creer(200, "camille.pdf")
    db.fermer_compte(invite)
    k = db.compte(invite)
    assert k["supprime_le"] and not k["actif"] and k["generation"] == 1
    assert _documents() == ["camille.pdf"]                 # gardées jusqu'à ce que la personne demande l'effacement
    db.supprimer_compte(invite)
    assert _documents() == []


def test_effacer_un_compte_envoie_ses_fichiers_a_la_corbeille(base):
    """Effacer ses données : les fichiers de ses cours et de ses dépôts partent aussi (rien d'orphelin sur kDrive),
    comme ses réglages dans `etat` ; ceux des autres comptes restent."""
    invite = db.creer_compte("camille", "h", "invite", [])
    db.creer(100, "admin.pdf")
    with db.pour_compte(invite):
        d = db.creer(200, "camille.pdf")
        db.maj(d, kdrive_md_id=201)
    db.noter_depot(300, invite)
    db.noter_depot(400, 1)
    db.etat_ecrire(f"raccourci_scan:{invite}", "{}")
    db.etat_ecrire(f"apparence:{invite}", "{}")
    db.etat_ecrire(f"apparence:{invite}1", "{}")   # un autre compte (id qui commence pareil) : gardé
    db.etat_ecrire("apparence:1", "{}")
    db.fermer_compte(invite)
    db.supprimer_compte(invite)
    assert sorted(db.corbeille()) == [200, 201, 300]
    assert db.etat_frais(f"raccourci_scan:{invite}") is None and db.etat_frais(f"apparence:{invite}") is None
    assert db.etat_frais(f"apparence:{invite}1") == "{}" and db.etat_frais("apparence:1") == "{}"


def test_comptes_et_journal_fermes_au_role_des_comptes(base):
    """Au nom d'un compte, la base ne livre ni empreinte de mot de passe, ni jeton d'invitation, ni journal, et
    refuse de modifier un compte : seul le travail interne (sans_compte) y touche. Le nom d'auteur reste lisible."""
    import psycopg
    invite = db.creer_compte("camille", "h", "invite", [])
    db.securite_noter("test", "info", None, None, False, None, None, "x", False)
    interdits = ["SELECT hash FROM comptes", "SELECT * FROM comptes", "SELECT * FROM invitations",
                 "SELECT * FROM securite", "UPDATE comptes SET role = 'admin' WHERE id = claunote_compte()",
                 "DELETE FROM securite"]
    with db.pour_compte(invite):
        for sql in interdits:
            with db.connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)
        with db.connect() as c:
            assert c.execute("SELECT identifiant FROM comptes WHERE id = %s", (invite,)).fetchone()["identifiant"] == "camille"
    with db.pour_compte(1):                                 # l'admin aussi, au nom de son compte : le journal passe
        assert db.securite_journal()[1] == 1 and db.securite_bilan() is not None
    assert db.compte(invite)["role"] == "invite"


def test_notifications_a_leur_compte(base):
    invite = db.creer_compte("camille", "h", "invite", [])
    db.enregistrer_abonnement("https://push/admin", "p", "a")              # sans compte : l'admin
    db.maj_compte(1, hash="h")
    with db.connect() as c:
        c.execute("UPDATE abonnements_push SET compte_id = 1")
    with db.pour_compte(invite):
        db.enregistrer_abonnement("https://push/camille", "p", "a")
        assert [a["endpoint"] for a in db.abonnements()] == ["https://push/camille"]
        db.notifier("revision:1", "Fiche prête", "VLAN")
    assert [a["endpoint"] for a in db.abonnements_de(invite)] == ["https://push/camille"]
    assert [a["endpoint"] for a in db.abonnements_de(None)] == ["https://push/admin"]   # alertes : les admins
    assert [n["compte_id"] for n in db.reserver_notifications()] == [invite]


def test_en_cours_seules_les_urgentes_partent(base):
    db.notifier("revision:2", "Fiche prête", "DHCP")
    db.notifier("jour:MATHS:2026-10-26T10:00", "MATHS aujourd'hui à 10:00")
    assert [n["cle"] for n in db.reserver_notifications(("jour:", "actu-alerte:"))] == ["jour:MATHS:2026-10-26T10:00"]
    assert [n["cle"] for n in db.reserver_notifications()] == ["revision:2"]   # à la pause


def test_admin_d_origine_et_invitations(base):
    assert db.compte(1)["role"] == "admin"
    import datetime as dt
    fin = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15)
    i = db.creer_invitation("empreinte", "compte", fin, "invite", ["bibliotheque"], cree_par=1)
    assert db.invitation("empreinte")["id"] == i
    k = db.creer_compte("camille", "h", "invite", [])
    assert db.utiliser_invitation(i, k) and not db.utiliser_invitation(i, k)   # une seule fois
    assert db.invitation("empreinte") is None


def test_reglages_jamais_lisibles_au_nom_d_un_compte(base):
    db.reglage_ecrire("KDRIVE_ID", "42", False, 1)
    assert [r["valeur"] for r in db.reglages()] == ["42"]
    assert db.etat_valeur("reglages_version")
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(invite):
        with pytest.raises(Exception), db.connect() as c:   # même un admin passe par le site, jamais par SQL
            c.execute("SELECT * FROM reglages").fetchall()
    db.reglage_effacer("KDRIVE_ID")
    assert db.reglages() == []


def test_fichiers_sur_la_vm_numeros_stables(base):
    a, b = db.fichier_local_id("Inbox/2024"), db.fichier_local_id("Inbox/2024/tp.pdf")
    autre = db.fichier_local_id("Inbox/2024-bis/x.pdf")   # même début de nom : ne doit pas suivre
    assert a >= 10**12 and db.fichier_local_id("Inbox/2024") == a
    db.fichiers_locaux_deplacer("Inbox/2024", "Etudes/2024")
    assert db.fichier_local_chemin(b) == "Etudes/2024/tp.pdf" and db.fichier_local_chemin(a) == "Etudes/2024"
    assert db.fichier_local_chemin(autre) == "Inbox/2024-bis/x.pdf"
    db.copie_kdrive_faite("BTS1/x.pdf", 3, 1.5, 9)
    assert db.copies_kdrive()["BTS1/x.pdf"]["kdrive_id"] == 9


def test_formations_et_regles_par_compte(base):
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(1):
        d = db.creer(100, "a.pdf")
        db.maj(d, statut="classe", niveau="BTS1", matiere="Maths", type="Cours")
        db.definir_formation("BTS1", "BTS SIO SISR")
        db.definir_formation("BTS1", "BTS SIO option SISR")          # nouveau nom : à rechercher
        assert db.fusionner_matieres("BTS1", ["Maths"], "Mathématiques") == 1
        assert db.fusionner_matieres("BTS1", ["Mathématiques"], "Mathématiques pour l'informatique") == 1
        # La règle suit la dernière fusion ; plus de règle qui part du nom gardé
        assert db.matieres_regles() == {("BTS1", "Maths"): "Mathématiques pour l'informatique",
                                        ("BTS1", "Mathématiques"): "Mathématiques pour l'informatique"}
        assert db.supprimer_regle("BTS1", "Maths") == 1
        db.rendre_matiere("BTS1", "Mathématiques pour l'informatique", True)
        d2 = db.creer(101, "b.pdf")
        db.maj(d2, statut="classe", niveau="BTS1", matiere="Maths info", type="Cours")
        db.fusionner_matieres("BTS1", ["Mathématiques pour l'informatique"], "Maths info")   # reste publique
        assert db.matieres_publiques() == {("BTS1", "Maths info")}
    with db.pour_compte(invite):
        assert db.formations() == [] and db.matieres_regles() == {}
        db.definir_formation("BTS1", "BTS SIO option SLAM")
    a_chercher = db.formations_a_chercher()                            # le worker : tous les comptes
    assert sorted((f["compte_id"], f["nom"]) for f in a_chercher) == [(1, "BTS SIO option SISR"),
                                                                       (invite, "BTS SIO option SLAM")]
    db.maj_formation(1, "BTS1", statut="pret", referentiel={"matieres": [{"nom": "Réseaux"}]}, modele="opus")
    with db.pour_compte(1):
        f = db.formations()[0]
        assert f["statut"] == "pret" and f["referentiel"]["matieres"][0]["nom"] == "Réseaux"
        db.definir_formation("BTS1", "")
        assert db.formations() == []
    with db.pour_compte(invite):
        assert len(db.formations()) == 1


def test_anciens_supports_de_la_matiere_par_compte(base):
    """Repères d'une nouvelle fiche : supports prêts de la même matière, du même compte, jamais elle-même."""
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    with db.connect() as c:
        for genre, sujet, matiere, statut in [("fiche", "VLAN", "Réseaux", "pret"), ("quiz", "VLAN", "Réseaux", "pret"),
                                              ("fiche", "OSPF", "Réseaux", "en_attente"),
                                              ("fiche", "Suites", "Maths", "pret")]:
            c.execute("INSERT INTO revisions (genre, sujet, doc_ids, matiere, statut, contenu) "
                      "VALUES (%s, %s, '{}', %s, %s, '# x')", (genre, sujet, matiere, statut))
    with db.pour_compte(1):
        lignes = db.supports_de_la_matiere("Réseaux", None)
        assert [r["sujet"] for r in lignes] == ["VLAN"]
        assert db.supports_de_la_matiere("Réseaux", lignes[0]["id"]) == []
        assert {r["sujet"] for r in db.supports_de_la_matiere(None, None)} == {"VLAN", "Suites"}
        db.maj_revision(lignes[0]["id"], "pret", contenu="# x", controle={"ok": True, "ecarts": []})
        assert db.revision(lignes[0]["id"])["controle"] == {"ok": True, "ecarts": []}
    with db.pour_compte(invite):
        assert db.supports_de_la_matiere("Réseaux", None) == []   # les fiches de l'admin restent à l'admin


def test_public_ou_prive(base):
    """Privé par défaut ; public : lisible par les autres sur les pages « Partagés » seulement, jamais modifiable."""
    camille = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    dominique = db.creer_compte("dominique", "h", "invite", ["bibliotheque"])
    with db.pour_compte(camille):
        vlan = db.creer(200, "vlan.pdf")
        ip = db.creer(201, "ip.pdf")
        prive = db.creer(202, "prive.pdf")
        with db.connect() as c:
            c.execute("UPDATE documents SET statut = 'classe', niveau = 'BTS1', matiere = 'Réseau', type = 'cours'")
            fiche = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, contenu) VALUES "
                              "('cartes', 'VLAN', %s, 'pret', '') RETURNING id", ([vlan, prive],)).fetchone()["id"]
            c.execute("INSERT INTO cartes (revision_id, recto, verso) VALUES (%s, 'VLAN ?', 'réseau virtuel')", (fiche,))
            k = c.execute("INSERT INTO campagnes (titre, debut, fin) VALUES ('BTS blanc', current_date, current_date) "
                          "RETURNING id").fetchone()["id"]
            dans_k = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, campagne_id) VALUES "
                               "('fiche', 'IP', %s, 'pret', %s) RETURNING id", ([ip], k)).fetchone()["id"]
    with db.pour_compte(dominique):                          # tout est privé au départ
        assert db.partages_documents() == [] and db.partages_revisions() == [] and db.partages_campagnes() == []
        assert db.document_partage(vlan) is None
        assert db.changer_visibilite("documents", vlan, True) is False   # pas chez un autre
    with db.pour_compte(camille):
        assert db.changer_visibilite("revisions", fiche, True)
        db.rendre_matiere("BTS1", "Réseau", True)              # toute la matière…
        assert db.changer_visibilite("documents", prive, False)  # … sauf ce cours
        assert db.matieres_publiques() == {("BTS1", "Réseau")}
    with db.pour_compte(dominique):
        assert sorted(d["nom"] for d in db.partages_documents()) == ["ip.pdf", "vlan.pdf"]
        assert db.document_partage(prive) is None
        assert [r["id"] for r in db.partages_revisions()] == [fiche]
        assert [c["recto"] for c in db.cartes_partagees(fiche)] == ["VLAN ?"]
        assert [d["nom"] for d in db.documents_partages([vlan, prive])] == ["vlan.pdf"]
        assert _documents() == []                              # ses autres pages ne changent pas
        with db.partages(), db.connect() as c:                 # lecture seule, même sur la page « Partagés »
            assert c.execute("UPDATE documents SET nom = 'x' WHERE id = %s RETURNING id", (vlan,)).fetchone() is None
            assert c.execute("DELETE FROM revisions WHERE id = %s RETURNING id", (fiche,)).fetchone() is None
            assert c.execute("UPDATE cartes SET recto = 'x' RETURNING id").fetchone() is None
        assert db.campagne_partagee(k) == (None, [])
    with db.pour_compte(camille):
        db.changer_visibilite("campagnes", k, True)
    with db.pour_compte(dominique):                          # une campagne publique montre ses révisions
        campagne, revs = db.campagne_partagee(k)
        assert campagne["auteur"] == "camille" and [r["id"] for r in revs] == [dans_k]
        assert {r["id"] for r in db.partages_revisions()} == {fiche, dans_k}
    # L'admin : « Tout voir » montre tout, privé compris, comme avant ; sans, ses pages restent les siennes
    with db.pour_compte(1, tout_voir=True):
        assert _documents() == ["ip.pdf", "prive.pdf", "vlan.pdf"]
        assert db.document_partage(prive) is None              # « Partagés » : la même chose que pour les autres
    with db.pour_compte(1):
        assert _documents() == []
        db.rendre_matiere("BTS1", "Réseau", False)             # sans effet sur la matière de camille
    with db.pour_compte(camille):
        assert db.matieres_publiques() == {("BTS1", "Réseau")}
        db.rendre_matiere("BTS1", "Réseau", False)
        assert db.changer_visibilite("documents", vlan, None)
    with db.pour_compte(dominique):
        assert db.partages_documents() == []


def test_a_revoir_par_matiere(base):
    fiche = db.creer_revision("fiche", "Réseaux : VLAN", [])
    paquet = db.creer_revision("cartes", "Réseaux : DHCP", [])
    db.maj_revision(fiche, "pret", "# VLAN")
    db.maj_revision(paquet, "pret", "[]")
    db.creer_cartes(paquet, [{"recto": "a", "verso": "b"}, {"recto": "c", "verso": "d"}])
    r = db.a_revoir_par_matiere()
    assert r["Réseaux"]["cartes"] == 2 and r["Réseaux"]["paquet"] == paquet
    assert r["Réseaux"]["fiche"]["id"] == fiche and r["Réseaux"]["fiche"]["sujet"] == "Réseaux : VLAN"


def test_matieres_laissees_separees_par_compte(base):
    """« Laisser telles quelles » et « Reproposer » d'un invité ne touchent pas aux choix de l'admin."""
    invite = db.creer_compte("camille", "h", "invite", ["organiser"])
    with db.pour_compte(1):
        db.garder_distinctes("BTS1", ["Maths", "Mathématiques"])
    with db.pour_compte(invite):
        db.garder_distinctes("BTS1", ["Maths", "Mathématiques"])   # la même paire, chez lui
        assert db.oublier_distinctes() == 1
        assert db.matieres_distinctes() == {}
    with db.pour_compte(1):
        assert db.matieres_distinctes() == {"BTS1": {frozenset(("Maths", "Mathématiques"))}}


def test_chacun_synchronise_son_pronote(base, monkeypatch):
    """Chaque compte relie son Pronote : deux élèves de la même classe (mêmes contrôles) ont chacun leurs lignes,
    leurs notes et leur emploi du temps, sans se gêner."""
    from claunote import emploi_du_temps, pronote
    from tests.test_pronote import SYNCHRO, faux_service
    monkeypatch.setattr(pronote, "PREPARATION_AUTO", False)
    c = faux_service({("GET", "/etat"): (200, {"connecte": True}), ("POST", "/synchro"): (200, SYNCHRO)})
    pronote.synchroniser(c)                       # le worker, pour l'admin d'origine
    camille = db.creer_compte("camille", "h", "invite", ["agenda"])
    assert pronote.synchroniser(c, compte_id=camille)["evenements"] == 3
    with db.connect() as cx:
        lignes = cx.execute("SELECT compte_id, count(*) AS n FROM pronote_evenements GROUP BY compte_id").fetchall()
    assert {r["compte_id"]: r["n"] for r in lignes} == {1: 3, camille: 3}
    with db.pour_compte(camille):
        assert len(db.evenements_a_venir("evaluation", 400)) + len(db.evenements_a_venir("devoir", 400)) <= 3
        assert db.etat_valeur(pronote.cle("pronote_synchro"))
    assert db.etat_valeur(f"pronote_synchro:{camille}") and db.etat_valeur("pronote_synchro")
    assert emploi_du_temps._charger(camille) == emploi_du_temps._charger(1)


def test_chacun_range_ses_propres_depots(base):
    """Tri des imports et « À vérifier » : à celui qui a déposé, pas à l'admin, même avec « Tout voir »."""
    from claunote.importation import Fichier
    camille = db.creer_compte("camille", "h", "invite", ["organiser"])
    db.noter_depot(500, camille)
    # Le worker (sans compte) trie un lot : chaque fichier revient à son déposant
    db.import_enregistrer("BTS1", [Fichier(500, "tp.py", ["BTS1"], categorie="code", decision="inutile"),
                                   Fichier(501, "vieux.py", ["BTS1"], categorie="code", decision="inutile")])
    db.import_a_comprendre("BTS1", camille)
    db.import_a_comprendre("BTS1", 1)                      # même nom de lot chez l'admin : deux lots distincts
    assert sorted((r["compte_id"], r["lot"]) for r in db.lots_a_comprendre()) == [(1, "BTS1"), (camille, "BTS1")]
    db.import_lot_maj("BTS1", "Par matière.", {"BTS1": {"niveau": "BTS1"}}, camille)
    db.lot_compris("BTS1", camille)
    assert [(r["compte_id"], r["lot"]) for r in db.lots_a_comprendre()] == [(1, "BTS1")]
    with db.pour_compte(camille):
        d = db.creer(600, "scan.pdf")
        db.maj(d, statut="a_verifier")
        assert [f["kdrive_id"] for f in db.import_fichiers("inutile")] == [500]
        assert db.nb_import_a_confirmer() == 1 and db.nb_a_verifier() == 1
        assert [b["resume"] for b in db.import_bilan()] == ["Par matière."]
        assert db.import_marquer([501], "supprimer") == 0   # le fichier de l'admin : ni lu ni modifié
    with db.pour_compte(1, tout_voir=True):                # « Tout voir » : l'admin peut regarder…
        assert len(db.import_fichiers("inutile")) == 2
        # …mais sa file et ses pastilles ne comptent que ses propres dépôts
        assert db.nb_import_a_confirmer() == 1 and db.nb_a_verifier() == 0 and db.a_verifier() == []
        assert [(r["qui"], r["n"]) for r in db.a_verifier_ailleurs()] == [("camille", 1)]
        assert db.reessayer_erreurs() == 0
    with db.pour_compte(1):
        assert [f["kdrive_id"] for f in db.import_fichiers("inutile")] == [501]
        assert [b["resume"] for b in db.import_bilan()] == [None]


def test_tri_des_imports_d_avant_rendu_a_son_deposant(base):
    """Installation d'avant : import_fichiers et import_lots sans compte, rendus au déposant à la mise à jour."""
    camille = db.creer_compte("camille", "h", "invite", ["organiser"])
    db.noter_depot(700, camille)
    with db.connect() as c:
        c.execute("DROP POLICY par_compte ON import_fichiers; DROP POLICY par_compte ON import_lots; "
                  "DROP TRIGGER proprietaire ON import_fichiers; DROP TRIGGER proprietaire ON import_lots")
        c.execute("ALTER TABLE import_fichiers DROP COLUMN compte_id")
        c.execute("ALTER TABLE import_lots DROP CONSTRAINT import_lots_pkey; ALTER TABLE import_lots DROP COLUMN compte_id; "
                  "ALTER TABLE import_lots ADD PRIMARY KEY (lot)")
        c.execute("INSERT INTO import_fichiers (kdrive_id, lot, chemin, nom, categorie, decision) VALUES "
                  "(700, 'V', 'V/a.py', 'a.py', 'code', 'inutile'), (701, 'V', 'V/b.py', 'b.py', 'code', 'inutile')")
        c.execute("INSERT INTO import_lots (lot, resume) VALUES ('V', 'Ancien')")
        c.execute("DROP TABLE schema_migrations")   # base d'avant les migrations : le socle repasse
    db.init()
    with db.connect() as c:
        assert {(r["kdrive_id"], r["compte_id"]) for r in c.execute("SELECT kdrive_id, compte_id FROM import_fichiers")} \
            == {(700, camille), (701, 1)}
        assert sorted((r["compte_id"], r["resume"]) for r in c.execute("SELECT * FROM import_lots")) \
            == [(1, "Ancien"), (camille, "Ancien")]


def test_voir_en_tant_que_ne_peut_rien_ecrire(base):
    """« Voir en tant que » : la base refuse toute écriture au nom du compte regardé, le journal reste écrit."""
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    with db.pour_compte(invite):
        d = db.creer(200, "camille.pdf")
    with db.pour_compte(invite), db.lecture_seule():
        assert db.en_lecture_seule()
        assert db.document(d)["nom"] == "camille.pdf"                     # il voit ses cours
        with pytest.raises(Exception, match="read-only"):
            db.maj(d, nom="modifié par l'admin")
        with pytest.raises(Exception, match="read-only"):
            db.creer(201, "ajout.pdf")
        db.noter_ouverture(1)                                             # ignoré, pas d'erreur
        db.securite_noter("apercu", "attention", None, None, False, "/", None, "noté", False)   # journal : oui
    with db.pour_compte(invite):                                          # en dehors : il écrit de nouveau
        assert not db.en_lecture_seule()
        db.maj(d, nom="renommé.pdf")
        assert db.document(d)["nom"] == "renommé.pdf"
    with db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM securite WHERE type = 'apercu'").fetchone()["n"] == 1


def test_recherche_de_cours_par_l_index_sans_rien_d_un_autre(base, monkeypatch):
    """Audit performances : les cours qui contiennent la recherche sont trouvés par l'index (sans la règle), puis
    relus sous la règle : mêmes résultats qu'avant, ses cours et les cours publics sur les pages « Partagés »."""
    camille = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    dominique = db.creer_compte("dominique", "h", "invite", ["bibliotheque"])
    with db.pour_compte(camille):
        public, prive = db.creer(300, "public.pdf"), db.creer(301, "prive.pdf")
    with db.pour_compte(dominique):
        sien = db.creer(302, "sien.pdf")
        db.creer(303, "autre.pdf")
    with db.sans_compte(), db.connect() as c:
        c.execute("UPDATE documents SET statut = 'classe', niveau = 'BTS1', matiere = 'Réseau', type = 'cours', "
                  "transcription = 'Kerberos et les tickets' WHERE kdrive_id <> 303")
        c.execute("UPDATE documents SET public = true WHERE id = %s", (public,))

    def chercher():
        with db.pour_compte(dominique):
            seul = ({d["id"] for d in db.recherche("kerberos")}, db.recherche_total("kerberos"))
            with db.partages():
                avec = ({d["id"] for d in db.recherche("kerberos")}, db.recherche_total("kerberos"))
        return seul, avec
    attendu = (({sien}, 1), ({sien, public}, 2))
    assert chercher() == attendu
    monkeypatch.setattr(db, "DOCUMENTS_TROUVES_MAX", 0)   # mot présent partout : lecture sous la règle, même chose
    assert chercher() == attendu
    with db.pour_compte(dominique):
        assert db.recherche("motabsent") == [] and db.recherche_total("motabsent") == 0
    assert {d["id"] for d in db.recherche("kerberos")} == {public, prive, sien}   # travail interne : tout


def test_controle_passe_ne_compte_plus(base):
    """Pastille de Scolarité : un contrôle dont l'heure est passée sort de « À venir » et du compteur ; un devoir
    ou une évaluation sans heure (minuit à Paris) reste jusqu'au soir ; « Ma journée » garde tout le jour."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    maintenant = dt.datetime.now(ZoneInfo("Europe/Paris"))
    minuit = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)
    with db.connect() as c:
        for i, (genre, le) in enumerate([("evaluation", maintenant - dt.timedelta(seconds=30)),
                                         ("evaluation", minuit), ("evaluation", maintenant + dt.timedelta(hours=1)),
                                         ("devoir", minuit)]):
            c.execute("INSERT INTO pronote_evenements (id, genre, matiere, titre, le) VALUES (%s, %s, 'Maths', 't', %s)",
                      (f"cours:{i}", genre, le))
    assert [e["id"] for e in db.evenements_a_venir("evaluation", 7)] == ["cours:1", "cours:2"]
    assert db.nb_evaluations_proches() == 2
    assert [e["id"] for e in db.evenements_a_venir("devoir", 7)] == ["cours:3"]
    assert len(db.evenements_a_venir("evaluation", 7, meme_passes=True)) == 3


def test_tout_voir_ne_range_que_ses_matieres(base):
    """L'admin en « Tout voir » range SES matières : rien ne bouge chez les autres comptes."""
    invite = db.creer_compte("camille", "h", "invite", [])
    docs = {}
    for k in (1, invite):
        with db.pour_compte(k):
            docs[k] = db.creer(100 + k, "a.pdf")
            db.maj(docs[k], statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours")
            db.creer_note("VLAN", "trunk", "BTS2", "Réseaux")
            db.definir_formation("BTS2", "BTS SIO")
            db.fusionner_matieres("BTS2", ["Resx"], "Réseaux")       # une règle : Resx → Réseaux
            db.garder_distinctes("BTS2", ["Maths", "Algo"])
            db.rendre_matiere("BTS2", "Réseaux", True)
    with db.pour_compte(1, tout_voir=True):
        assert db.fusionner_matieres("BTS2", ["Réseaux"], "Réseaux et télécoms") == 1
        assert db.supprimer_regle("BTS2", "Resx") == 1
        assert db.oublier_distinctes() == 1
        db.definir_formation("BTS2", "")
    with db.pour_compte(invite):
        d = db.document(docs[invite])
        assert d["matiere"] == "Réseaux" and not d["a_ranger"]
        assert [n["matiere"] for n in db.notes()] == ["Réseaux"]
        assert db.matieres_regles() == {("BTS2", "Resx"): "Réseaux"} and len(db.formations()) == 1
        assert db.matieres_distinctes() and db.matieres_publiques() == {("BTS2", "Réseaux")}
    with db.pour_compte(1):
        assert db.document(docs[1])["matiere"] == "Réseaux et télécoms" and db.formations() == []


def test_renommer_une_matiere_emporte_notes_et_souvenirs(base):
    with db.pour_compte(1):
        for i, niveau in enumerate(("BTS1", "BTS2")):
            db.maj(db.creer(100 + i, "a.pdf"), statut="classe", niveau=niveau, matiere="Reseaux", type="Cours")
        n = db.creer_note("Trunk", "vlan", "BTS2", "Reseaux")
        db.note_copiee(n["id"], 700, n["maj_le"])
        db.souvenir_retenir(1, "quiz:5:3", "erreur", "confond trunk et access", "quiz", "Reseaux", 1, False)
        db.souvenir_retenir(1, "quiz-matiere:abc", "difficulte", "quiz réussis à 40 %", "quiz", "Reseaux", 2, False)
        rev = db.creer_revision("quiz", "VLAN", [], niveau="BTS2", matiere="Reseaux")
        db.reponses_quiz_noter(1, rev, [{"question": q, "juste": False, "matiere": "Reseaux", "notion": "VLAN"}
                                        for q in range(3)])
        db.fusionner_matieres("BTS2", ["Reseaux"], "Réseaux")
        apres = db.note(n["id"])
        assert apres["matiere"] == "Réseaux" and apres["maj_le"] == n["maj_le"]   # rangée, pas « modifiée à l'instant »
        assert [x["id"] for x in db.notes_a_copier()] == [n["id"]]                # sa copie .md change de dossier
        assert [p["matiere"] for p in db.points_faibles(1)] == ["Réseaux"]
        assert {s["matiere"] for s in db.souvenirs(1)} == {"Reseaux"}             # le BTS1 garde ce nom
        db.fusionner_matieres("BTS1", ["Reseaux"], "Réseaux")
        # La moyenne des quiz de l'ancien nom part : le prochain quiz la recalcule
        assert [(s["cle"], s["matiere"]) for s in db.souvenirs(1)] == [("quiz:5:3", "Réseaux")]


def test_effacer_un_compte_envoie_les_pdf_de_ses_fiches_a_la_corbeille(base):
    from claunote import supprimes
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(invite):
        a, b = db.creer_revision("fiche", "VLAN", []), db.creer_revision("fiche", "OSPF", [])
    db.maj_pdf_revision(a, 777)
    db.maj_pdf_revision(b, 778)
    db.maj_pdf_revision(db.creer_revision("fiche", "à l'admin", []), 779)
    with db.pour_compte(invite):
        supprimes.mettre_de_cote("revision", "OSPF", [("revisions", b)])
    db.supprimer_compte(invite)
    assert sorted(db.corbeille()) == [777, 778]


def test_relancer_une_campagne_remet_les_essais_a_zero(base):
    with db.connect() as c:
        k = c.execute("INSERT INTO campagnes (titre, statut, debut, fin) "
                      "VALUES ('Partiels', 'erreur', now(), now()) RETURNING id").fetchone()["id"]
    r = db.creer_revision("fiche", "VLAN", [])
    with db.connect() as c:
        c.execute("UPDATE revisions SET campagne_id = %s, statut = 'erreur', essais = 3 WHERE id = %s", (k, r))
    db.relancer_campagne(k)
    assert (db.revision(r)["statut"], db.revision(r)["essais"]) == ("en_attente", 0)


def test_tout_voir_ne_retire_pas_la_cle_d_un_autre(base):
    invite = db.creer_compte("camille", "h", "invite", [])
    with db.pour_compte(invite):
        db.ajouter_cle({"id": "k2", "cle_publique": b"x", "compteur": 0, "rp_id": "h"}, "iPhone")
    with db.pour_compte(1, tout_voir=True):
        db.supprimer_cle("k2", 1)
    assert len(db.cles_du_compte(invite)) == 1
    with db.pour_compte(invite):
        db.supprimer_cle("k2", invite)
    assert db.cles_du_compte(invite) == []


def test_noms_de_matieres_gardes_par_compte(base):
    """La liste gardée une minute par le site est celle du compte, jamais celle du visiteur d'avant."""
    from claunote import main
    a, b = (db.creer_compte(x, "h", "invite", ["bibliotheque"]) for x in ("camille", "dominique"))
    with db.pour_compte(a):
        db.creer(200, "x.pdf")
        with db.connect() as c:
            c.execute("UPDATE documents SET matiere = 'Réseaux'")
    main._matieres_cours.clear()
    for _ in range(2):   # B d'abord, puis A, puis B avec le cache de A
        with db.pour_compte(b):
            assert main.matiere_lisible("SISR - RESEAUX") == "Sisr - reseaux"
        with db.pour_compte(a):
            assert main.matiere_lisible("SISR - RESEAUX") == "Réseaux"
# --- Clés d'accès (empreinte, visage) : à qui elles sont, et quand elles tombent ---

MDP = "un-mot-de-passe-solide"


@pytest.fixture
def site(base, monkeypatch):
    """Le vrai site sur la vraie base ; renvoie l'identifiant de camille (invité)."""
    from claunote import auth, cles, comptes, main, verrou
    monkeypatch.setattr(verrou, "ACTIF", False)
    monkeypatch.setattr(verrou, "CONNEXION", False)
    monkeypatch.setenv("STOCKAGE", "local")
    monkeypatch.setattr(cles, "verifier_connexion", lambda *a, **k: 1)   # signature du téléphone : simulée
    comptes.oublier()
    monkeypatch.setattr(main.app.state, "secret", "x" * 20, raising=False)
    monkeypatch.setattr(main.app.state, "limiteur", auth.Limiteur(), raising=False)
    camille = db.creer_compte("camille", auth.hacher(MDP), "invite", ["bibliotheque", "notes"])
    db.maj_compte(1, hash=auth.hacher(MDP))
    for i in (1, camille):
        db.maj_compte(i, conditions_version=comptes.CONDITIONS_VERSION)
        with db.pour_compte(i):
            db.ajouter_cle({"id": f"cle-{i}", "cle_publique": b"k", "compteur": 0, "rp_id": "localhost"}, f"Clé de {i}")
    yield camille
    comptes.oublier()


def _entrer(identifiant=None, mdp=MDP):
    from fastapi.testclient import TestClient
    from claunote import main
    c = TestClient(main.app, base_url="http://localhost")
    if identifiant:
        r = c.post("/connexion", data={"utilisateur": identifiant, "mot_de_passe": mdp}, follow_redirects=False)
        assert r.status_code == 303
    return c


def _par_cle(c, cle):
    return c.post("/cles/connexion", json={"cle": {"id": cle}}).status_code


def test_nouveau_mot_de_passe_retire_les_cles_si_coche(site):
    c, nouveau, encore = _entrer("camille"), "nouveau-mdp-solide-2026", "encore-un-mdp-solide-42"
    case = c.get("/compte").text.split('name="retirer_cles"')[1].split(">")[0]
    assert "checked" in case                                   # coché d'office
    c.post("/compte", data={"actuel": MDP, "nouveau": nouveau, "confirmation": nouveau})   # décoché : gardées
    assert _par_cle(_entrer(), f"cle-{site}") == 200
    r = c.post("/compte", data={"actuel": nouveau, "nouveau": encore, "confirmation": encore, "retirer_cles": "1"})
    assert "Empreintes et visages retirés" in r.text and 'name="retirer_cles"' not in r.text
    assert _par_cle(_entrer(), f"cle-{site}") == 400 and _par_cle(_entrer(), "cle-1") == 200   # les siennes seulement


def test_lien_de_mot_de_passe_retire_les_cles(site):
    import re
    admin = _entrer("admin")
    assert f"Clé de {site}" in admin.get(f"/comptes/{site}").text   # l'admin voit les clés du compte
    jeton = re.search(r"[A-Z2-9]{5}(?:-[A-Z2-9]{5}){4}", admin.post(f"/comptes/{site}/mot-de-passe").text).group(0)
    _entrer().post("/invitation", data={"jeton": jeton, "mot_de_passe": "nouveau-mdp-solide-2026",
                                        "confirmation": "nouveau-mdp-solide-2026"})
    assert db.cles_du_compte(site) == [] and len(db.cles_du_compte(1)) == 1


def test_reinitialiser_l_admin_sur_la_vm_retire_ses_cles(site, monkeypatch):
    import runpy
    import sys
    monkeypatch.setattr(sys, "argv", ["auth", "reinitialiser"])
    with pytest.raises(SystemExit):
        runpy.run_module("claunote.auth", run_name="__main__")
    assert db.cles_du_compte(1) == [] and len(db.cles_du_compte(site)) == 1


def test_tout_voir_ne_melange_pas_les_cles(site):
    from claunote import comptes
    db.maj_compte(1, tout_voir=True)
    comptes.oublier()
    admin = _entrer("admin")
    page = admin.get("/compte").text
    assert "Clé de 1" in page and f"Clé de {site}" not in page
    admin.post(f"/cles/cle-{site}/supprimer")
    assert len(db.cles_du_compte(site)) == 1
    admin.post("/cles/cle-1/supprimer")
    assert db.cles_du_compte(1) == []


def test_cle_d_un_autre_compte_alors_qu_on_est_connecte(site):
    c = _entrer("camille")
    assert _par_cle(c, "cle-1") == 200 and "@admin" in c.get("/tes-donnees").text
    assert db.cles_du_compte(1)[0]["utilisee_le"]


def test_admin_avec_fin_d_acces_ne_compte_pas(base):
    import datetime as dt
    autre = db.creer_compte("dominique", "h", "admin", [])
    assert db.nb_admins_actifs(sauf=1) == 1
    db.maj_compte(autre, expire_le=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3))
    assert db.nb_admins_actifs(sauf=1) == 0


def test_bilan_compte_tous_les_echecs_de_connexion(base):
    with db.connect() as c:
        for t in [*db.TYPES_ECHEC, "restauration_echec", "connexion_ok"]:
            c.execute("INSERT INTO securite (type, gravite) VALUES (%s, 'attention')", (t,))
    assert db.securite_bilan()["echecs_7j"] == len(db.TYPES_ECHEC)


@pytest.mark.parametrize("deja_supprime", [False, True])
def test_compte_supprime_son_contenu_public_redevient_prive(base, deja_supprime):
    """À la suppression ; et au démarrage suivant pour un compte supprimé avant cette règle (entretien.sql)."""
    invite, autre = (db.creer_compte(n, "h", "invite", []) for n in ("camille", "dominique"))
    publics = {}
    for k in (invite, autre):
        with db.pour_compte(k):
            publics[k] = [db.creer(100 + k, "a.pdf"), db.creer(200 + k, "b.pdf")]
            db.maj(publics[k][0], statut="classe", niveau="BTS2", matiere="Réseaux", titre="VLAN")
            db.maj(publics[k][1], statut="classe", niveau="BTS2", matiere="Réseaux", titre="OSPF")   # public par sa matière
            db.rendre_matiere("BTS2", "Réseaux", True)
            db.creer_note("Trunk", "x", "BTS2", "Réseaux")
            db.creer_revision("fiche", "VLAN", [])
            with db.connect() as c:
                c.execute("INSERT INTO campagnes (titre, debut, fin) VALUES ('Bac blanc', now(), now())")
    with db.connect() as c:
        c.execute("UPDATE notes SET public = true; UPDATE revisions SET public = true; UPDATE campagnes SET public = true; "
                  "UPDATE documents SET public = true WHERE nom = 'a.pdf'")
        if deja_supprime:
            c.execute("UPDATE comptes SET actif = false, supprime_le = now() WHERE id = %s", (invite,))
    db.init() if deja_supprime else db.fermer_compte(invite)
    with db.connect() as c:
        for t in ("documents", "notes", "revisions", "campagnes"):
            assert {x["compte_id"] for x in c.execute(f"SELECT compte_id FROM {t} WHERE public").fetchall()} == {autre}, t  # noqa: S608
        assert [x["compte_id"] for x in c.execute("SELECT compte_id FROM matieres_publiques").fetchall()] == [autre]
        assert c.execute("SELECT count(*) AS n FROM documents WHERE compte_id = %s", (invite,)).fetchone()["n"] == 2


@pytest.mark.parametrize("coupe", [
    "UPDATE comptes SET actif = false WHERE id = %s",                       # désactivé (Sécurité du compte)
    "UPDATE comptes SET expire_le = now() - interval '1 day' WHERE id = %s",  # fin d'accès passée
])
def test_compte_desactive_ou_expire_cache_son_contenu_partage(base, coupe):
    """Désactiver un compte (ou sa fin d'accès passée) retire son contenu des « Partagés », comme la suppression ;
    rien n'est effacé : réactiver le compte le rend de nouveau visible."""
    camille = db.creer_compte("camille", "h", "invite", ["bibliotheque", "reviser", "notes"])
    dominique = db.creer_compte("dominique", "h", "invite", ["bibliotheque", "reviser", "notes"])
    with db.pour_compte(camille):
        doc = db.creer(300, "vlan.pdf")
        db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", titre="VLAN")
        assert db.changer_visibilite("documents", doc, True)
        note = db.creer_note("Trunk", "x", "BTS2", "Réseaux")["id"]
        assert db.changer_visibilite("notes", note, True)
        with db.connect() as c:
            rev = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, public) VALUES "
                            "('fiche', 'VLAN', %s, 'pret', true) RETURNING id", ([doc],)).fetchone()["id"]
    with db.pour_compte(dominique):                                   # compte actif : tout est bien partagé
        assert [d["nom"] for d in db.partages_documents()] == ["vlan.pdf"]
        assert [n["id"] for n in db.partages_notes()] == [note]
        assert [r["id"] for r in db.partages_revisions()] == [rev]
    with db.connect() as c:
        c.execute(coupe, (camille,))
    with db.pour_compte(dominique):                                  # compte coupé : plus rien de partagé
        assert db.partages_documents() == []
        assert db.document_partage(doc) is None
        assert db.partages_notes() == [] and db.note_partagee(note) is None
        assert db.partages_revisions() == [] and db.revision_partagee(rev) is None
    with db.connect() as c:                                           # réactivé : de nouveau visible (rien n'a été effacé)
        c.execute("UPDATE comptes SET actif = true, expire_le = NULL WHERE id = %s", (camille,))
    with db.pour_compte(dominique):
        assert [d["nom"] for d in db.partages_documents()] == ["vlan.pdf"]
        assert [n["id"] for n in db.partages_notes()] == [note]


def test_compte_coupe_ne_cache_pas_la_recherche_des_autres_ni_ne_reste_chez_l_admin(base):
    """La recherche globale choisit d'abord 40 éléments sans la règle de la base : ceux d'un compte coupé prenaient toutes
    les places, puis étaient cachés, et dominique ne trouvait plus sa propre note. Et l'admin en « Tout voir » voit sur
    « Partagés » la même chose que les autres : rien d'un compte coupé."""
    camille = db.creer_compte("camille", "h", "invite", ["bibliotheque", "reviser", "notes"])
    dominique = db.creer_compte("dominique", "h", "invite", ["bibliotheque", "reviser", "notes"])
    with db.pour_compte(camille), db.connect() as c:
        doc = db.creer(300, "vlan.pdf")
        db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", titre="VLAN")
        assert db.changer_visibilite("documents", doc, True)
        c.execute("INSERT INTO notes (titre, contenu, matiere, public) SELECT 'vlan vlan', 'vlan vlan', 'Réseaux', true FROM generate_series(1, 45)")
        c.execute("INSERT INTO revisions (doc_ids, genre, sujet, contenu, statut, public) "
                  "SELECT '{}', 'fiche', 'vlan vlan', 'vlan vlan', 'pret', true FROM generate_series(1, 45)")
        campagne = c.execute("INSERT INTO campagnes (titre, debut, fin, public) VALUES ('Partiel', current_date, current_date, true) "
                             "RETURNING id").fetchone()["id"]
    with db.pour_compte(dominique), db.connect() as c:
        note = c.execute("INSERT INTO notes (titre, contenu) VALUES ('Mon cours', 'un mot sur le vlan, parmi beaucoup d''autres') "
                         "RETURNING id").fetchone()["id"]
        rev = c.execute("INSERT INTO revisions (doc_ids, genre, sujet, contenu, statut) VALUES ('{}', 'fiche', 'Mon sujet', "
                        "'un mot sur le vlan, parmi beaucoup d''autres', 'pret') RETURNING id").fetchone()["id"]
    with db.connect() as c:
        c.execute("UPDATE comptes SET actif = false WHERE id = %s", (camille,))
    with db.pour_compte(dominique):
        assert list(db.global_lignes("note", db.global_mots("note", "vlan"))) == [note]
        assert list(db.global_lignes("revision", db.global_mots("revision", "vlan"))) == [rev]
    with db.pour_compte(1, tout_voir=True):
        assert db.document(doc)["nom"] == "vlan.pdf"          # il garde l'accès par ses propres pages
        assert db.partages_documents() == [] and db.document_partage(doc) is None and db.bibliotheque_partagee() == []
        assert camille not in {n["compte_id"] for n in db.partages_notes() + db.notes(publiques_des_autres=True)}
        assert camille not in {n["compte_id"] for n in db.notes_pour_question("vlan", None, None)}
        assert not any(m["publiques"] for m in db.notes_par_matiere().values())
        assert db.partages_revisions() == [] and db.partages_campagnes() == [] and db.campagne_partagee(campagne) == (None, [])


@pytest.mark.parametrize("coupe", ["actif = false", "expire_le = now() - interval '1 minute'"])
def test_la_base_elle_meme_cache_un_compte_coupe(base, coupe):
    """La règle de la base, sans les conditions redites dans db.py : bibliothèque, chat, « Réviser avec les cours partagés »
    et repères des fiches lisent ces tables sans les redire."""
    camille = db.creer_compte("camille", "h", "invite", ["bibliotheque", "reviser", "notes"])
    dominique = db.creer_compte("dominique", "h", "invite", ["bibliotheque", "reviser", "notes"])
    with db.pour_compte(camille), db.connect() as c:
        doc = db.creer(300, "vlan.pdf")
        db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", titre="VLAN")
        db.rendre_matiere("BTS2", "Réseaux", True)                     # public par sa matière, pas un par un
        c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, 0, 'vlan')", (doc,))
        c.execute("INSERT INTO notes (titre, contenu, public) VALUES ('VLAN', 'x', true)")
        campagne = c.execute("INSERT INTO campagnes (titre, debut, fin, public) VALUES ('Partiel', current_date, current_date, true) "
                             "RETURNING id").fetchone()["id"]
        rev = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, statut, campagne_id) VALUES ('cartes', 'VLAN', %s, 'pret', %s) "
                        "RETURNING id", ([doc], campagne)).fetchone()["id"]   # publique par sa campagne
        c.execute("INSERT INTO cartes (revision_id, recto, verso) VALUES (%s, 'r', 'v')", (rev,))

    def lus() -> dict:
        with db.pour_compte(dominique), db.partages(), db.connect() as c:
            return {t: c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"]  # noqa: S608
                    for t in ("documents", "passages", "notes", "campagnes", "revisions", "cartes")}
    assert set(lus().values()) == {1}, lus()
    with db.connect() as c:
        c.execute(f"UPDATE comptes SET {coupe} WHERE id = %s", (camille,))  # noqa: S608
    assert set(lus().values()) == {0}, lus()
    with db.connect() as c:
        c.execute("UPDATE comptes SET actif = true, expire_le = now() + interval '1 day' WHERE id = %s", (camille,))
    assert set(lus().values()) == {1}, lus()
