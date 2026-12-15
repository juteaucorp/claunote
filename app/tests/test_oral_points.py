"""Oral blanc (jury IA, réponses dictées) et répétition espacée des fiches (points.py), sans base de données."""
import datetime as dt
import json

import pytest

from claunote import comptes, db, demande, notifications as nt, points, revision
from claunote.agent import ErreurAgent
from tests.test_demande import lire
from tests.test_site import REV, client, anonyme  # noqa: F401 (fixtures)

FICHE = """# CEJM — FICHE SYNTHÈSE (BTS SIO)
## 1. MÉTHODES DE L'ÉPREUVE
### Rédiger [D1]
- **Syllogisme** : majeure → mineure → conclusion.
## 2. LE CONTRAT
### Formation
- **Contrat** = accord de volontés qui crée des obligations
  **juridiques** entre les parties. [D2]
- **Bien public** → non rival · non excluable [IA]
- une puce sans mot-clé
- **Une phrase entière en gras qui ne peut pas être un mot-clé parce qu'elle est beaucoup trop longue pour ça** : x
```dot Schéma
- **Pas un point** : dans un schéma
```
## 3. PIÈGES
- **Nullité** : formation ≠ résolution
## 4. QUESTIONS
1. Définir le contrat.
2. Citer deux caractéristiques
   d'un bien public.
3. Question sans réponse.
## RÉPONSES
1. Un accord de volontés [D2].
2. Non rival, non excluable.
"""


def test_points_extraits_d_une_fiche():
    p = points.extraire(FICHE)
    assert p == [
        {"recto": "Syllogisme (Rédiger)", "verso": "majeure → mineure → conclusion.", "source": "D1"},
        {"recto": "Contrat (Formation)", "verso": "accord de volontés qui crée des obligations juridiques entre les parties.",
         "source": "D2"},
        {"recto": "Bien public (Formation)", "verso": "non rival · non excluable", "source": "IA"},
        {"recto": "Définir le contrat.", "verso": "Un accord de volontés.", "source": "D2"},
        {"recto": "Citer deux caractéristiques d'un bien public.", "verso": "Non rival, non excluable.", "source": ""},
    ]
    assert points.extraire("") == [] and points.extraire("# Titre\nDu texte sans puces.") == []
    # Même recto deux fois : un seul point
    assert len(points.extraire("## 1. A\n- **X** : premier\n## 2. B\n- **X** : second")) == 2   # contextes différents
    assert len(points.extraire("## 1. A\n- **X** : premier\n- **X** : second")) == 1


ORAL = {"accueil": "Bonjour, trois questions sur le DHCP.", "questions": [
    {"question": "Expliquez le fonctionnement de DHCP.", "attendu": ["DORA", "bail"], "relance": "Et si le serveur tombe ?",
     "source": "D1"},
    {"question": "Comparez IP fixe et DHCP.", "attendu": ["serveurs en fixe"], "relance": "", "source": "IA"}]}


def test_parse_oral_et_prompt():
    texte = json.dumps({"accueil": "Bonjour", "questions": [
        {"question": "Q1 ?", "attendu": ["a", " ", "b"], "relance": "R ?", "source": "D1"},
        {"question": "Q2 ?", "attendu": "- x\n- y"}, {"pas": "de question"}, "texte seul"]})
    o = revision.parse_oral(texte)
    assert o["accueil"] == "Bonjour" and [q["question"] for q in o["questions"]] == ["Q1 ?", "Q2 ?"]
    assert o["questions"][0]["attendu"] == ["a", "b"] and o["questions"][1]["attendu"] == ["x", "y"]
    with pytest.raises(ErreurAgent):
        revision.parse_oral('{"questions": []}')
    p = revision.prompt("oral", "Réseaux : DHCP", consigne="Oral E5")
    assert "ORAL BLANC" in p and f"{revision.NB_ORAL} questions" in p and "Oral E5" in p and '"relance"' in p
    assert "oral" not in revision.GENRES_CAMPAGNE and "oral" in revision.GENRES


def test_correction_orale():
    reponses = {"0": {"texte": "discover offer request ack euh", "relance": "il garde son bail", "duree": 95}}
    entree = revision.entree_correction_oral(ORAL["questions"], reponses)
    assert "Élève (1 min 35 s) : discover offer" in entree and "Relance du jury : Et si le serveur tombe ?" in entree
    assert "Attendus : DORA ; bail" in entree and "Élève (0 s) : (rien dit)" in entree
    c = revision.parse_correction_oral(json.dumps({
        "note": "12,7", "appreciation": "Bien.", "expression": "Structure ta réponse", "a_revoir": ["bail DHCP"],
        "questions": [{"niveau": "Acquis", "bien": "DORA", "manque": "", "conseil": "c", "reponse_modele": "m"}]}), 2)
    assert c["note"] == 12.5 and c["expression"] == ["Structure ta réponse"] and c["a_revoir"] == ["bail DHCP"]
    assert [q["niveau"] for q in c["questions"]] == ["acquis", "partiel"]   # question manquante : complétée
    assert revision.parse_correction_oral('{"note": 25, "questions": []}', 1)["note"] == 20
    assert revision.parse_correction_oral('{"note": 14.0}', 0)["note"] == 14
    with pytest.raises(ErreurAgent):
        revision.parse_correction_oral('{"appreciation": "pas de note"}', 1)


def test_oral_dans_une_phrase():
    assert lire("oral blanc de réseaux sur le DHCP")["genres"] == ["oral"]
    assert lire("entraîne-moi pour le jury en réseaux")["genres"] == ["oral"]


def test_rappel_du_jour_avec_les_points_oublies(monkeypatch):
    monkeypatch.setattr(db, "evenements_a_venir", lambda genre=None, jours=60, **_: [])
    monkeypatch.setattr(db, "campagne_du_jour", lambda jour: None)
    monkeypatch.setattr(nt, "avant_les_cours", lambda jour: None)
    detail = {"cartes": 0, "points": 3}
    monkeypatch.setattr(db, "a_revoir_detail", lambda nouvelles_max=None: detail)
    monkeypatch.setattr(nt.profil, "nouvelles_max", lambda compte_id=None: None)
    assert nt.rappel_du_jour(dt.date(2026, 12, 7)) == (
        "Ce que tu as oublié revient", "3 points de tes fiches à revoir (~1 min)", "/cartes/session")
    detail["cartes"] = 10
    titre, corps, _ = nt.rappel_du_jour(dt.date(2026, 12, 7))
    assert titre == "Réviser maintenant" and corps == "10 flashcards et 3 points de tes fiches à revoir (~3 min)"


# --- Site --------------------------------------------------------------------

def _oral(**k):
    return {**REV, "id": 6, "genre": "oral", "sujet": "Réseaux : DHCP", "contenu": json.dumps(ORAL),
            "compte_id": 1, "oral": None, **k}


@pytest.fixture
def site(client, monkeypatch):
    etat = {"rev": _oral(), "fiche": {**REV, "id": 7, "genre": "fiche", "contenu": FICHE, "compte_id": 1}}
    monkeypatch.setattr(db, "revision", lambda i: etat["rev"] if i == 6 else etat["fiche"] if i == 7 else None)

    def oral_reponse(rev_id, i, r):
        suivi = etat["rev"].get("oral") or {}
        if suivi.get("statut") in ("a_corriger", "corrige"):
            return False
        etat["rev"] = {**etat["rev"], "oral": {**suivi, "reponses": {**(suivi.get("reponses") or {}), str(i): r}}}
        return True
    monkeypatch.setattr(db, "oral_reponse", oral_reponse)
    monkeypatch.setattr(db, "maj_oral", lambda rev_id, o: etat.update(rev={**etat["rev"], "oral": o}))
    monkeypatch.setattr(db, "demander_scan", lambda **_: None)
    monkeypatch.setattr(db, "synchroniser_points", lambda rev_id, p: etat.update(points=(rev_id, p)) or len(p))
    client.etat = etat
    return client


def test_passer_un_oral_blanc(site):
    r = site.get("/revision/6")
    assert r.status_code == 200 and "Le jury" in r.text and "Commencer l'oral" in r.text
    assert "Expliquez le fonctionnement de DHCP." in r.text and 'name="relance_0"' in r.text and 'name="relance_1"' not in r.text
    assert "/revision/6/pdf" not in r.text and "Qui peut voir" not in r.text and "Nouvelles questions" in r.text
    assert site.get("/revision/6/pdf").status_code == 404
    # Réponse enregistrée au fil de l'eau, puis rendue au jury
    assert site.post("/revision/6/oral/reponse", data={"i": "0", "texte": "DORA", "duree": "42"}).status_code == 204
    assert site.etat["rev"]["oral"]["reponses"]["0"] == {"texte": "DORA", "relance": "", "duree": 42}
    assert site.post("/revision/6/oral/reponse", data={"i": "9", "texte": "x"}).status_code == 400
    assert site.post("/revision/6/oral/rendre", data={"texte_0": " ", "texte_1": ""}).status_code == 400   # rien dit
    r = site.post("/revision/6/oral/rendre", data={"texte_0": "Discover Offer Request Ack", "relance_0": "bail",
                                                   "duree_0": "80", "texte_1": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/revision/6#jury"
    suivi = site.etat["rev"]["oral"]
    assert suivi["statut"] == "a_corriger" and suivi["reponses"]["0"]["relance"] == "bail"
    assert site.post("/revision/6/oral/reponse", data={"i": "0", "texte": "trop tard"}).status_code == 409
    r = site.get("/revision/6")
    assert "Le jury délibère" in r.text and "Commencer l'oral" not in r.text
    assert site.post("/revision/6/oral/recommencer").status_code == 409   # pas pendant la correction


def test_oral_corrige_et_repasse(site):
    correction = {"note": 13.5, "appreciation": "Solide sur DORA.", "expression": ["Structure ta réponse."],
                  "a_revoir": ["bail DHCP"], "questions": [
                      {"niveau": "acquis", "bien": "DORA cité", "manque": "", "conseil": "", "reponse_modele": "Le client…"},
                      {"niveau": "non acquis", "bien": "", "manque": "rien dit", "conseil": "c", "reponse_modele": ""}]}
    site.etat["rev"] = _oral(oral={"statut": "corrige", "correction": correction,
                                   "reponses": {"0": {"texte": "DORA", "relance": "", "duree": 61}},
                                   "passages": [{"le": "x", "note": 9}, {"le": "y", "note": 13.5}]})
    r = site.get("/revision/6")
    assert "13,5" in r.text and "/20" in r.text and "Solide sur DORA." in r.text and "9 → 13,5" in r.text
    assert "niveau-non-acquis" in r.text and "il fallait dire" in r.text and "1 min 01" in r.text
    assert "bail+DHCP" in r.text and "Repasser l" in r.text
    assert site.post("/revision/6/oral/recommencer", follow_redirects=False).status_code == 303
    assert site.etat["rev"]["oral"] == {"passages": [{"le": "x", "note": 9}, {"le": "y", "note": 13.5}]}


def test_oral_d_un_autre_compte(site):
    site.etat["rev"] = _oral(compte_id=2)
    assert site.post("/revision/6/oral/reponse", data={"i": "0", "texte": "x"}).status_code == 403
    assert site.post("/revision/6/oral/rendre", data={"texte_0": "x"}).status_code == 403
    assert "Commencer l'oral" not in site.get("/revision/6").text
    assert site.post("/revision/6/visibilite", data={"valeur": "public"}).status_code == 400


def test_compte_sans_forfait_ne_peut_pas_rendre():
    assert comptes.creation_ia("/revision/6/oral/rendre", "POST")
    assert not comptes.creation_ia("/revision/6/oral/reponse", "POST")


def test_memoriser_une_fiche(site, monkeypatch):
    r = site.get("/revision/7")
    assert "Mémoriser cette fiche" in r.text and 'action="/revision/7/points"' in r.text and "Me tester" in r.text
    r = site.post("/revision/7/points", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/cartes/session?paquet=7"
    assert site.etat["points"] == (7, points.extraire(FICHE))
    monkeypatch.setattr(db, "points_fiche", lambda rev_id: {"total": 5, "vus": 5, "a_revoir": 2})
    assert "2 à revoir" in site.get("/revision/7").text and ">Revoir<" in site.get("/revision/7").text
    site.etat["fiche"] = {**site.etat["fiche"], "contenu": "# Rien à tester"}
    r = site.post("/revision/7/points", follow_redirects=False)
    assert r.headers["location"] == "/revision/7?points=aucun#memoriser"
    site.etat["fiche"] = {**site.etat["fiche"], "compte_id": 2}
    assert site.post("/revision/7/points").status_code == 403
    assert site.post("/revision/6/points").status_code == 404   # pas une fiche


def test_session_d_une_fiche_sans_limite_de_nouvelles(site, monkeypatch):
    vu = {}
    carte = {"id": 40, "recto": "Contrat (Formation)", "verso": "accord", "source": "D2", "reperes": {"D2": 1},
             "repetitions": 0, "vue_le": None, "fsrs": None, "sujet": "CEJM", "origine": "fiche"}
    monkeypatch.setattr(db, "prochaine_carte", lambda paquet=None, nouvelles_max=None: vu.update(limite=nouvelles_max) or carte)
    monkeypatch.setattr(db, "nb_cartes_a_revoir", lambda rev_id=None, nouvelles_max=None: 4)
    monkeypatch.setattr(nt.profil, "nouvelles_max", lambda compte_id=None: 10)
    r = site.get("/cartes/session?paquet=7")
    assert vu["limite"] is None and "4 points à revoir" in r.text and "Mémoriser" in r.text and "nouveau point" in r.text
    r = site.get("/cartes/session")
    assert vu["limite"] == 10 and "point de ta fiche « CEJM »" in r.text


# --- Worker ------------------------------------------------------------------

def test_le_jury_note_l_oral(monkeypatch):
    import importlib
    monkeypatch.setenv("KDRIVE_INBOX_ID", "10")
    monkeypatch.setenv("KDRIVE_ETUDES_ID", "1")
    from claunote import worker as w
    w = importlib.reload(w)
    vu = {"maj": []}
    rendu = _oral(oral={"statut": "a_corriger", "reponses": {"0": {"texte": "DORA", "duree": 30}}, "passages": [{"le": "x", "note": 8}]})
    monkeypatch.setattr(db, "oraux_a_corriger", lambda: [rendu])
    monkeypatch.setattr(db, "maj_oral", lambda rev_id, o: vu["maj"].append((rev_id, o)))
    monkeypatch.setattr(w.agent, "forfait_autorise", lambda: True)
    monkeypatch.setattr(w.revision, "corriger_oral", lambda rev, rep: vu.update(rep=rep) or {"note": 15, "questions": []})
    monkeypatch.setattr(w.notifications, "oral_corrige", lambda rev, c: vu.update(notif=c["note"]))
    w.corriger_oraux()
    rev_id, o = vu["maj"][-1]
    assert rev_id == 6 and o["statut"] == "corrige" and o["correction"]["note"] == 15 and vu["notif"] == 15
    assert [p["note"] for p in o["passages"]] == [8, 15] and vu["rep"] == {"0": {"texte": "DORA", "duree": 30}}
    # Réponse illisible du jury : erreur affichée, bouton « Renvoyer au jury »
    monkeypatch.setattr(w.revision, "corriger_oral", lambda rev, rep: (_ for _ in ()).throw(ErreurAgent("illisible")))
    w.corriger_oraux()
    assert vu["maj"][-1][1]["statut"] == "erreur" and "illisible" in vu["maj"][-1][1]["erreur"]
    # Compte sans forfait (et demande pas acceptée) : pas de note
    monkeypatch.setattr(w.agent, "forfait_autorise", lambda: False)
    w.corriger_oraux()
    assert vu["maj"][-1][1]["erreur"] == w.SANS_FORFAIT
    # Sur demande, accepté par l'admin : noté ORAL_PAR_ACCORD fois, pas à l'infini (Recommencer → Rendre en boucle)
    accepte = {**rendu, "validation": "acceptee"}
    monkeypatch.setattr(db, "oraux_a_corriger", lambda: [accepte])
    monkeypatch.setattr(w.revision, "corriger_oral", lambda rev, rep: {"note": 12, "questions": []})
    w.corriger_oraux()
    assert vu["maj"][-1][1]["statut"] == "corrige"
    accepte["oral"] = {**accepte["oral"], "passages": [{"le": "x", "note": 8}] * w.ORAL_PAR_ACCORD}
    monkeypatch.setattr(w.revision, "corriger_oral", lambda rev, rep: pytest.fail("pas de nouvel appel à Claude"))
    w.corriger_oraux()
    assert vu["maj"][-1][1]["erreur"] == w.ORAL_ACCORD_EPUISE
