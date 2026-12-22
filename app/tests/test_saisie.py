"""Contrôles et devoirs ajoutés à la main (saisie.py) : fusion avec Pronote et vérification du formulaire, sans base."""
import datetime as dt

import pytest

from claunote import journee, pronote, revision, saisie

P = pronote.PARIS
COURS = ["CEJM", "Mathématiques", "Réseaux", "Systèmes"]


def ev(ident, matiere, le, genre="evaluation", **k):
    return {"id": ident, "genre": genre, "matiere": matiere, "le": le, "titre": "", "description": "", "fait": False,
            "revision_id": None, "compte_id": 1, **k}


J = dt.datetime(2027, 1, 12, tzinfo=P)
H = J.replace(hour=8, minute=10)


def fondre(*lignes):
    return saisie.fondre(list(lignes), lambda: COURS)


def test_meme_controle_une_seule_ligne_avec_le_texte_saisi():
    s = ev("main:1", "Réseaux", J, titre="Contrôle VLAN", description="chapitre 3")
    p = ev("cours:1", "SISR - RESEAUX", H, titre="Contrôle prévu à l'emploi du temps", description="Salle B12", revision_id=7,
           revision_statut="pret")
    [e] = fondre(s, p)
    assert (e["id"], e["titre"], e["description"]) == ("main:1", "Contrôle VLAN", "chapitre 3")
    assert e["le"] == H and e["revision_id"] == 7 and e["revision_statut"] == "pret" and e["pronote"] == [p]
    assert s["le"] == J and "pronote" not in s   # la ligne lue n'est pas modifiée


def test_autre_jour_autre_matiere_ou_autre_compte_restent_separes():
    s = ev("main:1", "Réseaux", J)
    for autre in (ev("cours:1", "SISR - RESEAUX", H + dt.timedelta(days=1)), ev("cours:1", "MATHEMATIQUES", H),
                  ev("cours:1", "SISR - RESEAUX", H, compte_id=2), ev("cours:1", "RESEAUX", H, genre="devoir")):
        assert len(fondre(s, autre)) == 2


def test_soir_a_paris_encore_le_meme_jour():
    """23 h 30 à Paris = 22 h 30 UTC ; minuit à Paris = la veille en UTC : c'est le jour de Paris qui compte."""
    utc = dt.timezone.utc
    assert len(fondre(ev("main:1", "Réseaux", J.astimezone(utc)), ev("cours:1", "RESEAUX", J.replace(hour=23, minute=30).astimezone(utc)))) == 1


@pytest.mark.parametrize("a, b, attendu", [
    ("Maths", "MATHEMATIQUES", True), ("philo", "PHILOSOPHIE", True), ("Anglais", "ANGLAIS LV1", True),
    ("CEJM", "CULTURE ECONOMIQUE, JURIDIQUE ET MANAGERIALE", True), ("Réseaux", "SISR - RESEAUX", True),
    ("Systèmes", "ADMINISTRATION DES SYSTEMES ET DES RESEAUX", False),   # rangé dans Réseaux : deux matières à lui
    ("Anglais", "ALLEMAND LV2", False), ("Maths", "PHYSIQUE-CHIMIE", False), ("", "ANGLAIS", False)])
def test_meme_matiere(a, b, attendu):
    assert saisie.meme_matiere(a, b, COURS) is attendu


def test_devoirs_du_meme_jour_confondus_seulement_si_le_texte_se_ressemble():
    s = ev("main:1", "Maths", J, "devoir", titre="Exercice 3 page 12")
    meme = ev("devoir:1", "MATHEMATIQUES", J, "devoir", titre="Exercices", description="Faire les exercice 3 page 12")
    autre = ev("devoir:2", "MATHEMATIQUES", J, "devoir", titre="Exercice 4 page 12", description="Exercice 4 page 12")
    sortie = fondre(s, meme, autre)
    assert [e["id"] for e in sortie] == ["devoir:2", "main:1"] and sortie[1]["pronote"] == [meme]
    # Coché sur Pronote : fait ici aussi ; un contrôle, lui, a toujours lieu
    assert fondre(s, {**meme, "fait": True})[0]["fait"] is True
    assert fondre(ev("main:1", "Maths", J), ev("devoir:1", "MATHEMATIQUES", J, fait=True))[0]["fait"] is False


def test_deux_saisies_le_meme_jour_restent_deux():
    assert len(fondre(ev("main:1", "Maths", J, titre="Écrit"), ev("main:2", "Maths", J, titre="Oral"), ev("cours:1", "MATHEMATIQUES", H))) == 2


def test_nom_connu():
    assert saisie.nom_connu("maths", COURS) == "Mathématiques" and saisie.nom_connu("RESEAUX", COURS) == "Réseaux"
    assert saisie.nom_connu("Sport", COURS) == "Sport" and saisie.nom_connu("math", ["Mathématiques", "Maths expertes"]) == "math"


def test_formulaire_verifie():
    jour = dt.date(2027, 1, 10)
    ok = dict(genre="evaluation", matiere=" Réseaux ", date="2027-01-12", titre="VLAN\x00", description="a\r\nb ", aujourd_hui=jour)
    v = saisie.valider(**ok)
    assert v == {"genre": "evaluation", "matiere": "Réseaux", "titre": "VLAN", "description": "a\nb", "le": J}
    assert saisie.valider(**{**ok, "date": "2027-01-10"})["le"].date() == jour   # le jour même : oui
    for faux, champ in (({"genre": "x"}, "genre"), ({"matiere": " "}, "matiere"), ({"titre": ""}, "titre"), ({"date": ""}, "date"),
                        ({"date": "2027-01-09"}, "date"), ({"date": "2207-01-12"}, "date"), ({"titre": "x" * 121}, "titre")):
        with pytest.raises(saisie.SaisieInvalide) as e:
            saisie.valider(**{**ok, **faux})
        assert e.value.champ == champ


@pytest.mark.parametrize("titre, sujet", [
    ("Contrôle sur les VLAN", "VLAN"), ("DS n° 2", ""), ("Contrôle", ""), ("Interro de réseaux", ""),
    ("Le contrat de travail", "contrat de travail"), ("DS OSPF multi-aires", "OSPF multi-aires")])
def test_sujet_tire_du_titre(titre, sujet):
    assert pronote.sujet_evaluation({"id": "main:1", "titre": titre, "matiere": "Réseaux"}) == sujet


def test_sujet_de_pronote_inchange():
    assert pronote.sujet_evaluation({"id": "devoir:1", "titre": "Contrôle VLAN", "matiere": "R"}) == "Contrôle VLAN"
    assert pronote.sujet_evaluation({"id": "cours:1", "titre": "Contrôle prévu à l'emploi du temps", "matiere": "R"}) == ""


def test_controle_repere_dans_l_emploi_du_temps():
    c = lambda h, m, **k: {"matiere": m, "debut": J.replace(hour=h), "fin": J.replace(hour=h + 1), **k}  # noqa: E731
    creneaux = [c(8, "MATHEMATIQUES", dispense=True), c(9, "ANGLAIS"), c(10, "MATHEMATIQUES"), c(14, "MATHEMATIQUES")]
    assert saisie.creneaux_de_controle([ev("main:1", "Maths", J)], creneaux) == {2}      # sans heure : le premier de la journée
    [e] = fondre(ev("main:1", "Maths", J), ev("cours:1", "MATHEMATIQUES", J.replace(hour=14)))
    assert saisie.creneaux_de_controle([e], creneaux) == {3}                                   # Pronote donne l'heure
    assert saisie.creneaux_de_controle([ev("main:1", "Maths", J, fait=True)], creneaux) == set()


def test_siri_cite_la_saisie_et_marque_le_cours(monkeypatch):
    monkeypatch.setattr(journee.fonctions, "active", lambda f: f == "scolarite")
    monkeypatch.setattr(journee.alertes, "cours_annules", lambda j: [])
    monkeypatch.setattr(journee.emploi_du_temps, "connu", lambda j: True)
    monkeypatch.setattr(journee.emploi_du_temps, "jours", lambda j, n: [{"date": J.date(), "creneaux": [
        {"matiere": "MATHEMATIQUES", "debut": H, "fin": H + dt.timedelta(hours=2)}]}])
    monkeypatch.setattr(journee.db, "evenements_a_venir",
                        lambda genre, *a, **k: [ev("main:1", "Mathématiques", J)] if genre == "evaluation" else [])
    r = journee.resume(J.replace(hour=7))
    assert "contrôle de Mathématiques" in r["phrase"] and r["lignes"][0]["genre"] == "controle"


def test_programme_date_a_l_heure_de_paris():
    """Minuit à Paris est encore la veille en UTC (ce que rend la base) : le programme annonçait le devoir un jour trop tôt."""
    texte = revision.entree_programme("", [], [ev("main:1", "Maths", J.astimezone(dt.timezone.utc), titre="DS")])
    assert "mardi 12" in texte
