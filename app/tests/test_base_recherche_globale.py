"""Recherche globale sur une vraie base PostgreSQL : visibilité par compte (les siens + les publics, ses propres
Actualités), sens calculé par le worker (vecteurs recopiés entre fils en miroir), rien d'un autre compte affiché.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import datetime as dt

import pytest

from claunote import db, index, local, recherche, ressources
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _v(*poids: float) -> list[float]:
    """Vecteur de 768 dimensions : les premiers axes donnés, le reste à zéro (un « sens » facile à comparer)."""
    return list(poids) + [0.0] * (768 - len(poids))


def _vieillir_notes():
    with db.connect() as c:
        c.execute("UPDATE notes SET maj_le = now() - interval '10 minutes'")


def _revision(sujet: str, contenu: str, public: bool = False) -> int:
    i = db.creer_revision("fiche", sujet, [])
    with db.connect() as c:
        c.execute("UPDATE revisions SET statut = 'pret', contenu = %s, public = %s WHERE id = %s", (contenu, public, i))
    return i


def _article(compte_id: int, cle: str, titre: str, extrait: str = "") -> int:
    with db.pour_compte(compte_id):
        flux_id = db.flux_ajouter(f"https://ex.fr/{compte_id}/feed", "Ex", "ex.fr")
        db.articles_ajouter(flux_id, [{"cle": cle, "lien": f"https://ex.fr/{cle}", "titre": titre, "extrait": extrait,
                                       "publie_le": dt.datetime.now(dt.timezone.utc)}], annonce=False)
        with db.connect() as c:
            return c.execute("SELECT id FROM articles WHERE cle = %s AND compte_id = %s", (cle, compte_id)).fetchone()["id"]


def test_mots_les_siens_et_les_publics_jamais_le_prive_des_autres(base):
    invite = db.creer_compte("camille", "h", "invite", ["notes", "reviser"])
    with db.pour_compte(1):
        a_moi = db.creer_note("VLAN", "le trunk 802.1Q transporte plusieurs VLAN", "BTS2", "Réseaux")["id"]
        ma_fiche = _revision("VLAN et trunk", "## VLAN\nUn trunk transporte plusieurs VLAN.")
    with db.pour_compte(invite):
        publique = db.creer_note("Trunk", "trunk et VLAN natif", "BTS2", "Réseaux")["id"]
        with db.connect() as c:
            c.execute("UPDATE notes SET public = true WHERE id = %s", (publique,))
        privee = db.creer_note("Secret", "mon trunk à moi", "BTS2", "Réseaux")["id"]
        fiche_publique = _revision("Trunk partagé", "Le trunk en bref.", public=True)
        fiche_privee = _revision("Trunk privé", "Mon trunk privé.")
    with db.pour_compte(1):
        notes = db.global_mots("note", "trunk")
        assert set(notes) == {a_moi, publique} and privee not in notes
        assert set(db.global_mots("revision", "trunk")) == {ma_fiche, fiche_publique}
        # Une question tapée en entier : au moins l'un des mots importants suffit
        assert a_moi in db.global_mots("note", "à quoi sert un trunk dans un réseau ?")
        assert db.global_mots("note", "100% ' ) |") == [] and db.global_mots("note", "") == []
        # Même avec un identifiant volé, la ligne privée d'un autre ne s'affiche pas
        lignes = db.global_lignes("note", [a_moi, publique, privee], "trunk")
        assert set(lignes) == {a_moi, publique} and lignes[publique]["auteur"] == "camille"
        assert "<b>" in lignes[a_moi]["extrait"]
        assert set(db.global_lignes("revision", [ma_fiche, fiche_publique, fiche_privee], "trunk")) == {ma_fiche, fiche_publique}
    with db.pour_compte(1, tout_voir=True):   # « Tout voir » ne mélange pas le privé des autres à sa recherche
        assert privee not in db.global_mots("note", "trunk")


def test_sens_calcule_par_le_worker_et_cherche(base, monkeypatch):
    if not db.sens_global_possible():
        pytest.skip("pgvector absent")
    invite = db.creer_compte("camille", "h", "invite", ["notes", "actualites"])
    with db.pour_compte(1):
        note = db.creer_note("OSPF", "protocole de routage à état de liens", "BTS2", "Réseaux")["id"]
        fiche = _revision("Routage dynamique", "RIP, OSPF, EIGRP")
    with db.pour_compte(invite):
        privee = db.creer_note("Routage", "ma note privée sur OSPF")["id"]
    _vieillir_notes()
    a1 = _article(1, "ex.fr/ospf", "Une faille dans OSPF", "routeurs Cisco")
    a2 = _article(invite, "ex.fr/ospf", "Une faille dans OSPF", "routeurs Cisco")   # même article, fil en miroir
    a3 = _article(1, "ex.fr/meteo", "Il pleut à Angers")
    calcules = []

    def faux_vecteurs(textes):
        calcules.extend(textes)
        return [_v(1, 0.1) if "OSPF" in t or "Routage" in t else _v(0, 1) for t in textes]
    monkeypatch.setattr(local, "vecteurs", faux_vecteurs)
    monkeypatch.setattr(ressources, "sature", lambda: False)
    monkeypatch.setattr(index, "_articles", {"apres": None, "purge": 0.0})
    monkeypatch.setitem(index._refus, "dimension", False)
    assert index.vectoriser_global() == 6
    assert sum("faille dans OSPF" in t for t in calcules) == 1    # recopié pour le fil en miroir, pas recalculé
    assert index.vectoriser_global() == 0                         # rien de changé : rien à refaire
    with db.pour_compte(1):
        db.maj_note(note, None, contenu="OSPF : aires, LSA, Dijkstra")
    _vieillir_notes()
    assert index.vectoriser_global() == 1                         # la note a changé : son sens est recalculé
    with db.pour_compte(1):
        assert [i for i, _ in db.global_sens("note", _v(1, 0.1))] == [note]          # pas la note privée de camille
        assert [i for i, _ in db.global_sens("revision", _v(1, 0.1))] == [fiche]
        sens = db.global_sens("article", _v(1, 0.1))
        assert [i for i, _ in sens][0] == a1 and a2 not in [i for i, _ in sens]    # ses articles seulement
        assert sens[0][1] < 0.01 and dict(sens)[a3] > 0.5
        trouves, n = recherche.chercher("actualites", "routage", _v(1, 0.1))
        assert [t["id"] for t in trouves] == [a1] and trouves[0]["par_sens"] and n == 1
    with db.pour_compte(invite):
        assert privee in [i for i, _ in db.global_sens("note", _v(1, 0.1))]
        assert [i for i, _ in db.global_sens("article", _v(1, 0.1))] == [a2]
    with db.connect() as c:                                       # un élément effacé emporte son vecteur
        c.execute("DELETE FROM notes WHERE id = %s", (note,))
        assert c.execute("SELECT count(*) AS n FROM sens_notes WHERE note_id = %s", (note,)).fetchone()["n"] == 0


def test_vecteurs_refuses_par_la_base_on_arrete(base, monkeypatch):
    if not db.sens_global_possible():
        pytest.skip("pgvector absent")
    with db.pour_compte(1):
        db.creer_note("OSPF", "routage")
    _vieillir_notes()
    monkeypatch.setattr(local, "vecteurs", lambda textes: [[0.5] * 384 for _ in textes])   # autre modèle, autre taille
    monkeypatch.setattr(ressources, "sature", lambda: False)
    monkeypatch.setitem(index._refus, "dimension", False)
    assert index.vectoriser_global() == 0 and index._refus["dimension"] is True


def test_passages_par_le_sens_sans_perte_a_plusieurs_comptes(base):
    """Les passages d'un autre compte, même plus proches, ne prennent pas la place des siens (l'index des vecteurs
    rend les plus proches de tous les comptes). Assez de cours pour que la base se serve de l'index si elle peut."""
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])
    with db.connect() as c:
        for compte, ecart in ((1, 0.0), (invite, 0.2)):
            c.execute("""INSERT INTO documents (kdrive_id, nom, statut, niveau, matiere, transcription, compte_id)
                         SELECT %(k)s * 10000 + i, 'cours ' || i, 'classe', 'BTS2', 'Réseaux', 'x', %(k)s
                         FROM generate_series(1, 1500) i""", {"k": compte})
            c.execute("""INSERT INTO passages (document_id, rang, texte, vecteur)
                         SELECT id, 0, 'passage', (ARRAY[1, %s + (id %% 1500) / 10000.0] || array_fill(0, ARRAY[766]))::vector
                         FROM documents WHERE compte_id = %s""", (ecart, compte))
        c.execute("ANALYZE passages, documents")
    with db.pour_compte(invite):
        trouves = db.chercher_passages("", _v(1.0), limite=25)
    assert len(trouves) == 25 and {t["compte_id"] for t in trouves} == {invite}
def test_sens_calcule_plus_tard_avec_le_titre_du_cours(base, monkeypatch):
    if not db.vecteurs_possibles():
        pytest.skip("pgvector absent")
    with db.pour_compte(1):
        doc = db.creer(1, "scan.pdf")
        db.maj(doc, statut="classe", titre="TP VLAN")
        db.remplacer_passages(doc, ["Brancher le câble."])   # indexé sans le modèle d'embeddings
    vus = []
    monkeypatch.setattr(local, "vecteurs", lambda textes: vus.extend(textes) or [_v(1) for _ in textes])
    monkeypatch.setattr(ressources, "sature", lambda: False)
    monkeypatch.setitem(index._refus, "dimension", False)
    assert index.vectoriser() == 1 and vus == ["TP VLAN\nBrancher le câble."]   # comme indexer
