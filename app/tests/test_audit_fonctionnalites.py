"""Audit des interactions entre fonctionnalités : régressions des bugs corrigés (comptes × Pronote × notifications,
notes × révisions, etc.)."""
import json

import pytest

from claunote import alertes, db
from tests.test_alertes import LUNDI, SEMAINE, VENDREDI, cours, envoyees, note, releve
from tests.test_base_comptes import URL, base  # noqa: F401  (vraie base PostgreSQL jetable, si CLAUNOTE_TEST_DB)
from tests.test_site import anonyme, client  # noqa: F401

pg = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


@pytest.fixture
def file_alertes(monkeypatch):
    """File de notifications et état en mémoire (comme tests/test_alertes.py)."""
    b = {"etat": {}, "file": {}, "abos": [{"endpoint": "x"}]}
    monkeypatch.setattr(db, "etat_valeur", lambda k: b["etat"].get(k))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: b["etat"].update({k: v}))
    monkeypatch.setattr(db, "abonnements", lambda: b["abos"])
    monkeypatch.setattr(db, "notification_connue", lambda cle: cle in b["file"])

    def notifier(cle, titre, corps="", url="/", statut="attente"):
        if cle in b["file"]:
            return False
        b["file"][cle] = {"titre": titre, "corps": corps, "statut": statut}
        return True
    monkeypatch.setattr(db, "notifier", notifier)
    monkeypatch.setattr(db, "notifications_par_prefixe", lambda prefixe, heures=72, compte_id="actuel": [
        {"cle": k, **v} for k, v in b["file"].items() if k.startswith(prefixe)])
    return b


# --- Alertes Pronote : deux élèves de la même classe ----------------------------------------------------

def test_alerte_cours_modifie_chez_deux_eleves_de_la_meme_classe(file_alertes):
    """Les clés « edt: » étaient les mêmes pour deux comptes (même cours, même changement) : unique dans toute la
    base, la notification du premier compte empêchait celle du second."""
    r = releve(*SEMAINE)
    modifie = [cours(LUNDI, 8, salle="C10"), *SEMAINE[1:]]
    for compte in (None, 7):
        with db.pour_compte(compte):
            alertes.suivre_cours(r["cours"], r["du"], r["au"], VENDREDI, cle=f"releve{compte}")
            alertes.suivre_cours(modifie, r["du"], r["au"], VENDREDI, cle=f"releve{compte}")
    assert envoyees(file_alertes) == ["Changement de salle : SISR - RESEAUX"] * 2
    cles = list(file_alertes["file"])
    assert not cles[0].endswith("@7") and cles[1] == cles[0] + "@7"   # l'admin d'origine garde ses clés d'avant


def test_nouvelle_note_chez_deux_eleves_de_la_meme_classe(file_alertes):
    """Même devoir, même barème, même jour : la clé « note: » prise par le premier compte faisait croire au second
    que sa note était déjà connue (aucune alerte, jamais)."""
    for compte in (None, 7):
        with db.pour_compte(compte):
            alertes.suivre_notes({"periode": "S1", "notes": []})                      # premier passage
            alertes.suivre_notes({"periode": "S1", "notes": [note("CEJM", 14)]})
    assert envoyees(file_alertes) == ["Nouvelle note en CEJM"] * 2


def test_alertes_pronote_d_un_invite_selon_ses_reglages(file_alertes):
    """Les alertes du Pronote d'un invité suivaient les réglages de l'admin d'origine, pas les siens."""
    file_alertes["etat"]["notifications"] = json.dumps({"pronote": True})       # l'admin d'origine : oui
    file_alertes["etat"]["notifications:7"] = json.dumps({"pronote": False})    # l'invité : non
    r = releve(*SEMAINE)
    with db.pour_compte(7):
        alertes.suivre_cours(r["cours"], r["du"], r["au"], VENDREDI)
        alertes.suivre_cours([cours(LUNDI, 8, salle="C10"), *SEMAINE[1:]], r["du"], r["au"], VENDREDI)
    assert envoyees(file_alertes) == []


# --- Révisions : formulaire abîmé ------------------------------------------------------------------------

def test_revision_date_ou_cours_illisible_400_et_pas_500(client):
    """Une date d'évaluation ou un numéro de cours illisible faisaient planter la page (erreur 500)."""
    r = client.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux", "date_eval": "31/12/2026"})
    assert r.status_code == 400
    r = client.post("/reviser", data={"genre": "fiche", "doc_id": "abc"})
    assert r.status_code == 404


def test_archives_retour_jamais_hors_du_site(client, monkeypatch):
    """« retour » des actions d'archives : « /\\site.fr » passait (le navigateur le lit comme //site.fr)."""
    monkeypatch.setattr(db, "garder", lambda *a, **k: None)
    for retour, attendu in (("/\\evil.example", "/archives"), ("/\t/evil.example", "/archives"),
                            ("/reviser#deja", "/reviser#deja")):
        r = client.post("/archives/garder", data={"cle": "revision:1", "retour": retour}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == attendu


# --- Agenda Pronote : la même évaluation chez deux comptes -------------------------------------------------

@pg
def test_preparer_une_evaluation_ne_touche_que_la_sienne(base):
    """Deux élèves de la même classe ont la même évaluation (même id, tiré du contenu). Avec « Tout voir », l'admin
    lisait celle d'un autre et liait SA révision aux deux évaluations."""
    invite = db.creer_compte("camille", "h", "invite", ["agenda"])
    with db.connect() as c:
        for compte in (1, invite):
            c.execute("INSERT INTO pronote_evenements (id, genre, matiere, titre, le, compte_id) "
                      "VALUES ('cours:x', 'evaluation', 'MATHS', 'DS', now() + interval '2 days', %s)", (compte,))
    with db.pour_compte(1, tout_voir=True):
        rev = db.creer_revision("fiche", "Maths", [])
        assert db.evenement("cours:x")["compte_id"] == 1
        db.lier_revision("cours:x", rev)
    with db.pour_compte(invite):
        assert db.evenement("cours:x")["revision_id"] is None
    with db.pour_compte(1):
        assert db.evenement("cours:x")["revision_id"] == rev


# --- « Voir en tant que » × page cachée Vigie ----------------------------------------------------------------

def test_apercu_page_vigie_ne_debloque_rien_pour_le_compte_regarde(client, faux_comptes, monkeypatch):
    """Pendant un aperçu (base en lecture seule), la page cachée débloquait le style Vigie du compte regardé :
    une écriture refusée par la base, donc une erreur 500."""
    from claunote import apparence, auth
    i = faux_comptes.creer_compte("camille", auth.hacher("un-mot-de-passe-solide"), "invite", ["actualites"])
    debloques = []
    monkeypatch.setattr(apparence, "debloquer_vigie", lambda compte: debloques.append(compte["id"]) or True)
    assert client.post(f"/comptes/{i}/apercu", follow_redirects=False).status_code == 303
    r = client.get("/actualites/vigie")
    assert r.status_code == 200 and debloques == []


# --- Notes × cours × copie kDrive -------------------------------------------------------------------------

@pg
def test_note_libre_liee_a_un_cours_recopiee_dans_le_dossier_de_sa_matiere(base):
    """Une note sans matière rattachée à un cours prend la matière du cours ; sa copie kDrive restait dans
    Notes/Libres (seul maj_le, inchangé ici, déclenchait une nouvelle copie)."""
    d = db.creer(1, "vlan.pdf")
    db.maj(d, statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours", titre="VLAN")
    with db.pour_compte(1):
        n = db.creer_note("Idées", "trunk")
    db.note_copiee(n["id"], 555, n["maj_le"])
    assert db.notes_a_copier() == []
    with db.pour_compte(1):
        assert db.lier_note(n["id"], d, "BTS2", "Réseaux")
        assert db.note(n["id"])["maj_le"] == n["maj_le"]          # l'éditeur ouvert ailleurs n'est pas en conflit
    assert [(x["id"], x["matiere"], x["kdrive_id"]) for x in db.notes_a_copier()] == [(n["id"], "Réseaux", 555)]
    db.note_copiee(n["id"], 556, n["maj_le"])
    with db.pour_compte(1):
        assert db.lier_note(n["id"], None)                        # détachée : garde sa matière, rien à recopier
    assert db.notes_a_copier() == []
