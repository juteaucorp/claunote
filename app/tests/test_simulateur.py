"""Simulateur de moyenne : retrouver la moyenne de Pronote d'abord, projeter ensuite, refuser sinon."""
import datetime as dt

import pytest

from claunote import db, simulateur
from tests.test_resultats import MAINTENANT, j, note, v
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

M = "MATHEMATIQUES"


def n(val, **k):
    ramenee = k.pop("ramenee", None)
    x = note(M, j(2, 10, 2027), val, periode="Semestre 2", **k)
    if ramenee is not None:
        x["sur"]["ramenee"] = ramenee
    return x


def genre(g):
    return {**n(0), "valeur": {"genre": g, "points": 0}}


def donnees(notes, officielle, **k):
    return {"periodes": [{"nom": "Semestre 1", "debut": j(9, 1), "fin": j(1, 31, 2027), "lu_le": None, "moyennes": []},
                         {"nom": "Semestre 2", "debut": j(2, 1, 2027), "fin": j(7, 1, 2027), "lu_le": j(3, 9, 2027),
                          "moyennes": [{"matiere": M, "eleve": v(officielle) if officielle is not None else None, "sur": v(20)}] * k.get("fois", 1)}],
            "notes": notes}


def simuler(notes, officielle, cle="Semestre 2", maintenant=MAINTENANT, **champs):
    return simulateur.preparer(donnees(notes, officielle), cle, champs, maintenant)


def test_note_qu_il_faut_et_ce_qu_elle_donne():
    s = simuler([n(10), n(14, coef=2)], 12.67, vise="13", note="14,5", coef="1")
    assert "refus" not in s and s["actuelle"] == "12,67"
    assert s["il_faut"]["chiffre"] == "Au moins 14/20"            # (10 + 28 + 14) / 4 = 13
    assert s["si_jai"]["chiffre"] == "Ta moyenne devient 13,13" and s["si_jai"]["texte"] == "Avec 14,5/20 : 0,46 de plus que maintenant."
    # L'aller-retour tombe juste : la note annoncée suffit, un centième de moins ne suffit pas
    s = simuler([n(10), n(13)], 11.5, vise="12,2", coef="3")
    x = float(s["il_faut"]["chiffre"].split()[-1].split("/")[0].replace(",", "."))
    assert (23 + 3 * x) / 5 >= 12.2 > (23 + 3 * (x - 0.01)) / 5


def test_impossible_et_deja_assure_dits_clairement():
    s = simuler([n(8), n(9)], 8.5, vise="15")
    assert s["il_faut"] == {"ton": "non", "chiffre": "Impossible en un seul contrôle",
                            "texte": "Même avec 20/20, ta moyenne serait de 12,33."}
    assert simuler([n(18), n(18)], 18, vise="12")["il_faut"]["chiffre"] == "C'est déjà assuré"
    assert simuler([n(12)], 12, note="12")["si_jai"]["texte"] == "Avec 12/20 : elle ne bouge pas."


@pytest.mark.parametrize("notes, officielle", [
    ([n(8, sur=10, ramenee=False), n(10)], 12),               # (8 + 10) / 30 : la note sur 10 pèse moitié
    ([n(8, sur=10, ramenee=True), n(10)], 13),                # 16/20 et 10/20
    ([n(8, sur=10), n(10)], 12), ([n(8, sur=10), n(10)], 13),   # pas encore dit par Pronote : les deux lectures essayées
    ([n(10), n(5, facultative=True)], 10), ([n(10), n(14, facultative=True)], 12),
    ([n(10), n(14, bonus=True)], 14), ([n(10), n(6, bonus=True)], 10),
    ([n(10), genre(1), genre(2), genre(3)], 10),                # absent, dispensé, non noté
    ([n(10), genre(6)], 5), ([n(10), genre(7)], 5),              # Abs 0, N.Rdu 0
    ([n(10), n(20, coef=0)], 10), ([n(12.345), n(12.34)], 12.34)])
def test_retrouve_la_moyenne_de_pronote(notes, officielle):
    s = simuler(notes, officielle, note="10")
    assert "refus" not in s and s["si_jai"]


@pytest.mark.parametrize("notes, officielle, mot", [
    ([n(10), n(14)], 13, "Claunote trouve 12 et Pronote affiche 13"), ([n(10), n(14)], None, "ne donne pas encore ta moyenne"),
    ([n(10, coef=None), n(14)], 12, "coefficient"), ([genre(1)], 12, "aucune note chiffrée"), ([], 12, "aucune note chiffrée")])
def test_refuse_au_lieu_d_inventer(notes, officielle, mot):
    s = simuler(notes, officielle, vise="12", note="14")
    assert mot in s["refus"] and "il_faut" not in s and "si_jai" not in s


def test_deux_moyennes_pour_une_matiere():
    s = simulateur.preparer(donnees([n(10)], 10, fois=2), "Semestre 2", {"note": "14"}, MAINTENANT)
    assert "plusieurs moyennes" in s["refus"]


def test_autre_bareme_on_ne_sait_pas_comment_le_prof_comptera():
    s = simuler([n(10), n(10)], 10, sur="10", note="10", vise="12")
    assert s["si_jai"]["chiffre"] == "Ta moyenne serait entre 12 et 13,33"    # 30/50 ou 40/60
    assert s["il_faut"]["chiffre"] == "Au moins 10/10" and "Peut-être seulement 8/10" in s["il_faut"]["texte"]
    s = simuler([n(10), n(10)], 10, sur="10", vise="13")
    assert s["il_faut"]["chiffre"] == "Pas sûr d'y arriver" and "la ramène sur 20" in s["il_faut"]["texte"]
    assert "10/10 ne suffit pas" in s["il_faut"]["texte"]
    s = simuler([n(10), n(10)], 10, sur="10", vise="19")
    assert "Même avec 10/10, ta moyenne serait entre 12 et 13,33." == s["il_faut"]["texte"]


def test_deux_lectures_justes_donnent_une_fourchette():
    """Une seule note sur 10, sans savoir si elle est ramenée : la moyenne d'aujourd'hui est la même, pas celle d'après."""
    assert "entre" in simuler([n(8, sur=10)], 16, note="10")["si_jai"]["chiffre"]
    assert "entre" not in simuler([n(8, sur=10, ramenee=True)], 16, note="10")["si_jai"]["chiffre"]


def test_facultative_change_d_avis_avec_la_nouvelle_note():
    """12 facultatif ne compte pas à 14 de moyenne, mais compte si elle tombe à 7."""
    s = simuler([n(14), n(12, facultative=True)], 14, note="0")
    assert s["si_jai"]["chiffre"] == "Ta moyenne devient 8,67"


@pytest.mark.parametrize("champs, champ", [
    ({"coef": "0"}, "coef"), ({"coef": "abc"}, "coef"), ({"sur": "0"}, "sur"), ({"sur": "nan"}, "sur"), ({"vise": "21"}, "vise"),
    ({"note": "11", "sur": "10"}, "note"), ({"note": "-1"}, "note"), ({"note": "1e3"}, "note")])
def test_saisie_fausse_expliquee(champs, champ):
    s = simuler([n(10)], 10, **champs)
    assert list(s["erreurs"]) == [champ] and "il_faut" not in s and "si_jai" not in s


def test_periode_en_cours_seulement():
    assert simuler([n(10)], 10, cle="annee")["periode"] == "Semestre 2"
    assert simuler([n(10)], 10, cle="Semestre 1") is None                                    # finie
    assert simuler([n(10)], 10, maintenant=dt.datetime(2027, 8, 1, tzinfo=MAINTENANT.tzinfo)) is None
    assert simulateur.preparer({"periodes": [], "notes": []}, None, {}, MAINTENANT) is None


# --- La page ------------------------------------------------------------------------------------------------

@pytest.fixture
def page(client, monkeypatch):  # noqa: F811
    maintenant = dt.datetime.now(MAINTENANT.tzinfo)
    d = donnees([n(10), n(14)], 12)
    d["periodes"] = [d["periodes"][1] | {"debut": maintenant - dt.timedelta(days=30), "fin": maintenant + dt.timedelta(days=60)}]
    monkeypatch.setattr(db, "resultats_donnees", lambda: d)
    return client


def test_page_et_reponse_seule(page):
    t = page.get("/agenda/resultats").text
    assert "Simuler ma prochaine note" in t and "retrouvée par le calcul" in t
    params = {"periode": "Semestre 2", "matiere": M, "vise": "13"}
    seule = page.get("/agenda/resultats/simuler", params=params, headers={"HX-Request": "true"}).text
    assert "Au moins 15/20" in seule and "<form" not in seule
    entiere = page.get("/agenda/resultats/simuler", params=params).text     # sans JavaScript
    assert "Au moins 15/20" in entiere and 'value="13"' in entiere and "<h1>Scolarité" in entiere
    t = page.get("/agenda/resultats/simuler", params={"note": '"><script>x', "matiere": "<b>"}).text
    assert "<script>x" not in t and "Écris un nombre" in t


def test_matiere_du_prochain_controle_choisie_d_avance(page, monkeypatch):
    d = db.resultats_donnees()
    d["notes"].append({**n(9), "matiere": "ANGLAIS"})
    assert '<option value="ANGLAIS" selected>' in page.get("/agenda/resultats").text
    monkeypatch.setattr(db, "evenements_a_venir", lambda *a, **k: [
        {"id": "eval:9", "genre": "evaluation", "matiere": "Maths", "titre": "DS", "description": "", "fait": False,
         "revision_id": None, "le": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)}])
    assert f'<option value="{M}" selected>' in page.get("/agenda/resultats").text


def test_deconnecte(anonyme):  # noqa: F811
    assert anonyme.get("/agenda/resultats/simuler", follow_redirects=False).status_code in (303, 307, 401)
