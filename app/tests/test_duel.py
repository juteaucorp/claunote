"""Mode duel : déroulé et points (duel.py), parcours sur le site entre deux comptes (base en mémoire ;
la vraie base est testée dans test_base_duel.py)."""
import copy
import datetime as dt
import json
import random

import pytest

from claunote import auth, comptes, db, duel
from claunote.pages import reviser as site
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

QUESTIONS = [{"question": f"Q{i} ?", "choix": ["a", "b", "c"], "reponse": i % 3, "explication": f"car {i}",
              "source": "D1"} for i in range(4)]


def _duel(**champs):
    return {"createur_id": 1, "adversaire_id": 2, "questions": QUESTIONS[:2], "duree": 10, "statut": "en_cours",
            "debut_ms": 0, "reponses": {}, "presence": {}, **champs}


# --- Déroulé et points ---

def test_tirage_des_questions():
    tirees = duel.tirer_questions(QUESTIONS, 2, random.Random(1))
    assert len(tirees) == 2 and all("source" not in q for q in tirees)   # rien d'autre que la question
    assert len(duel.tirer_questions(QUESTIONS, 0)) == 4 and len(duel.tirer_questions(QUESTIONS, 20)) == 4


def test_deroule_et_fermeture_anticipee():
    d = _duel()
    assert duel.phase(d, 1000) == {"etape": "decompte", "fin": 5000}
    assert duel.phase(d, 6000) == {"etape": "question", "i": 0, "ouvre": 5000, "fin": 15000}
    assert duel.phase(d, 16000)["etape"] == "revelation"
    assert duel.phase(d, 21000)["i"] == 1 and duel.phase(d, 99999)["etape"] == "fini"
    # Les deux ont répondu : la question se ferme tout de suite, la suite avance d'autant
    d["reponses"] = {"1": {"0": {"choix": 0, "le": 7000}}, "2": {"0": {"choix": 1, "le": 8000}}}
    assert duel.phase(d, 8500)["etape"] == "revelation" and duel.phase(d, 13500)["i"] == 1
    assert duel.phase(_duel(debut_ms=None), 0) == {"etape": "attente"}


def test_points_vitesse_et_scores_caches_pendant_la_question():
    d = _duel(reponses={"1": {"0": {"choix": 0, "le": 5000}}, "2": {"0": {"choix": 0, "le": 10000}}})
    assert duel.points(d, 1, 0, 5000) == 1000 and duel.points(d, 2, 0, 5000) == 750
    d["reponses"]["2"]["0"]["choix"] = 2
    assert duel.points(d, 2, 0, 5000) == 0
    assert duel.scores(d, 6000)[1]["points"] == 0                   # question pas encore fermée pour tout le monde
    assert duel.scores(d, 11000) == {1: {"points": 1000, "bonnes": 1}, 2: {"points": 0, "bonnes": 0}}
    assert duel.gagnant(d, 10**9) == 1 and duel.gagnant(_duel(), 10**9) is None


def test_une_reponse_par_question_pendant_la_question():
    d = _duel()
    assert duel.peut_repondre(d, 1, 0, 6000)
    assert not duel.peut_repondre(d, 1, 1, 6000) and not duel.peut_repondre(d, 3, 0, 6000)
    assert not duel.peut_repondre(d, 1, 0, 16000)                  # fermée
    d["reponses"] = {"1": {"0": {"choix": 1, "le": 6000}}}
    assert not duel.peut_repondre(d, 1, 0, 7000)


# --- Sur le site, entre deux comptes ---

class FauxDuels:
    def __init__(self, faux_comptes):
        self.duels, self.notifs, self.k = {}, [], faux_comptes

    def installer(self, monkeypatch):
        m = monkeypatch.setattr
        m(db, "creer_duel", self.creer)
        m(db, "duel", self.lire)
        m(db, "duels_du_compte", lambda c, limite=30: [self.lire(i, c) for i in sorted(self.duels, reverse=True)
                                                        if self.lire(i, c)])
        m(db, "nb_duels_a_jouer", lambda c: sum(1 for d in self.duels.values() if (d["adversaire_id"] == c and d["statut"] == "invite")
                                                 or (c in (d["createur_id"], d["adversaire_id"]) and d["statut"] in ("pret", "en_cours"))))
        m(db, "changer_statut_duel", self.statut)
        m(db, "noter_presence_duel", lambda i, c, le: self.duels[i]["presence"].update({str(c): le}))
        m(db, "repondre_duel", self.repondre)
        m(db, "expirer_duels", lambda s: 0)
        m(db, "notifier_compte", lambda c, cle, titre, corps="", url="/", statut="attente": self.notifs.append((c, titre, url)) or True)

    def _nom(self, i):
        k = self.k.comptes[i]
        return k["nom"] or k["identifiant"]

    def creer(self, a, b, rev, sujet, questions, duree):
        i = len(self.duels) + 1
        self.duels[i] = {"id": i, "createur_id": a, "adversaire_id": b, "revision_id": rev, "sujet": sujet,
                         "questions": copy.deepcopy(questions), "duree": duree, "statut": "invite", "debut_ms": None,
                         "reponses": {}, "presence": {}, "cree_le": dt.datetime.now(dt.timezone.utc), "fini_le": None}
        return i

    def lire(self, i, c):
        d = self.duels.get(i)
        if not d or c not in (d["createur_id"], d["adversaire_id"]):
            return None
        return {**copy.deepcopy(d), "createur_nom": self._nom(d["createur_id"]), "adversaire_nom": self._nom(d["adversaire_id"])}

    def statut(self, i, avant, apres, debut_ms=None):
        d = self.duels[i]
        if d["statut"] not in avant:
            return False
        d["statut"] = apres
        d["debut_ms"] = debut_ms if debut_ms is not None else d["debut_ms"]
        return True

    def repondre(self, i, c, q, choix, le):
        d = self.duels[i]
        if d["statut"] != "en_cours" or str(q) in d["reponses"].get(str(c), {}):
            return False
        d["reponses"].setdefault(str(c), {})[str(q)] = {"choix": choix, "le": le}
        return True


QUIZ = {"id": 5, "genre": "quiz", "sujet": "Ports réseau", "statut": "pret", "compte_id": 1, "niveau": "BTS1",
        "matiere": "Réseaux", "contenu": json.dumps(QUESTIONS), "reperes": {}, "sources_web": [], "campagne_id": None,
        "cree_le": None, "fait_le": None, "score": None}


@pytest.fixture
def duels(client, faux_comptes, monkeypatch):
    faux = FauxDuels(faux_comptes)
    faux.installer(monkeypatch)
    faux_comptes.creer_compte("camille", auth.hacher("un-mot-de-passe-solide"), "invite", ["reviser"])
    faux_comptes.comptes[2]["conditions_version"] = comptes.CONDITIONS_VERSION
    faux_comptes.creer_compte("dominique", "h", "invite", ["bibliotheque"])   # sans Réviser : pas proposé
    monkeypatch.setattr(db, "revision", lambda i: dict(QUIZ) if i == 5 else None)
    monkeypatch.setattr(db, "revision_partagee", lambda i: None)
    monkeypatch.setattr(db, "historique", lambda *a, **k: ([QUIZ], 1))
    return faux


def _camille(client):
    client.post("/deconnexion")
    client.cookies.clear()
    assert client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "un-mot-de-passe-solide"},
                       follow_redirects=False).status_code == 303


def _admin(client):
    client.post("/deconnexion")
    client.cookies.clear()
    assert client.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": "claunote"},
                       follow_redirects=False).status_code == 303


def test_duel_complet_entre_deux_comptes(client, duels, monkeypatch):
    page = client.get("/duels?quiz=5")
    assert page.status_code == 200 and 'value="5" selected' in page.text
    assert ">camille" in page.text and "dominique" not in page.text
    assert client.post("/duels", data={"quiz": 5, "adversaire": 3}).status_code == 400   # pas le droit Réviser
    assert client.post("/duels", data={"quiz": 5, "adversaire": 2, "duree": 7}).status_code == 400
    assert client.post("/duels", data={"quiz": 99, "adversaire": 2}).status_code == 404
    r = client.post("/duels", data={"quiz": 5, "adversaire": 2, "nombre": 0, "duree": 10}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/duel/1"
    assert duels.notifs == [(2, "⚔️ admin te défie en duel", "/duel/1")]
    assert len(duels.duels[1]["questions"]) == 4
    assert "En attente de <strong>camille</strong>" in client.get("/duel/1").text

    temps = {"ms": 1_000_000}
    monkeypatch.setattr(site, "_maintenant_ms", lambda: temps["ms"])
    assert client.get("/duel/1/etat").json()["etape"] == "attente"   # l'admin est là, le duel attend camille

    _camille(client)
    assert "admin</strong> te défie" in client.get("/duel/1").text
    assert client.post("/duel/1/accepter", follow_redirects=False).status_code == 303
    assert duels.notifs[-1][:2] == (1, "⚔️ camille accepte ton duel")
    e = client.get("/duel/1/etat").json()                          # les deux sont là : décompte
    assert duels.duels[1]["statut"] == "en_cours" and e["etape"] == "decompte" and e["reste"] == 5000

    temps["ms"] += 6000
    e = client.get("/duel/1/etat?q=-1").json()
    assert e["etape"] == "question" and e["i"] == 0 and "Q" in e["html"] and "reponse" not in e
    q0 = duels.duels[1]["questions"][0]
    assert 'data-choix="0"' in e["html"] and q0["explication"] not in e["html"]   # ni réponse ni explication
    assert "html" not in client.get("/duel/1/etat?q=0").json()       # question déjà affichée : pas renvoyée
    assert client.post("/duel/1/repondre", data={"i": 0, "choix": q0["reponse"]}).json() == {"ok": True}
    assert client.post("/duel/1/repondre", data={"i": 0, "choix": 0}).status_code == 409
    assert client.post("/duel/1/repondre", data={"i": 0, "choix": 9}).status_code == 400
    assert client.post("/duel/1/repondre", data={"i": 1, "choix": 0}).status_code == 409   # pas encore ouverte
    e = client.get("/duel/1/etat?q=0").json()
    assert e["mon_choix"] == q0["reponse"] and e["lui"]["a_repondu"] is False and e["moi"]["points"] == 0

    _admin(client)
    assert client.post("/duel/1/repondre", data={"i": 0, "choix": (q0["reponse"] + 1) % 3}).json() == {"ok": True}
    e = client.get("/duel/1/etat?q=0").json()                       # les deux ont répondu : réponse montrée
    assert e["etape"] == "revelation" and e["revelation"]["bonne"] == q0["reponse"]
    assert e["revelation"]["son_choix"] == q0["reponse"] and e["revelation"]["ses_points"] == 950   # 1 s sur 10
    assert e["lui"]["points"] == 950 and e["moi"]["points"] == 0

    temps["ms"] += 10**7                                              # le reste se joue sans réponse
    assert client.get("/duel/1/etat").json()["statut"] == "fini" and duels.duels[1]["statut"] == "fini"
    page = client.get("/duel/1").text
    assert "camille gagne" in page and "Revanche" in page
    assert "Perdu 0–950" in client.get("/duels").text

    r = client.post("/duel/1/revanche", follow_redirects=False)
    assert r.headers["location"] == "/duel/2" and duels.duels[2]["createur_id"] == 1
    assert duels.notifs[-1][:2] == (2, "⚔️ admin veut sa revanche")


def test_duel_fini_par_le_temps_plus_a_jouer(client, duels, monkeypatch):
    """Les deux ont fermé la page avant la fin : la liste ne propose pas de le reprendre."""
    temps = {"ms": 1_000_000}
    monkeypatch.setattr(site, "_maintenant_ms", lambda: temps["ms"])
    client.post("/duels", data={"quiz": 5, "adversaire": 2})
    duels.duels[1].update(statut="en_cours", debut_ms=temps["ms"])
    assert "Reprendre" in client.get("/duels").text
    temps["ms"] += 10**7
    assert "Reprendre" not in client.get("/duels").text and duels.duels[1]["statut"] == "fini"


def test_seuls_les_deux_joueurs(client, duels, faux_comptes):
    client.post("/duels", data={"quiz": 5, "adversaire": 2})
    faux_comptes.comptes[3]["droits"] = ["reviser"]
    faux_comptes.comptes[3].update(hash=auth.hacher("un-autre-mot-de-passe"), conditions_version=comptes.CONDITIONS_VERSION)
    client.post("/deconnexion")
    client.cookies.clear()
    client.post("/connexion", data={"utilisateur": "dominique", "mot_de_passe": "un-autre-mot-de-passe"})
    assert client.get("/duel/1").status_code == 404 and client.get("/duel/1/etat").status_code == 404
    assert client.post("/duel/1/accepter").status_code == 404


def test_refuser_et_annuler(client, duels):
    client.post("/duels", data={"quiz": 5, "adversaire": 2})
    client.post("/duels", data={"quiz": 5, "adversaire": 2})
    assert client.post("/duel/1/accepter").status_code == 403        # celui qui défie n'accepte pas pour l'autre
    client.post("/duel/1/refuser")
    assert duels.duels[1]["statut"] == "annule"
    _camille(client)
    assert client.post("/duel/2/refuser", follow_redirects=False).headers["location"] == "/duels"
    assert duels.duels[2]["statut"] == "refuse"
    assert "Refusé" in client.get("/duels").text


def test_boutons_et_carte_reviser(client, duels, monkeypatch):
    assert "/duels?quiz=5" in client.get("/revision/5").text
    client.post("/duels", data={"quiz": 5, "adversaire": 2})
    _camille(client)
    monkeypatch.setattr(db, "revision", lambda i: None)
    assert "1 duel à jouer" in client.get("/reviser").text


def test_seul_sur_l_environnement_pas_de_duel(client, faux_comptes, monkeypatch):
    FauxDuels(faux_comptes).installer(monkeypatch)
    monkeypatch.setattr(db, "revision", lambda i: dict(QUIZ))
    monkeypatch.setattr(db, "historique", lambda *a, **k: ([QUIZ], 1))
    assert "/duels?quiz=" not in client.get("/revision/5").text
    assert "Aucun autre compte ne peut être défié" in client.get("/duels").text
