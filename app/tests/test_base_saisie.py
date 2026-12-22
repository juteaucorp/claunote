"""Contrôles et devoirs ajoutés à la main, sur une vraie base et par les vraies pages : jamais effacés ni doublés par la
synchronisation, comptés partout, à chacun les siens. Base jetable : CLAUNOTE_TEST_DB (voir test_base_comptes.py)."""
import datetime as dt
import re

import pytest

from claunote import db, notifications, pronote, saisie, supprimes
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
P = pronote.PARIS
ORIGINE = {"origin": "http://localhost"}


def dans(jours, heure=0, minute=0):
    return dt.datetime.combine(dt.datetime.now(P).date() + dt.timedelta(days=jours), dt.time(heure, minute), P)


def ajouter(genre="evaluation", matiere="Réseaux", titre="Contrôle VLAN", jours=3, description=""):
    champs = {"genre": genre, "matiere": matiere, "titre": titre, "description": description, "le": dans(jours)}
    return saisie.PREFIXE + saisie.ajouter(saisie.nouvel_ident(), champs)


def synchro(controles=(), devoirs=()):
    """Une synchronisation Pronote qui a tout reçu : ce qui n'est plus chez Pronote est effacé ici."""
    evs = pronote.evenements({"controles": [{"debut": le.isoformat(), "matiere": m, "notes": t} for m, le, t in controles],
                              "devoirs": [{"matiere": m, "pour_le": le.isoformat(), "description": t, "fait": False} for m, le, t in devoirs]})
    db.enregistrer_pronote(evs, dans(0), ["cours:", "devoir:"], None, None)


def test_la_synchro_n_efface_ni_ne_double(base):  # noqa: F811
    with db.pour_compte(1):
        i, d = ajouter(description="chapitre 3"), ajouter("devoir", "Anglais", "Lettre")
        synchro()   # Pronote n'annonce rien : rien n'est perdu
        assert {e["id"] for e in db.evenements_a_venir(None, 30)} == {i, d}
        for _ in range(2):   # puis il annonce le même, deux fois de suite
            synchro([("SISR - RESEAUX", dans(3, 8, 10), "Salle B12")])
            [e] = db.evenements_a_venir("evaluation", 30)
            assert (e["id"], e["titre"], e["description"], e["le"]) == (i, "Contrôle VLAN", "chapitre 3", dans(3, 8, 10))
            assert e["pronote"][0]["description"] == "Salle B12" and db.nb_evaluations_proches() == 1
        synchro()   # Pronote le retire : la saisie reste, sans l'heure
        [e] = db.evenements_a_venir("evaluation", 30)
        assert e["id"] == i and e["le"] == dans(3) and "pronote" not in e


def test_heure_passee_de_pronote_vaut_pour_la_saisie(base, monkeypatch):  # noqa: F811
    with db.pour_compte(1):
        ajouter(jours=0)
        assert db.nb_evaluations_proches() == 1                      # sans heure : jusqu'au soir
        synchro([("RESEAUX", dans(0, 0, 1), "")])
        passe = dt.datetime.now(P) > dans(0, 0, 1)
        assert db.nb_evaluations_proches() == (0 if passe else 1)       # à 0 h 01 : passé
        assert len(db.evenements_a_venir("evaluation", 1, meme_passes=True)) == 1


def test_faite_ne_compte_plus_mais_reste_visible(base):  # noqa: F811
    with db.pour_compte(1):
        i = ajouter(jours=1)
        assert notifications.rappel_du_jour(dans(0).date())[0] == "Contrôle de Réseaux demain"
        jour = dans(0).date(), dans(5).date()
        assert [e["id"] for e in db.evenements_entre(*jour)] == [i]
        assert db.maj_saisie(i, fait=True)
        assert db.nb_evaluations_proches() == 0 and db.evenements_entre(*jour) == []
        assert notifications.rappel_du_jour(jour[0]) is None and pronote.preparer_a_venir() == []
        assert db.evenements_a_venir("evaluation", 30)[0]["fait"]


def test_programme_jours_de_paris_inclus(base):  # noqa: F811
    with db.pour_compte(1):
        a, b, _ = ajouter(jours=2), ajouter(jours=4), ajouter(jours=5)
        assert [e["id"] for e in db.evenements_entre(dans(2).date(), dans(4).date())] == [a, b]


def test_notifications_pas_de_nouveau_controle_pour_ce_qu_on_a_saisi(base, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "abonnements_de", lambda i: [{"endpoint": "x"}])
    with db.pour_compte(1):
        notifications.apres_synchro_pronote(compte_id=1)   # premier passage : rien ne sonne
        ajouter()
        synchro([("SISR - RESEAUX", dans(3, 8), ""), ("ANGLAIS", dans(4, 9), "")])
        notifications.apres_synchro_pronote(compte_id=1)
    with db.connect() as c:
        lignes = c.execute("SELECT titre, statut FROM notifications WHERE cle LIKE 'nouvelle:%' ORDER BY titre").fetchall()
    assert [(x["titre"], x["statut"]) for x in lignes] == [("Nouveau contrôle : ANGLAIS", "attente"),
                                                           ("Nouveau contrôle : SISR - RESEAUX", "ignore")]


def test_matin_du_controle(base):  # noqa: F811
    with db.pour_compte(1):
        ajouter(jours=0)
        [(_, titre, texte, page)] = notifications._controles_du_jour(dans(0, 7, 30))
        assert (titre, texte, page) == ("Réseaux aujourd'hui", "Contrôle VLAN", "/agenda")


def test_preparer_garde_la_fiche_de_part_et_d_autre(base):  # noqa: F811
    with db.pour_compte(1):
        for n, titre in enumerate(("Les VLAN", "OSPF")):
            doc = db.creer(n + 1, titre)
            db.maj(doc, statut="classe", niveau="BTS2", matiere="Réseaux", type="Cours", titre=titre, transcription=titre)
        i = ajouter(titre="Contrôle sur les VLAN")
        rev = pronote.preparer(db.evenement(i))
        fiche = db.revision(rev)
        assert fiche["doc_ids"] == [1] and "VLAN" in fiche["sujet"]
        synchro([("SISR - RESEAUX", dans(3, 8), "")])
        assert db.evenements_a_venir("evaluation", 30)[0]["revision_id"] == rev
        # Fiche préparée depuis Pronote avant la saisie : retrouvée, pas refaite
        db.maj_saisie(i, titre="x")
        with db.connect() as c:
            c.execute("UPDATE pronote_evenements SET revision_id = CASE WHEN id = %s THEN NULL ELSE %s END", (i, rev))
        assert db.evenement(i)["revision_id"] == rev


def test_supprimee_puis_remise_meme_si_sa_fiche_a_disparu(base):  # noqa: F811
    with db.pour_compte(1):
        doc = db.creer(1, "VLAN")
        i, rev = ajouter(), db.creer_revision("fiche", "VLAN", [doc])
        db.lier_revision(i, rev)
        sid = supprimes.mettre_de_cote("saisie", "Contrôle VLAN", [("pronote_evenements", i)])
        assert db.saisie(i) is None and [e["genre_affiche"] for e in supprimes.liste()] == ["Échéance"]
        db.supprimer_revision(rev)
        assert supprimes.restaurer(sid) == "/agenda"
        assert db.saisie(i)["titre"] == "Contrôle VLAN" and db.saisie(i)["revision_id"] is None


# --- Par les pages ------------------------------------------------------------------------------------------

def _formulaire(c, **k):
    ident = re.search(r'name="ident" value="(\w+)"', c.get("/agenda/saisie").text).group(1)
    return {"ident": ident, "genre": "evaluation", "matiere": "maths", "date": dans(6).date().isoformat(),
            "titre": "Suites & <b>limites</b>", "description": "", **k}


def test_parcours_sans_pronote(demo, monkeypatch):  # noqa: F811
    """Compte sans Pronote : la page sert, on ajoute, modifie, coche, supprime et remet. Double envoi : une seule ligne."""
    monkeypatch.setattr(pronote.Client, "etat", lambda self: {"connecte": False})
    k = demo["camille"]
    with parcours.client("camille") as c:
        with db.pour_compte(k), db.connect() as cx:
            cx.execute("DELETE FROM pronote_evenements")
            cx.execute("DELETE FROM pronote_notes")
            cx.execute("DELETE FROM pronote_documents")
        page = c.get("/agenda")
        assert page.status_code == 200 and "Rien de prévu" in page.text and "Relier Pronote" in page.text
        assert 'data-vue="notes"' not in page.text and page.text.index("Ajouter</a>") < page.text.index("Relier Pronote")
        f = _formulaire(c)
        for _ in range(2):
            r = c.post("/agenda/saisie", data=f, headers=ORIGINE)
            assert r.status_code == 303 and "claunote_fait" in r.headers["set-cookie"]
        assert c.post("/agenda/saisie", data={**f, "titre": "Un autre"}, headers=ORIGINE).status_code == 303   # « Retour », puis autre chose
        with db.pour_compte(k):
            evs = db.evenements_a_venir("evaluation", 30)
        assert sorted(e["titre"] for e in evs) == ["Suites & <b>limites</b>", "Un autre"]
        assert {e["matiere"] for e in evs} == {"Mathématiques"}   # « maths » → le nom de ses cours
        page = c.get("/agenda").text
        assert "Suites &amp; &lt;b&gt;limites" in page and "tes cours&nbsp;: Mathématiques" in page
        assert "Suites &amp;" in c.get("/reviser").text
        adresse = f"/agenda/saisie/{f['ident']}"
        assert 'value="Suites &amp; ' in c.get(adresse).text
        r = c.post(adresse, data={**f, "titre": "Suites", "date": "2020-01-01", "description": "à garder"}, headers=ORIGINE)
        assert r.status_code == 400 and "déjà passée" in r.text and "à garder" in r.text and 'aria-invalid="true"' in r.text
        assert c.post(adresse, data={**f, "titre": "Suites"}, headers=ORIGINE).status_code == 303
        for _ in range(2):   # deux touchers : fait, pas « fait puis à faire »
            c.post(adresse + "/fait", data={"fait": "true"}, headers=ORIGINE)
        assert "Remettre à faire" in c.get("/agenda").text and "Suites" not in c.get("/reviser").text.split("Un autre")[0][-600:]
        c.post(adresse + "/fait", data={"fait": "false"}, headers=ORIGINE)
        r = c.post(adresse + "/supprimer", headers=ORIGINE)
        assert r.status_code == 303 and "restaurer" in r.headers["set-cookie"] and c.get(adresse).status_code == 404
        with db.pour_compte(k):
            sid = supprimes.liste()[0]["id"]
        assert c.post(f"/supprimes/{sid}/restaurer", headers=ORIGINE).headers["location"] == "/agenda"
        assert c.get(adresse).status_code == 200


def test_supprimer_dit_que_celui_de_pronote_reste(demo, monkeypatch):  # noqa: F811
    from urllib.parse import unquote
    monkeypatch.setattr(pronote.Client, "etat", lambda self: {"connecte": True})
    k = demo["camille"]
    with db.pour_compte(k):
        i = ajouter(titre="Le mien", jours=9)
        synchro([("RESEAUX", dans(9, 10), "Texte du prof")])
    with parcours.client("camille") as c:
        page = c.get("/agenda").text
        assert "Le mien" in page and "Sur Pronote aussi" in page and "Texte du prof" in page and "10h00" in page
        r = c.post(f"/agenda/saisie/{i[5:]}/supprimer", headers=ORIGINE)
        assert "celui de Pronote reste" in unquote(unquote(r.headers["set-cookie"]))
        page = c.get("/agenda").text
        assert "Le mien" not in page and "Texte du prof" in page


def test_a_chacun_les_siens(demo):  # noqa: F811
    with db.pour_compte(demo["admin"]):
        i = ajouter(titre="Secret admin")
    formulaire = {"genre": "devoir", "matiere": "x", "titre": "pirate", "date": dans(3).date().isoformat()}
    with parcours.client("camille") as c:
        for suite in ("", "/fait", "/supprimer"):
            assert c.post(f"/agenda/saisie/{i[5:]}{suite}", data=formulaire, headers=ORIGINE).status_code == 404
        assert c.get(f"/agenda/saisie/{i[5:]}").status_code == 404 and "Secret admin" not in c.get("/agenda").text
        assert c.get("/agenda/saisie/demo:1").status_code == 404      # une ligne de Pronote ne se modifie pas
    with parcours.client("dominique") as c:   # sans le droit Scolarité
        assert c.get("/agenda/saisie").status_code == 403
        assert c.post("/agenda/saisie", data=formulaire, headers=ORIGINE).status_code == 403
    with db.pour_compte(demo["admin"]):
        assert db.saisie(i)["titre"] == "Secret admin"


def test_scolarite_coupee(demo):  # noqa: F811
    from claunote import fonctions
    fonctions.enregistrer(set(fonctions.FONCTIONS) - {"scolarite"})
    try:
        with parcours.client("camille") as c:
            assert c.get("/agenda/saisie").status_code == 404
    finally:
        fonctions.enregistrer(set(fonctions.FONCTIONS))
