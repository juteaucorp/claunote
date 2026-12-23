"""Les nouveaux menus dans un vrai Chromium : le contrôle qui approche, les onglets de Scolarité, Réglages.

Sauté sans Chromium ou sans CLAUNOTE_TEST_DB (voir test_navigateur.py et test_base_comptes.py).
"""
import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from claunote import db, pronote  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_controle_pret import support  # noqa: E402
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_base_saisie import ajouter  # noqa: E402
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _telephone(p, monkeypatch):
    monkeypatch.setattr(pronote.Client, "etat", lambda self: {"connecte": True})
    p.set_viewport_size({"width": 390, "height": 844})


def _propre(p):
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth"), p.url
    assert p.erreurs == []


def test_du_controle_a_sa_fiche_en_deux_touches(page, monkeypatch):  # noqa: F811
    _telephone(page, monkeypatch)
    with db.pour_compte(1):
        support("fiche", "VLAN et trunk")
        ajouter(titre="VLAN", jours=0)
    page.goto("/reviser")
    _propre(page)
    bouton = page.get_by_role("link", name="Réviser : VLAN, Réseaux")
    assert bouton.bounding_box()["height"] >= 44 and bouton.bounding_box()["y"] < 844   # visible sans défiler
    bouton.click()
    expect(page.get_by_role("heading", name="Contrôle de Réseaux")).to_be_visible()
    _propre(page)
    for lien in page.locator(".pret, .nouvelle-fiche button").all():
        assert lien.bounding_box()["height"] >= 44
    page.get_by_role("link", name="Fiche « VLAN et trunk »").click()
    page.wait_for_url("**/revision/*")
    # « Nouvelle fiche », touchée deux fois : une seule
    page.go_back()
    with db.pour_compte(1), db.connect() as c:
        avant = c.execute("SELECT count(*) AS n FROM revisions WHERE compte_id = 1").fetchone()["n"]
    page.get_by_role("button", name="Nouvelle fiche").dblclick()
    page.wait_for_url("**/revision/*")
    with db.pour_compte(1), db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM revisions WHERE compte_id = 1").fetchone()["n"] == avant + 1


def test_scolarite_onglets_et_anciennes_adresses(page, monkeypatch):  # noqa: F811
    _telephone(page, monkeypatch)
    with db.pour_compte(1):
        loin = ajouter(titre="Contrôle lointain", jours=40)
    page.goto("/agenda")
    onglets = page.get_by_role("navigation", name="Scolarité")
    a_venir, edt = page.locator("#a-venir"), page.locator('.agenda-vue[data-vue="emploi-du-temps"]')
    expect(a_venir).to_be_visible()
    expect(page.get_by_text("Contrôle lointain")).to_be_hidden()
    onglets.get_by_role("link", name="Emploi du temps").focus()
    page.keyboard.press("Enter")                         # au clavier
    expect(edt).to_be_visible()
    expect(a_venir).to_be_hidden()
    assert page.url.endswith("?vue=emploi-du-temps")
    page.reload()
    expect(edt).to_be_visible()
    onglets.get_by_role("link", name="Résultats").click()
    page.wait_for_url("**/agenda/resultats")
    _propre(page)
    page.get_by_role("navigation", name="Scolarité").get_by_role("link", name="À venir").click()
    page.wait_for_url("**/agenda")
    page.locator(".avenir-suite > summary").click()
    expect(page.get_by_text("Contrôle lointain")).to_be_visible()
    _propre(page)
    # Anciens liens (notifications déjà reçues, visite, raccourcis) : ils ouvrent le bon onglet ou le bon repli
    for ancre, attendu in (("#emploi-du-temps", "#emploi-du-temps"), ("#a-venir", "#a-venir"), ("#ical", "#ical"),
                           (f"#ev-{loin[5:]}", f"#ev-{loin[5:]}")):
        page.goto("/bibliotheque")
        page.goto("/agenda" + ancre)
        expect(page.locator(attendu)).to_be_visible()
    _propre(page)


def test_reglages_telephone_et_mes_donnees(page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/reglages")
    _propre(page)
    for lien in page.locator(".ligne-reglage, .revoir-visite a").all():
        assert lien.bounding_box()["height"] >= 44
    page.get_by_role("link", name="Téléphone").click()
    _propre(page)
    page.get_by_role("link", name="Siri et le widget").click()
    page.wait_for_url("**/raccourci#siri-widget")
    expect(page.locator("#siri-widget")).to_be_visible()
    page.goto("/tes-donnees")
    page.get_by_role("link", name="Récemment supprimés").click()
    page.wait_for_url("**/supprimes")
    page.get_by_role("link", name="Réglages", exact=True).first.click()
    page.wait_for_url("**/reglages")
    _propre(page)
