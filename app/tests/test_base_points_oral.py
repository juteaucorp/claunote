"""Points de fiche en répétition espacée et oral blanc, sur une vraie base PostgreSQL (voir test_base_comptes.py)."""
import datetime as dt

import pytest

from claunote import db, points, revision
from tests.test_base_comptes import URL, base  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

FICHE = """# RÉSEAUX — FICHE SYNTHÈSE
## 1. COMMUTATION
### VLAN [D1]
- **VLAN** : réseau logique isolé sur un même switch.
- **Trunk** : lien qui transporte plusieurs VLAN (802.1Q).
## 2. PIÈGES
- **Trunk** ≠ access
## 3. QUESTIONS
1. À quoi sert un VLAN ?
## RÉPONSES
1. À isoler des réseaux sur un même switch.
"""


def _voir(carte_id, note=0):
    k = db.carte(carte_id)
    db.maj_carte(carte_id, note, revision.repetition(k, note))


def test_points_de_fiche_suivis_une_fois_testes(base):  # noqa: F811
    doc = db.creer(100, "vlan.pdf")
    fiche = db.creer_revision("fiche", "Réseaux : VLAN", [doc])
    db.maj_revision(fiche, "pret", contenu=FICHE)
    assert db.points_fiche(fiche) == {"total": 0, "vus": 0, "a_revoir": 0}
    assert db.synchroniser_points(fiche, points.extraire(FICHE)) == 3
    # Jamais testés : rien ne revient tout seul (ni pastille, ni rappel, ni paquet)
    assert db.nb_cartes_a_revoir() == 0 and db.a_revoir_detail() == {"cartes": 0, "points": 0}
    assert db.paquets() == [] and db.prochaine_carte() is None
    # La session de la fiche les propose tous, même avec une limite de nouvelles cartes
    assert db.nb_cartes_a_revoir(fiche) == 3
    oublie = db.prochaine_carte(fiche)
    _voir(oublie["id"], 0)   # « À revoir » : revient dans quelques minutes
    assert db.a_revoir_detail() == {"cartes": 0, "points": 1}
    assert db.nb_cartes_a_revoir() == 1 and db.prochaine_carte()["id"] == oublie["id"]
    assert [p["genre"] for p in db.paquets()] == ["fiche"] and db.paquets()[0]["a_revoir"] == 1
    assert db.points_fiche(fiche) == {"total": 3, "vus": 1, "a_revoir": 1}
    # Anki : les points de fiche ne partent pas avec « tout exporter »
    assert db.cartes() == []

    # Fiche modifiée : le point gardé garde sa progression, le point disparu part, le nouveau arrive
    nouvelle = FICHE.replace("- **Trunk** : lien qui transporte plusieurs VLAN (802.1Q).",
                             "- **Native VLAN** : VLAN non étiqueté d'un trunk.")
    db.synchroniser_points(fiche, points.extraire(nouvelle))
    rectos = {k["recto"]: k for k in db.cartes(fiche)}
    assert "Native VLAN" in rectos and not any(r.startswith("Trunk") for r in rectos)
    assert rectos[oublie["recto"]]["vue_le"] is not None

    # Fiche archivée : ses points ne reviennent plus
    db.archiver([fiche])
    assert db.a_revoir_detail() == {"cartes": 0, "points": 0}


def test_flashcards_et_points_comptes_a_part(base):  # noqa: F811
    doc = db.creer(100, "ports.pdf")
    paquet = db.creer_revision("cartes", "Ports", [doc])
    db.maj_revision(paquet, "pret", contenu="[]")
    db.creer_cartes(paquet, [{"recto": f"Port {i} ?", "verso": str(i)} for i in range(4)])
    fiche = db.creer_revision("fiche", "VLAN", [doc])
    db.maj_revision(fiche, "pret", contenu=FICHE)
    db.synchroniser_points(fiche, points.extraire(FICHE))
    for k in db.cartes(fiche)[:2]:
        _voir(k["id"], 0)
    assert db.a_revoir_detail(nouvelles_max=3) == {"cartes": 3, "points": 2}
    assert db.nb_cartes_a_revoir(nouvelles_max=3) == 5


def test_oral_blanc_reponses_rendu_et_relance(base):  # noqa: F811
    doc = db.creer(100, "dhcp.pdf")
    oral = db.creer_revision("oral", "Réseaux : DHCP", [doc])
    contenu = '{"accueil": "Bonjour", "questions": [{"question": "Expliquez DHCP.", "attendu": ["DORA"], "relance": "Et le bail ?", "source": "D1"}]}'
    db.maj_revision(oral, "pret", contenu=contenu)
    assert db.oral_reponse(oral, 0, {"texte": "DORA", "relance": "", "duree": 40})
    assert db.oral_reponse(oral, 0, {"texte": "Discover Offer Request Ack", "relance": "8 jours", "duree": 70})
    assert db.revision(oral)["oral"]["reponses"]["0"]["texte"] == "Discover Offer Request Ack"
    assert db.oraux_a_corriger() == []
    suivi = db.revision(oral)["oral"]
    db.maj_oral(oral, {**suivi, "statut": "a_corriger"})
    assert [r["id"] for r in db.oraux_a_corriger()] == [oral]
    assert not db.oral_reponse(oral, 0, {"texte": "trop tard"})   # rendu : plus de modification
    le = dt.datetime.now(dt.timezone.utc).isoformat()
    db.maj_oral(oral, {**suivi, "statut": "corrige", "correction": {"note": 14}, "passages": [{"le": le, "note": 14}]})
    assert db.oraux_a_corriger() == []
    # Nouvelles questions : réponses effacées, les notes des passages restent ; pas de PDF à copier
    db.relancer_revision(oral)
    assert db.revision(oral)["oral"]["correction"] == {"note": 14}   # gardée tant que les nouvelles n'existent pas
    db.maj_revision(oral, "pret", contenu=contenu)
    assert db.revision(oral)["oral"] == {"passages": [{"le": le, "note": 14}]}
    assert oral not in [r["id"] for r in db.revisions_sans_pdf()]
    # Une fiche n'est jamais touchée par les fonctions de l'oral
    fiche = db.creer_revision("fiche", "VLAN", [doc])
    db.maj_oral(fiche, {"statut": "a_corriger"})
    assert not db.oral_reponse(fiche, 0, {"texte": "x"}) and db.revision(fiche)["oral"] is None
