"""Flashcards à la main dans un vrai Chromium : saisie en série, réseau coupé, correction pendant une révision."""
import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from claunote import db  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _a_la_main():
    with db.connect() as c:
        return [(k["recto"], k["verso"]) for k in c.execute("SELECT recto, verso FROM cartes WHERE a_la_main ORDER BY id")]


def test_serie_clavier_puis_annuler(page):  # noqa: F811
    page.goto("/cartes/nouvelle")
    for recto, verso in (("SSH ?", "22"), ("DNS ?", "53")):
        page.fill("#carte-recto", recto)
        page.press("#carte-recto", "Tab")
        page.fill("#carte-verso", verso)
        page.press("#carte-verso", "Control+Enter")
        expect(page.locator(".cartes-ajoutees li").filter(has_text=recto)).to_be_visible()
        expect(page.locator("#carte-recto")).to_have_value("")
        expect(page.locator("#carte-recto")).to_be_focused()   # la suivante s'écrit sans toucher la souris
    assert _a_la_main() == [("SSH ?", "22"), ("DNS ?", "53")]
    page.locator(".cartes-ajoutees li").filter(has_text="DNS ?").get_by_role("button").click()
    expect(page.locator(".cartes-ajoutees li").filter(has_text="DNS ?")).to_have_count(0)
    assert _a_la_main() == [("SSH ?", "22")]
    assert page.erreurs == []


def test_reseau_coupe_rien_de_perdu(page):  # noqa: F811
    page.goto("/cartes/nouvelle")
    page.context.set_offline(True)
    page.fill("#carte-recto", "SSH ?")
    page.fill("#carte-verso", "22")
    page.click("[data-carte-main] .principal")
    expect(page.locator(".etat-carte")).to_contain_text("réseau")
    expect(page.locator("#carte-verso")).to_have_value("22")
    page.context.set_offline(False)
    page.goto("/cartes")                       # partie sans envoyer : le brouillon attend
    page.goto("/cartes/nouvelle")
    expect(page.locator("#carte-recto")).to_have_value("SSH ?")
    page.dblclick("[data-carte-main] .principal")   # double toucher
    expect(page.locator(".cartes-ajoutees li")).to_have_count(1)
    page.wait_for_timeout(500)
    assert _a_la_main() == [("SSH ?", "22")]


def test_corriger_pendant_la_revision(page):  # noqa: F811
    page.goto("/cartes/nouvelle")
    page.fill("#carte-recto", "SSH ?")
    page.fill("#carte-verso", "21")
    page.click("[data-carte-main] .principal")
    expect(page.locator(".cartes-ajoutees li")).to_have_count(1)
    with db.connect() as c:
        paquet = c.execute("SELECT revision_id AS r FROM cartes WHERE a_la_main").fetchone()["r"]
    page.goto(f"/cartes/session?paquet={paquet}")
    page.click(".carte-actions a")
    page.fill("#carte-verso", "22")
    page.click(".saisie-carte .principal")
    page.wait_for_url(f"**/cartes/session?paquet={paquet}")
    page.keyboard.press(" ")
    expect(page.locator(".verso")).to_contain_text("22")
