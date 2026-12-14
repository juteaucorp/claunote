"""Tags des cours sur une vraie base PostgreSQL : par compte, choix des cours d'une révision, passages du chat,
renommage dans une matière, file de l'IA (worker). Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE."""
import pytest

from claunote import agent, comptes, db, tags, worker
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _cours(kdrive_id: int, titre: str, texte: str = "", tags_: list[str] | None = None, compte: int | None = 1,
           matiere: str = "Réseaux", type_: str = "Cours") -> int:
    with db.pour_compte(compte):
        i = db.creer(kdrive_id, f"{titre}.pdf")
        db.maj(i, statut="classe", niveau="BTS2", matiere=matiere, type=type_, titre=titre, transcription=texte,
               resume=f"Résumé de {titre}")
        if tags_ is not None:
            db.poser_tags(i, tags_, manuel=False)
    return i


def test_tags_par_matiere_liste_filtree_et_separation_des_comptes(base):
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque", "organiser"])
    a = _cours(1, "IPsec", tags_=["Réseau", "VPN"])
    b = _cours(2, "OSPF", tags_=["Réseau", "Routage"], type_="TP")
    _cours(3, "Contrat", tags_=["Droit"], matiere="CEJM")
    c = _cours(4, "Chez Camille", tags_=["VPN"], compte=invite)
    with db.pour_compte(1):
        assert [(t["tag"], t["n"]) for t in db.tags_matiere("BTS2", "Réseaux")] == [("Réseau", 2), ("Routage", 1), ("VPN", 1)]
        assert [d["id"] for d in db.liste("BTS2", "Réseaux", "", "VPN")] == [a]
        assert [d["id"] for d in db.liste("BTS2", "Réseaux", "TP")] == [b]
        assert {d["id"] for d in db.liste("BTS2", "Réseaux")} == {a, b}
        assert db.matieres_avec_tags() == {("BTS2", "Réseaux"): 3, ("BTS2", "CEJM"): 1}
        assert set(db.tags_du_compte()) == {"Droit", "Réseau", "Routage", "VPN"}
        assert db.poser_tags(c, ["Pirate"]) is False                     # le cours d'un autre compte
    with db.pour_compte(1, tout_voir=True):                                # même avec « Tout voir »
        assert db.poser_tags(c, ["Pirate"]) is False
    with db.pour_compte(invite):
        assert [t["tag"] for t in db.tags_matiere("BTS2", "Réseaux")] == ["VPN"]
        assert db.renommer_tag("BTS2", "Réseaux", "VPN", "Tunnel") == 1
    with db.pour_compte(1):
        assert db.document(a)["tags"] == ["Réseau", "VPN"]                 # ses tags à lui ne bougent pas


def test_renommer_fusionner_retirer(base):
    a = _cours(1, "IPsec", tags_=["Réseaux", "VPN"])
    b = _cours(2, "OSPF", tags_=["Réseau", "Réseaux"])
    with db.pour_compte(1):
        assert db.renommer_tag("BTS2", "Réseaux", "Réseaux", "Réseau") == 2   # fusion : pas de doublon
        assert db.document(a)["tags"] == ["Réseau", "VPN"] and db.document(b)["tags"] == ["Réseau"]
        assert db.renommer_tag("BTS2", "Réseaux", "VPN", None) == 1
        assert db.document(a)["tags"] == ["Réseau"]


def test_revision_prend_d_abord_les_cours_du_tag_nomme(base):
    vpn1 = _cours(1, "IPsec", "Le tunnel chiffré", ["Réseau", "VPN"])
    vpn2 = _cours(2, "WireGuard", "Clés publiques", ["VPN"])
    autre = _cours(3, "Pare-feu", "Ouvrir le port du VPN sur le pare-feu", ["Cybersécurité"])
    _cours(4, "OSPF", "Aires et routeurs", ["Routage"])
    with db.pour_compte(1):
        ids = db.choisir_documents("BTS2", "Réseaux", "vpn")
        assert set(ids[:2]) == {vpn1, vpn2} and ids[2:] == [autre]          # le tag d'abord, puis le texte
        assert db.choisir_documents("BTS2", "Réseaux", "routage dynamique") != []   # tag seul, sans le mot exact
        assert db.choisir_documents("BTS2", "Réseaux", "vpn", limite=1) in ([vpn1], [vpn2])


def test_chat_remonte_les_passages_des_cours_du_tag(base):
    vpn = _cours(1, "IPsec", tags_=["VPN"])
    autre = _cours(2, "Pare-feu", tags_=["Cybersécurité"])
    with db.connect() as c:
        c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, 0, 'tunnel chiffré tunnel tunnel tunnel'), "
                  "(%s, 0, 'un tunnel pour administrer')", (autre, vpn))
    with db.pour_compte(1):
        sans = db.chercher_passages("tunnel", None, "BTS2", "Réseaux")
        avec = db.chercher_passages("tunnel", None, "BTS2", "Réseaux", tags=["VPN"])
    assert [p["document_id"] for p in sans] == [autre, vpn]
    assert [p["document_id"] for p in avec] == [vpn, autre]


def test_file_de_l_ia_et_tags_choisis_a_la_main(base, monkeypatch):
    invite = db.creer_compte("camille", "h", "invite", ["bibliotheque"])   # sans forfait Claude
    a = _cours(1, "IPsec")
    b = _cours(2, "OSPF")
    m = _cours(3, "Mes VLAN", tags_=["VLAN"])
    with db.pour_compte(1):
        db.poser_tags(m, ["VLAN"], manuel=True)
        assert db.nb_sans_tags("BTS2", "Réseaux") == 2
    _cours(4, "Chez Camille", compte=invite)
    groupes = db.matieres_a_etiqueter()
    assert {(g["compte_id"], g["matiere"], g["n"]) for g in groupes} == {(1, "Réseaux", 2), (invite, "Réseaux", 1)}

    appels = []

    def faux(niveau, matiere, docs, vocab):
        appels.append((matiere, [d["id"] for d in docs], vocab, agent.forfait_autorise()))
        assert "transcription" not in docs[0]
        return {a: ["Réseau", "VPN"]}                                        # rien pour OSPF
    monkeypatch.setattr(tags, "proposer", faux)
    monkeypatch.setattr(worker.CLAUDE, "disponible", lambda: True)
    monkeypatch.setattr(comptes, "peut_claude", lambda k: k == 1)
    worker.etiqueter_en_attente()
    assert appels == [("Réseaux", [a, b], [("VLAN", 1)], True)]              # le compte sans forfait attend
    with db.pour_compte(1):
        assert db.document(a)["tags"] == ["Réseau", "VPN"] and db.document(b)["tags"] == []
        assert db.document(b)["tags_le"] is not None                         # pas redemandé en boucle
        assert db.reproposer_tags("BTS2", "Réseaux") == 2                    # sauf les tags choisis à la main
        assert db.document(m)["tags_le"] is not None
        db.poser_tags(a, ["Tunnel"], manuel=True)                            # choisi à la main entre-temps…
        db.tags_proposes({a: ["Réseau"]}, [a])
        assert db.document(a)["tags"] == ["Tunnel"]                          # … l'IA n'y touche plus
