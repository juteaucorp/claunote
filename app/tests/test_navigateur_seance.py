"""Session de 10 minutes dans un vrai Chromium, au format iPhone : du bouton de Réviser jusqu'au bilan."""
import pytest

pytest.importorskip("playwright.sync_api")
from claunote import db  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_base_seance import _etat, _tout  # noqa: E402
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
DEBORDE = "document.documentElement.scrollWidth - innerWidth"
PETITES = """(sel) => [...document.querySelectorAll(sel)].filter((e) => e.getClientRects().length && e.getBoundingClientRect().height < 43.5)
  .map((e) => e.textContent.trim())"""


def test_du_bouton_au_bilan(page):  # noqa: F811
    _tout(1)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/reviser")
    page.click(".carte-seance button")
    page.wait_for_url("**/reviser/seance")
    assert page.evaluate(DEBORDE) <= 0
    # Deux cartes au clavier ; la première avec le réseau coupé : la réponse reste à l'écran, puis part
    page.route("**/reviser/seance/repondre", lambda r: r.abort())
    page.keyboard.press(" ")
    page.keyboard.press("3")
    page.wait_for_selector("#pas-parti:not([hidden])")
    assert _etat(1)["faits"] == {}
    page.unroute("**/reviser/seance/repondre")
    page.click("#reessayer")
    page.wait_for_function("() => document.querySelector('#avancement')?.textContent.includes('1 sur 8')")
    page.click(".flashcard")
    page.dblclick(".notes-carte .n4")
    page.wait_for_selector(".choix-q")
    assert len(_etat(1)["faits"]) == 2
    for i in range(6):   # la question ratée, puis le quiz du programme
        page.wait_for_selector("button.large-seance")
        assert page.evaluate(DEBORDE) <= 0 and page.evaluate(PETITES, "main button, .choix-q") == []
        page.locator(".choix-q").nth(i % 2).click()
        page.click("button.large-seance")
        page.wait_for_selector("#suite")
        assert page.evaluate("document.activeElement.id") == "suite"
        page.keyboard.press("Enter")
    page.wait_for_selector("#bilan")
    assert "5/8" in page.inner_text("#bilan") and page.evaluate(DEBORDE) <= 0
    assert page.evaluate(PETITES, "main button, main a.bouton") == []
    page.locator(".tache-seance button").first.click()
    page.wait_for_function("() => document.querySelectorAll('.tache-seance').length === 1")
    with db.pour_compte(1):
        assert [k["faits"] for k in db.campagnes(None) if k["faits"]]
    assert not page.erreurs
