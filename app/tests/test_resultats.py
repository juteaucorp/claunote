"""Page Résultats : statistiques des notes Pronote par période (resultats.py) et sa page."""
import datetime as dt
from zoneinfo import ZoneInfo

from claunote import db, resultats
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from tests.conftest import patcher_site

P = ZoneInfo("Europe/Paris")
MAINTENANT = dt.datetime(2027, 3, 10, 12, tzinfo=P)
v = lambda x: {"genre": 0, "points": x}


def j(m, d, a=2026):
    return dt.datetime(a, m, d, 8, tzinfo=P)


def note(matiere, le, val, classe=None, sur=20, coef=1, periode="Semestre 1", **k):
    return {"matiere": matiere, "le": le, "valeur": v(val), "sur": v(sur), "moyenne_classe": v(classe) if classe else None,
            "note_min": None, "note_max": None, "coefficient": coef, "commentaire": k.get("commentaire", ""),
            "periode": periode, "bonus": k.get("bonus", False), "facultative": k.get("facultative", False)}


def donnees(officielles=True):
    s1 = {"nom": "Semestre 1", "ordre": 1, "debut": j(9, 1), "fin": j(1, 31, 2027), "lu_le": j(2, 2, 2027),
          "moyenne": v(13.5) if officielles else None, "moyenne_classe": v(11.9) if officielles else None,
          "moyennes": [
              {"matiere": "MATHEMATIQUES", "eleve": v(15), "classe": v(11), "min": v(4), "max": v(18), "sur": v(20)},
              {"matiere": "SISR - RESEAUX", "eleve": v(12), "classe": v(12.5), "min": v(6), "max": v(17), "sur": v(20)},
          ] if officielles else []}
    s2 = {"nom": "Semestre 2", "ordre": 2, "debut": j(2, 1, 2027), "fin": j(7, 1, 2027), "lu_le": j(3, 9, 2027),
          "moyenne": None, "moyenne_classe": None, "moyennes": []}
    annee = {"nom": "Année continue", "ordre": 0, "debut": j(9, 1), "fin": j(7, 1, 2027), "lu_le": None,
             "moyenne": None, "moyenne_classe": None, "moyennes": []}
    notes = [
        note("MATHEMATIQUES", j(10, 2), 14, 10),
        note("SISR - RESEAUX", j(10, 9), 8, 5, sur=10),         # 16/20, classe 10/20
        note("MATHEMATIQUES", j(11, 5), 16, 12, coef=2),
        note("CEJM", j(11, 20), 9, 11),
        note("MATHEMATIQUES", j(2, 10, 2027), 17, 12, periode="Semestre 2"),
        note("SISR - RESEAUX", j(2, 20, 2027), 11, 12, periode="Semestre 2"),
        note("SISR - RESEAUX", j(3, 2, 2027), 20, 13, periode="Semestre 2", bonus=True),
    ]
    return {"periodes": [annee, s1, s2], "notes": notes}


def test_onglets_semestres_puis_annee_sans_annee_continue():
    r = resultats.calculer(donnees(), None, MAINTENANT)
    assert [o["nom"] for o in r["onglets"]] == ["Semestre 1", "Semestre 2", "Année"]
    assert r["cle"] == "Semestre 2"   # la période en cours, qui a des notes


def test_periode_avec_moyennes_officielles():
    r = resultats.calculer(donnees(), "Semestre 1", MAINTENANT)
    assert r["moyenne"] == 13.5 and r["classe"] == 11.9 and r["officielle"] and r["ecart"] == 1.6
    m = {l["matiere"]: l for l in r["matieres"]}
    assert m["MATHEMATIQUES"]["eleve"] == 15 and m["MATHEMATIQUES"]["officielle"] and m["MATHEMATIQUES"]["max"] == 18
    assert m["CEJM"]["eleve"] == 9 and not m["CEJM"]["officielle"]     # pas de moyenne officielle : calculée
    assert [l["matiere"] for l in r["matieres"]][0] == "MATHEMATIQUES"  # meilleure matière d'abord
    assert r["nb"] == 4 and r["sur_10"] == 75 and r["au_dessus"] == 3 and r["comparables"] == 4
    assert r["meilleure"]["note"] == 16
    assert [l["matiere"] for l in r["forts"]] == ["MATHEMATIQUES", "CEJM"] or r["forts"][0]["matiere"] == "MATHEMATIQUES"
    assert [l["matiere"] for l in r["faibles"]] == ["CEJM", "SISR - RESEAUX"]
    assert r["avant"] is None


def test_periode_calculee_bonus_et_ecart_avec_la_precedente():
    r = resultats.calculer(donnees(), "Semestre 2", MAINTENANT)
    assert not r["officielle"]
    m = {l["matiere"]: l for l in r["matieres"]}
    # Le bonus de 20 fait monter la moyenne : il compte (11 et 20 → 15,5)
    assert m["SISR - RESEAUX"]["eleve"] == 15.5
    assert m["MATHEMATIQUES"]["avant"] == 2.0 and m["SISR - RESEAUX"]["avant"] == 3.5
    assert r["avant"] == {"nom": "Semestre 1", "ecart": round(r["moyenne"] - 13.5, 2)}


def test_bonus_qui_ferait_baisser_ne_compte_pas():
    notes = [{"matiere": "M", "note": 14, "coef": 1, "bonus": False, "facultative": False},
             {"matiere": "M", "note": 8, "coef": 1, "bonus": False, "facultative": True}]
    assert resultats._calculees(notes) == {"M": 14}


def test_annee_reunit_les_semestres_et_compare():
    r = resultats.calculer(donnees(), "annee", MAINTENANT)
    assert r["nom"] == "Année" and r["nb"] == 7
    m = {l["matiere"]: l for l in r["matieres"]}
    assert m["MATHEMATIQUES"]["eleve"] == 16   # (15 + 17) / 2 : moyenne des deux semestres
    c = r["comparaison"]
    assert c["periodes"] == ["Semestre 1", "Semestre 2"]
    lm = {l["matiere"]: l for l in c["lignes"]}
    assert lm["MATHEMATIQUES"]["valeurs"] == [15, 17] and lm["MATHEMATIQUES"]["ecart"] == 2
    assert lm["CEJM"]["valeurs"] == [9, None] and lm["CEJM"]["ecart"] is None


def test_evolution_et_graphe():
    r = resultats.calculer(donnees(), "Semestre 1", MAINTENANT)
    g = r["graphe"]
    assert len(g["points"]) == 4
    assert g["points"][0]["moi"] == 14 and g["points"][1]["moi"] == 15   # maths 14, réseaux 16 → 15
    # Échelle resserrée, en pairs, 10 visible
    vals = [l["v"] for l in g["grille"]]
    assert vals[0] <= 8 and vals[-1] >= 16 and 10 in vals and all(x % 2 == 0 for x in vals)
    assert g["mois"][0]["nom"] in ("2 oct.", "oct.")
    assert resultats.graphe_evolution(resultats.evolution(resultats._notes20(donnees()["notes"][:1]))) is None


def test_trimestres_et_semestres_on_garde_ceux_qui_ont_des_notes():
    d = donnees()
    d["periodes"] += [{"nom": "Trimestre 1", "ordre": 3, "debut": j(9, 1), "fin": j(11, 30), "lu_le": None,
                       "moyenne": None, "moyenne_classe": None, "moyennes": []}]
    r = resultats.calculer(d, None, MAINTENANT)
    assert [o["nom"] for o in r["onglets"]] == ["Semestre 1", "Semestre 2", "Année"]


def test_rien():
    r = resultats.calculer({"periodes": [], "notes": []}, None, MAINTENANT)
    assert r["onglets"] == [] and r["nb"] == 0 and r["graphe"] is None


def test_absent_et_non_note_ignores():
    d = donnees()
    d["notes"].append({**note("CEJM", j(12, 1), 0), "valeur": {"genre": 1, "points": 0}})
    r = resultats.calculer(d, "Semestre 1", MAINTENANT)
    assert r["nb"] == 4


def _fige(monkeypatch):
    from claunote import main

    class Fige(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return MAINTENANT.astimezone(tz)
    monkeypatch.setattr(main.dt, "datetime", Fige)


def test_page_resultats(client, monkeypatch):
    monkeypatch.setattr(db, "resultats_donnees", donnees)
    monkeypatch.setattr(db, "notes_recentes", lambda limite=20: [
        {"le": MAINTENANT, "matiere": "MATHEMATIQUES", "commentaire": f"DS {i}", "coefficient": 1, "periode": p,
         "valeur": {"genre": 0, "points": i}, "sur": {"genre": 0, "points": 20}, "moyenne_classe": None}
        for i, p in enumerate(["Semestre 1"] * 5 + ["Semestre 2"])])
    _fige(monkeypatch)
    r = client.get("/agenda/resultats?periode=Semestre%201")
    assert r.status_code == 200
    t = r.text
    assert "Moyenne générale · Semestre 1" in t and "13,5" in t and "Classe 11,9" in t and "↗ +1,6" in t
    assert "Évolution de ta moyenne" in t and "Par matière" in t and "Mathematiques" in t
    assert "Répartition des notes" in t and "Dernières notes" in t and "Points forts" in t
    # Les dernières notes d'abord, trois visibles, sans celles d'une autre période
    assert t.index("Dernières notes") < t.index("Moyenne générale") < t.index("Répartition des notes")
    assert "Voir les 2 précédentes" in t and "DS 4" in t and "DS 5" not in t
    assert 'aria-current=page' in t
    assert 'class="barre" style' not in t   # .barre de base.html a un padding : barre plus épaisse que la piste
    # Noms lisibles dans la bulle de la courbe aussi
    assert "MATHEMATIQUES" not in t.split("data-points=")[1].split("'")[1]
    t = client.get("/agenda/resultats?periode=annee").text
    assert "D&#39;une période à l&#39;autre" in t or "D'une période à l'autre" in t
    assert client.get("/agenda/resultats?periode=<script>").status_code == 200   # période inconnue : celle en cours


def test_page_resultats_vide(client, monkeypatch):
    monkeypatch.setattr(db, "resultats_donnees", lambda: {"periodes": [], "notes": []})
    r = client.get("/agenda/resultats")
    assert r.status_code == 200 and "Pas encore de notes" in r.text


def test_page_resultats_reservee_au_droit_agenda(anonyme):
    assert anonyme.get("/agenda/resultats", follow_redirects=False).status_code in (303, 307, 401)


def test_reglage_rythme_pronote(client, monkeypatch):
    from claunote import main, pronote
    patcher_site(monkeypatch, "_noter_reglage", lambda *a: None)
    r = client.post("/reglages/installation/pronote-rythme", data={"minutes": "60"}, follow_redirects=False)
    assert r.status_code == 303 and pronote.intervalle_verification() == 60
    assert client.post("/reglages/installation/pronote-rythme", data={"minutes": "10"}).status_code == 400
    t = client.get("/reglages/installation").text
    assert "Relire Pronote toutes les" in t and '<option value="60" selected>1 h</option>' in t


def test_periode_a_venir_ou_pas_encore_lue_le_dit(client, monkeypatch):
    d = donnees()
    d["notes"] = [n for n in d["notes"] if n["periode"] == "Semestre 1"]
    monkeypatch.setattr(db, "resultats_donnees", lambda: d)
    avant = dt.datetime(2026, 12, 10, 12, tzinfo=P)
    r = resultats.calculer(d, "Semestre 2", avant)
    assert r["statut"] == "a_venir"
    _fige(monkeypatch)
    from claunote import main

    class Dec(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return avant.astimezone(tz)
    monkeypatch.setattr(main.dt, "datetime", Dec)
    t = client.get("/agenda/resultats?periode=Semestre%202").text
    assert "n&#39;a pas encore commencé" in t or "n'a pas encore commencé" in t
    assert "Du 1 févr. au 1 juil." in t
    d["periodes"][1]["lu_le"] = None
    r = resultats.calculer({**d, "notes": []}, "Semestre 1", MAINTENANT)
    assert r["statut"] == "a_lire"


def test_courbe_au_jour_de_paris():
    """La base rend de l'UTC : une note du 10/10 (minuit à Paris) était placée au 9/10."""
    n = note("M", dt.datetime(2026, 10, 9, 22, tzinfo=dt.timezone.utc), 16)
    assert resultats.evolution(resultats._notes20([n]))[0]["jour"] == dt.date(2026, 10, 10)
