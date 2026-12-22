"""« Explique-moi ça » dans un vrai Chromium : le menu suit la sélection, au doigt et à la souris."""
import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from claunote import db, question  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import _cours, page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
TEXTE = ("# Suites\n\nUne suite géométrique vérifie $u_n = u_0 \\times q^n$ pour tout entier.\n\nLa **raison** est constante.\n\n"
         + "\n\n".join(f"Paragraphe {i} du cours, assez long pour remplir l'écran d'un téléphone." for i in range(40)))
CHOISIR = """([debut, fin]) => {
  const z = document.querySelector(".transcription"), tous = [...z.querySelectorAll("p, li")];
  const a = tous.find((p) => p.textContent.includes(debut)), b = tous.find((p) => p.textContent.includes(fin));
  a.scrollIntoView({ block: "center" });
  const r = document.createRange(); r.setStart(a, 0); r.setEnd(b, b.childNodes.length);
  const s = getSelection(); s.removeAllRanges(); s.addRange(r);
}"""


@pytest.fixture
def cours(page, monkeypatch):  # noqa: F811
    i = _cours()
    with db.connect() as c:
        c.execute("UPDATE documents SET transcription = %s WHERE id = %s", (TEXTE, i))
    monkeypatch.setattr(question, "demander", lambda tache, prompt, cwd, lire, **k: (lire("C'est une multiplication répétée."), "sonnet"))
    return i


def _telephone(page):  # noqa: F811
    """La même session, au doigt et en 390 px."""
    ctx = page.context.browser.new_context(service_workers="block", base_url=page.url.split("/", 3)[0] + "//" + page.url.split("/")[2],
                                           viewport={"width": 390, "height": 760}, has_touch=True, is_mobile=True,
                                           storage_state=page.context.storage_state())
    return ctx.new_page()


def _conversations():
    with db.connect() as c:
        return c.execute("SELECT count(*) AS n FROM messages WHERE passage IS NOT NULL").fetchone()["n"]


def test_souris_expliquer(page, cours):  # noqa: F811
    page.goto(f"/doc/{cours}")
    page.wait_for_selector(".math[data-katex]")
    menu = page.locator("#menu-passage")
    expect(menu).to_be_hidden()
    boite = page.locator(".transcription p").first
    boite.scroll_into_view_if_needed()
    b = boite.bounding_box()
    page.mouse.move(b["x"] + 2, b["y"] + b["height"] / 2)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] - 2, b["y"] + b["height"] / 2, steps=5)
    page.wait_for_timeout(300)
    expect(menu).to_be_hidden()                 # pas pendant qu'on sélectionne
    page.mouse.up()
    expect(menu).to_be_visible()
    m = menu.bounding_box()
    assert b["y"] < m["y"] < b["y"] + b["height"] + 30 and m["x"] >= 0
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    assert _conversations() == 0                # sélectionner n'envoie rien
    page.evaluate(CHOISIR, ["Une suite", "Une suite"])
    page.evaluate("getSelection().removeAllRanges()")
    page.wait_for_timeout(300)
    page.evaluate(CHOISIR, ["Une suite", "Une suite"])
    expect(menu).to_be_visible()
    page.keyboard.press("Tab")
    expect(menu.get_by_role("button", name="Expliquer")).to_be_focused()
    page.keyboard.press("Enter")
    page.wait_for_url("**/demander/*")
    assert "$" not in page.locator("h1").first.inner_text()   # formule lisible dans le titre
    expect(page.locator(".msg.eleve blockquote .math")).to_have_count(1)   # la formule, pas son texte écrit trois fois
    expect(page.locator(".msg.reponse .texte")).to_contain_text("multiplication", timeout=10000)
    with db.connect() as c:
        p = c.execute("SELECT passage FROM messages WHERE passage IS NOT NULL").fetchone()["passage"]
    assert p["texte"] == "Une suite géométrique vérifie $u_n = u_0 \\times q^n$ pour tout entier."
    assert page.erreurs == []


def test_doigt_carte_preremplie(page, cours):  # noqa: F811
    tel = _telephone(page)
    tel.goto(f"/doc/{cours}")
    tel.locator("h1").first.tap()                      # au doigt
    menu = tel.locator("#menu-passage")
    tel.evaluate(CHOISIR, ["La raison", "La raison"])
    expect(menu).to_be_visible()
    m, onglets = menu.bounding_box(), tel.locator("nav.onglets").bounding_box()
    assert m["y"] + m["height"] <= onglets["y"] and m["x"] >= 0 and m["x"] + m["width"] <= 390
    assert all(b.bounding_box()["height"] >= 44 for b in menu.get_by_role("button").all())
    # iOS efface la sélection au toucher : le passage est retenu quand même
    tel.evaluate("document.getElementById('menu-passage').addEventListener('pointerdown', () => getSelection().removeAllRanges())")
    menu.get_by_role("button", name="En faire une carte").tap()
    expect(tel.locator("#carte-recto")).to_have_value("La raison est constante.")
    expect(tel.locator("#carte-verso")).to_be_focused()
    tel.fill("#carte-verso", "q")
    tel.locator("#fenetre-carte .principal").tap()
    expect(tel.locator("#fenetre-carte")).to_be_hidden()
    expect(tel.locator(".retour-action")).to_contain_text("Carte ajoutée")
    with db.connect() as c:
        k = c.execute("SELECT k.*, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id WHERE k.a_la_main").fetchall()
    assert [(x["recto"], x["verso"], x["reperes"][x["source"]]) for x in k] == [("La raison est constante.", "q", cours)]
    assert tel.evaluate("document.documentElement.scrollWidth") <= 390
    # Saisie en série : une carte au recto très long, listée dessous, n'élargit pas la page
    tel.goto("/cartes/nouvelle")
    tel.fill("#carte-recto", "Un recto assez long pour dépasser la largeur d'un téléphone " * 3)
    tel.fill("#carte-verso", "x")
    tel.locator("[data-carte-main] .principal").tap()
    expect(tel.locator(".cartes-ajoutees li")).to_be_visible()
    assert tel.evaluate("document.documentElement.scrollWidth") <= 390
    assert tel.locator("#carte-recto").bounding_box()["width"] < 370


def test_passage_long_au_verso_brouillon_garde(page, cours):  # noqa: F811
    page.goto(f"/doc/{cours}")
    page.evaluate(CHOISIR, ["Une suite", "La raison"])
    page.click("[data-passage-carte]")
    expect(page.locator("#carte-recto")).to_be_focused()
    assert "\n\nLa raison est constante." in page.input_value("#carte-verso")
    page.click("[data-fermer-carte]")            # rien ajouté au passage : pas un brouillon
    page.evaluate("getSelection().removeAllRanges()")
    page.wait_for_timeout(300)
    page.evaluate(CHOISIR, ["La raison", "La raison"])
    page.click("[data-passage-carte]")
    page.fill("#carte-verso", "commencé")
    page.click("[data-fermer-carte]")
    page.evaluate(CHOISIR, ["Une suite", "Une suite"])
    page.click("[data-passage-carte]")
    page.click("dialog.confirmation .confirmation-garder")   # « Remplacer la carte commencée ? » : non
    expect(page.locator("#carte-verso")).to_have_value("commencé")
    assert page.erreurs == []


def test_trop_long_hors_du_cours_et_sans_reseau(page, cours):  # noqa: F811
    page.goto(f"/doc/{cours}")
    menu = page.locator("#menu-passage")
    page.evaluate("const r = document.createRange(); r.selectNodeContents(document.querySelector('h1')); getSelection().addRange(r)")
    page.wait_for_timeout(400)
    expect(menu).to_be_hidden()                  # le titre n'est pas le texte du cours
    with db.connect() as c:
        c.execute("UPDATE documents SET transcription = %s WHERE id = %s", ("mot " * 1500 + "\n\nfin courte", cours))
    page.goto(f"/doc/{cours}")
    page.evaluate(CHOISIR, ["mot", "mot"])
    expect(menu).to_contain_text("trop long")
    expect(menu.get_by_role("button")).to_have_count(0)
    page.evaluate(CHOISIR, ["fin courte", "fin courte"])
    expect(menu.get_by_role("button")).to_have_count(2)
    page.context.set_offline(True)
    menu.get_by_role("button", name="Expliquer").click()
    expect(menu).to_contain_text("Pas de réseau")
    page.context.set_offline(False)
    assert _conversations() == 0
    menu.get_by_role("button", name="Expliquer").dblclick(no_wait_after=True)
    page.wait_for_url("**/demander/*")
    assert _conversations() == 1
