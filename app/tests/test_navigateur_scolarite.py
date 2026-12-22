"""Scolarité dans un vrai Chromium, sur la base de démonstration : ajouter un contrôle, le suivre, simuler une note.

Sauté sans Chromium ou sans CLAUNOTE_TEST_DB (voir test_navigateur.py et test_base_comptes.py).
"""
import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from claunote import db, pronote  # noqa: E402
from tests.demo import graine  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def sans_debordement(p):
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth"), p.url


def test_controle_a_la_main_de_bout_en_bout(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pronote.Client, "etat", lambda self: {"connecte": False})
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/agenda")
    sans_debordement(page)
    page.get_by_role("link", name="Ajouter", exact=True).click()
    sans_debordement(page)
    page.get_by_label("Matière").fill("maths")
    page.get_by_label("Date").fill(graine.dans(6))
    page.get_by_label("Titre").fill("Contrôle sur les suites")
    page.context.set_offline(True)
    page.evaluate("navigator.onLine === false || Object.defineProperty(navigator, 'onLine', {get: () => false})")
    page.locator("form.saisie button").click()
    page.wait_for_timeout(200)
    assert page.get_by_label("Titre").input_value() == "Contrôle sur les suites"   # rien de perdu sans réseau
    page.context.set_offline(False)
    page.evaluate("Object.defineProperty(navigator, 'onLine', {get: () => true})")
    page.locator("form.saisie button").dblclick()
    page.wait_for_url("**/agenda#a-venir")
    ligne = page.locator(".avenir li", has_text="Contrôle sur les suites")
    expect(ligne).to_have_count(1)
    expect(ligne).to_contain_text("Mathématiques")
    for b in ligne.locator(".avenir-gestes button, .avenir-gestes .bouton").all():
        assert b.bounding_box()["height"] >= 44 and b.bounding_box()["width"] >= 44
    ligne.get_by_role("button", name="Marquer fait").click()
    expect(ligne.get_by_role("button", name="Remettre à faire")).to_be_visible()
    ligne.get_by_role("button", name="Supprimer").click()
    expect(ligne).to_have_count(0)
    page.get_by_role("button", name="Annuler").click()
    page.wait_for_url("**/agenda*")
    expect(ligne).to_have_count(1)
    sans_debordement(page)
    assert page.erreurs == []


def test_simulateur_repond_pendant_la_frappe(page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    with db.pour_compte(1):
        matieres = sorted({x["matiere"] for x in db.resultats_donnees()["notes"]})
    page.goto("/agenda/resultats")
    zone = page.locator("#simu-reponse")
    page.locator(".simu select").select_option(matieres[0])
    page.get_by_label("Et si j'ai").fill("14,5")
    expect(zone).to_contain_text("Ta moyenne devient")
    page.get_by_label("Je vise une moyenne de").fill("20")
    expect(zone).to_contain_text("Impossible en un seul contrôle")
    page.get_by_label("Je vise une moyenne de").press("Enter")   # Entrée : pas de rechargement
    expect(page.get_by_label("Et si j'ai")).to_have_value("14,5")
    assert page.url.endswith("/agenda/resultats")
    page.locator(".simu select").select_option(matieres[-1])        # la graine y met une moyenne inexplicable
    expect(zone).to_contain_text("Pas de prévision")
    expect(zone).not_to_contain_text("Ta moyenne devient")
    sans_debordement(page)
    assert page.erreurs == []
    page.context.set_offline(True)
    page.get_by_label("Et si j'ai").fill("3")
    expect(zone).to_contain_text("vérifie ton réseau")
