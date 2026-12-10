"""Mode hors ligne (hors_ligne.py, static/sw.js, static/hors_ligne.js) : ce que l'iPhone garde, pour qui, et les
flashcards révisées sans réseau puis renvoyées au serveur."""
import datetime as dt
from datetime import date
from pathlib import Path

import pytest

from claunote import auth, db, hors_ligne, revision
from tests.test_site import CARTE, anonyme, cartes, client  # noqa: F401  (fixtures du site)

APP = Path(__file__).resolve().parent.parent / "claunote"
SW = (APP / "static" / "sw.js").read_text()
JS = (APP / "static" / "hors_ligne.js").read_text()
UTC = dt.timezone.utc


# --- Pages gardées : du contenu d'études, jamais un réglage -----------------------------------------------

@pytest.mark.parametrize("chemin", ["/actualites", "/revision/12", "/revision/12/carte-mentale", "/cartes", "/cartes/hors-ligne",
                                    "/notes", "/notes/4", "/campagne/3", "/reviser", "/doc/7", "/partages/note/2"])
def test_pages_gardees(chemin):
    assert hors_ligne.gardable(chemin)


@pytest.mark.parametrize("chemin", ["/reglages", "/reglages/profil", "/compte", "/comptes", "/securite", "/appareils/code",
                                    "/", "/connexion", "/invitation", "/installation", "/demandes", "/etat", "/raccourci",
                                    "/cartes/session", "/cartes/anki", "/doc/7/fichier", "/notes/4/pdf", "/revision/1/pdf",
                                    "/revision/x", "/notes/nouvelle", "/hors-ligne/paquet.json", "/demander", "/piece/3"])
def test_pages_jamais_gardees(chemin):
    assert not hors_ligne.gardable(chemin)


def test_empreinte_du_compte():
    a = hors_ligne.empreinte_compte("secret", 1)
    assert a == hors_ligne.empreinte_compte("secret", 1) and len(a) == 20
    assert a != hors_ligne.empreinte_compte("secret", 2) and a != hors_ligne.empreinte_compte("autre", 1)
    assert "1" != a


def test_en_tetes_sur_les_reponses(cartes):
    client = cartes
    r = client.get("/cartes")
    assert r.headers["x-claunote-hors-ligne"] == "1" and len(r.headers["x-claunote-compte"]) == 20
    r = client.get("/reglages")
    assert r.status_code == 200 and "x-claunote-hors-ligne" not in r.headers
    assert r.headers["x-claunote-compte"] == client.get("/cartes").headers["x-claunote-compte"]
    assert "x-claunote-hors-ligne" not in client.get("/securite").headers
    # Pas connecté : ni compte ni page gardée
    client.post("/deconnexion")
    r = client.get("/hors-ligne")
    assert "x-claunote-compte" not in r.headers and "x-claunote-hors-ligne" not in r.headers


def test_meta_compte_dans_la_page(cartes):
    page = cartes.get("/cartes").text
    assert '<meta name="claunote-compte" content="1">' in page and "/static/hors_ligne.js?v=" in page


def test_rien_garde_pendant_voir_en_tant_que(client, faux_comptes):
    i = faux_comptes.creer_compte("camille", auth.hacher("un-mot-de-passe-solide"), "invite", ["bibliotheque"],
                                  nom="Camille")
    moi = client.get("/bibliotheque").headers["x-claunote-compte"]
    client.post(f"/comptes/{i}/apercu")
    r = client.get("/bibliotheque")
    assert r.status_code == 200 and "comme Camille" in r.text
    assert "x-claunote-hors-ligne" not in r.headers
    assert r.headers["x-claunote-compte"] == moi          # l'appareil reste celui de l'admin : rien d'effacé
    assert 'name="claunote-compte"' not in r.text          # pas de réponses de flashcards au nom de Camille
    assert client.get("/hors-ligne/paquet.json").json() == {"pages": [], "cartes": None}


# --- Ce que le téléphone télécharge -----------------------------------------------------------------------

@pytest.fixture
def hors_ligne_db(monkeypatch):
    monkeypatch.setattr(db, "revisions_hors_ligne", lambda: [{"id": 8, "genre": "cartes", "sujet": "VLAN", "v": "a1"},
                                                             {"id": 9, "genre": "fiche", "sujet": "DNS", "v": "b2"}])
    monkeypatch.setattr(db, "campagnes_hors_ligne", lambda: [{"id": 3, "titre": "BTS blanc", "v": "c3"}])
    monkeypatch.setattr(db, "notes_hors_ligne", lambda: [{"id": 4, "titre": "", "matiere": "Réseaux", "v": "d4"}])


def test_paquet(client, hors_ligne_db):
    r = client.get("/hors-ligne/paquet.json")
    assert r.headers["cache-control"] == "no-store"
    p = r.json()
    urls = [x["url"] for x in p["pages"]]
    assert urls[:4] == ["/reviser", "/cartes", "/cartes/hors-ligne", "/notes"]
    assert {"/revision/8", "/revision/9", "/campagne/3", "/notes/4"} <= set(urls)
    assert all(hors_ligne.gardable(u) for u in urls)        # rien que le site refuserait de laisser garder
    assert next(x for x in p["pages"] if x["url"] == "/notes/4")["titre"] == "Note de Réseaux"
    assert p["cartes"] == "/cartes/hors-ligne.json"


def test_paquet_selon_les_droits(hors_ligne_db):
    p = hors_ligne.paquet({"id": 2, "role": "invite", "droits": ["notes"]})
    urls = [x["url"] for x in p["pages"]]
    assert "/notes/4" in urls and "/reviser" not in urls and "/revision/8" not in urls and p["cartes"] is None


def test_telechargement_ne_compte_pas_comme_une_ouverture(client, monkeypatch):
    rev = {"id": 9, "genre": "fiche", "statut": "pret", "sujet": "DNS", "contenu": "# DNS", "reperes": {},
           "sources_web": [], "doc_ids": [], "campagne_id": None, "cree_le": dt.datetime.now(UTC), "public": False,
           "compte_id": 1, "campagne_titre": None, "retouches": [], "retouche": None, "archive_le": None,
           "date_eval": None, "niveau": None, "matiere": None, "fait_le": None, "score": None, "consigne": "",
           "strict": False, "note_ids": [], "notes_exclues": [], "validation": None}
    monkeypatch.setattr(db, "revision", lambda i: rev if i == 9 else None)
    ouvertes = []
    monkeypatch.setattr(db, "noter_ouverture", lambda i: ouvertes.append(i))
    assert client.get("/revision/9", headers={"X-Claunote-Prechargement": "1"}).status_code == 200
    assert ouvertes == []
    r = client.get("/revision/9")
    assert ouvertes == [9] and r.headers["x-claunote-hors-ligne"] == "1"


# --- Flashcards sans réseau -------------------------------------------------------------------------------

def test_cartes_pour_le_hors_ligne(client, monkeypatch):
    monkeypatch.setattr(db, "cartes_hors_ligne", lambda: [CARTE])
    r = client.get("/cartes/hors-ligne.json")
    assert r.headers["x-claunote-hors-ligne"] == "1" and r.headers["cache-control"] == "no-store"
    d = r.json()
    k = d["cartes"][0]
    assert (k["id"], k["paquet"], k["sujet"], k["nouvelle"]) == (31, 8, "VLAN", True)
    assert k["verso"] == "Un réseau virtuel<br>&lt;b&gt;isolé&lt;/b&gt;"     # échappé comme sur la page en ligne
    assert k["source"] == {"repere": "D1", "url": "/doc/1", "quoi": "le cours"}
    assert set(k["apercu"]) == {"0", "3", "4", "5"} and k["apercu"]["0"] == "1 min"
    assert d["notes"]["0"] == "À revoir" and k["echeance"].startswith("2026-10-2")


def test_page_cartes_hors_ligne(client):
    page = client.get("/cartes/hors-ligne")
    assert page.status_code == 200 and page.headers["x-claunote-hors-ligne"] == "1"
    assert 'data-note="0"' in page.text and 'data-note="5"' in page.text and "/cartes/hors-ligne.json" in page.text


def _carte(vue_le=None, **ch):
    return {**CARTE, "vue_le": vue_le, "echeance": None, "fsrs": None, **ch}


def test_synchroniser_dans_l_ordre_a_l_heure_de_chaque_reponse(monkeypatch):
    maintenant = dt.datetime(2026, 12, 7, 12, tzinfo=UTC)
    etat = {31: _carte(), 32: _carte(id=32, vue_le=maintenant - dt.timedelta(hours=1))}
    faits = []

    def maj(i, note, m, quand):
        faits.append((i, note, quand))
        etat[i] = {**etat[i], **m, "vue_le": quand}
    monkeypatch.setattr(db, "carte", lambda i: etat.get(i))
    monkeypatch.setattr(db, "maj_carte", maj)
    ms = lambda d: d.timestamp() * 1000   # noqa: E731
    t1, t2 = maintenant - dt.timedelta(hours=3), maintenant - dt.timedelta(hours=2, minutes=50)
    res = hors_ligne.synchroniser([
        {"carte": 31, "note": 4, "le": ms(t2)},
        {"carte": 31, "note": 0, "le": ms(t1)},                              # donnée avant : appliquée d'abord
        {"carte": 32, "note": 5, "le": ms(maintenant - dt.timedelta(hours=2))},   # revue depuis ailleurs : ignorée
        {"carte": 99, "note": 4, "le": ms(t1)},                              # supprimée ou d'un autre compte
        {"carte": 31, "note": 2, "le": ms(t1)},                              # note inconnue
        {"carte": "x"}, "n'importe quoi",
    ], maintenant)
    assert res == {"appliquees": 2, "ignorees": 3}
    assert [(i, n) for i, n, _ in faits] == [(31, 0), (31, 4)]
    assert abs((faits[0][2] - t1).total_seconds()) < 1
    assert etat[31]["repetitions"] == 1 and etat[31]["fsrs"]


def test_synchroniser_horloge_fausse(monkeypatch):
    maintenant = dt.datetime(2026, 12, 7, 12, tzinfo=UTC)
    quand = []
    monkeypatch.setattr(db, "carte", lambda i: _carte())
    monkeypatch.setattr(db, "maj_carte", lambda i, n, m, q: quand.append(q))
    futur = (maintenant + dt.timedelta(days=2)).timestamp() * 1000
    vieux = (maintenant - dt.timedelta(days=90)).timestamp() * 1000
    hors_ligne.synchroniser([{"carte": 31, "note": 4, "le": futur}, {"carte": 31, "note": 4, "le": vieux},
                             {"carte": 31, "note": 4, "le": "pas un nombre"}], maintenant)
    assert quand == [maintenant] * 3


def test_route_synchro(client, monkeypatch):
    vus = []
    monkeypatch.setattr(hors_ligne, "synchroniser", lambda revues: vus.append(revues) or {"appliquees": 1, "ignorees": 0})
    r = client.post("/cartes/synchro", json={"revues": [{"carte": 31, "note": 4, "le": 1}]})
    assert r.status_code == 200 and r.json()["appliquees"] == 1 and vus[0][0]["carte"] == 31
    assert client.post("/cartes/synchro", json={"revues": "x"}).status_code == 400
    assert client.post("/cartes/synchro", content=b"{", headers={"Content-Type": "application/json"}).status_code == 400
    # Depuis un autre site : refusé (anti-CSRF)
    r = client.post("/cartes/synchro", json={"revues": []}, headers={"Origin": "https://ailleurs.example"})
    assert r.status_code == 403


def test_synchro_sans_connexion(anonyme):
    assert anonyme.post("/cartes/synchro", json={"revues": []}).status_code == 401


def test_delai_identique_avec_l_heure_de_la_reponse():
    # La synchro passe l'heure de la réponse à FSRS : même résultat qu'en ligne à cette heure-là
    quand = dt.datetime(2026, 12, 1, 8, tzinfo=UTC)
    a = revision.repetition(_carte(), 4, quand, hasard=False)
    assert a["echeance"] > quand and a["echeance"] - quand < dt.timedelta(hours=1)


# --- Service worker et page : effacement par compte, rien de sensible ---------------------------------------

def test_service_worker():
    assert 'const VERSION = "claunote-v11"' in SW
    # Ne garde que ce que le site autorise, efface au changement de compte, à la déconnexion et à la session expirée
    assert 'rep.headers.get("X-Claunote-Hors-Ligne") === "1"' in SW
    assert 'rep.headers.get("X-Claunote-Compte")' in SW and "await effacer();" in SW
    assert 'url.pathname === "/deconnexion"' in SW and 'startsWith("/connexion")' in SW
    assert '"/cartes/session"' in SW and '"/cartes/hors-ligne"' in SW
    assert '"/hors-ligne/paquet.json"' in SW and '"X-Claunote-Prechargement": "1"' in SW
    # L'ancien service worker gardait toutes les pages : la première réponse sans compte connu efface tout
    assert "if (avant && (await avant.text()) === e) return true;" in SW


def test_page_cote_navigateur():
    assert 'meta("claunote-hors-ligne")' in JS and '"/cartes/synchro"' in JS
    assert "claunote-revues-${compte}" in JS and "{ synchroniser: true }" in JS


def test_page_pas_de_connexion(client):
    page = client.get("/hors-ligne").text
    assert 'id="gardes"' in page and "Pas de connexion" in page


def test_seance_en_ligne_bascule_sans_reseau(client, monkeypatch):
    monkeypatch.setattr(db, "prochaine_carte", lambda paquet=None, nouvelles_max=None: CARTE)
    monkeypatch.setattr(db, "revision", lambda i: {"id": i, "genre": "cartes", "sujet": "VLAN", "statut": "pret"})
    page = client.get("/cartes/session?paquet=8").text
    assert 'data-carte="31"' in page and '"/cartes/hors-ligne" + suite' in page and "HorsLigne.ajouter" in page


def test_echeance_sm2_reprise(monkeypatch):
    # Carte suivie avant FSRS (pas d'échéance à la minute) : sa date SM-2 à minuit, heure de Paris
    monkeypatch.setattr(db, "cartes_hors_ligne", lambda: [_carte(prochaine=date(2026, 12, 8))])
    monkeypatch.setattr(db, "nouvelles_vues_aujourdhui", lambda: 0)
    d = hors_ligne.cartes(str, lambda i: f"/doc/{i}")
    assert d["cartes"][0]["echeance"] == "2026-12-07T23:00:00+00:00" and d["nouvelles_max"] == 0
