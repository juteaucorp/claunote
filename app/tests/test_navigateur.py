"""Parcours dans un vrai navigateur (Chromium, pytest-playwright) : ce que les tests HTTP ne voient pas.

    pytest ──► uvicorn (fil à part, mêmes fausses données que test_site) ◄── Chromium (iPhone 390 px, PC, sombre)

Vérifie à chaque PR : aucune erreur JavaScript sur les pages principales (un script cassé = plus d'animations,
cf. #169), rien ne déborde en largeur sur iPhone, la barre d'onglets du bas est là, le mode sombre s'applique.
Sauté si Chromium n'est pas installé (python -m playwright install --with-deps chromium).
"""
import socket
import threading
import time

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Error as ErreurPlaywright, sync_playwright  # noqa: E402

from tests.test_site import anonyme  # noqa: E402,F401  (mêmes fausses données que les tests HTTP)

PAGES = ["/bibliotheque", "/reviser", "/actualites", "/notes", "/agenda", "/reglages", "/deposer", "/progression", "/cartes", "/etat", "/organiser", "/archives", "/comptes"]
IPHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 1, "is_mobile": True, "has_touch": True,
          "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
                        "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"}


def _chromium():
    try:
        p = sync_playwright().start()
        return p, p.chromium.launch()
    except ErreurPlaywright as e:
        pytest.skip(f"Chromium absent : {e.message.splitlines()[0]}")


class _Ligne(dict):
    """Ligne vide : toute colonne vaut 0 (les comptages), pour les requêtes que test_site ne simule pas."""
    def __missing__(self, cle):
        return 0


class _BaseVide:
    """Base de données vide pour ce qui n'est pas simulé dans test_site : les pages s'affichent « sans rien »."""
    rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return self

    def fetchall(self):
        return []

    def fetchone(self):
        return _Ligne()

    def __iter__(self):
        return iter([])

    def transaction(self):
        return self

    def cursor(self, *a, **k):
        return self


@pytest.fixture
def site(anonyme, monkeypatch):  # noqa: F811
    import uvicorn

    from claunote import db, main
    monkeypatch.setattr(db, "connect", lambda *a, **k: _BaseVide())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serveur = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    fil = threading.Thread(target=serveur.run, daemon=True)
    fil.start()
    while not serveur.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    serveur.should_exit = True
    fil.join(5)


@pytest.fixture
def navigateur():
    p, chromium = _chromium()
    yield chromium
    chromium.close()
    p.stop()


def _connecter(contexte, site):
    page = contexte.new_page()
    erreurs = []
    page.on("pageerror", lambda e: erreurs.append(f"{page.url} : {e}"))
    page.on("console", lambda m: m.type == "error" and "Failed to load resource" not in m.text
            and erreurs.append(f"{page.url} : console {m.text}"))
    page.goto(f"{site}/connexion")
    page.fill("input[name=utilisateur]", "admin")
    page.fill("input[name=mot_de_passe]", "claunote")
    with page.expect_navigation():
        page.press("input[name=mot_de_passe]", "Enter")
    page.wait_for_load_state("networkidle")
    assert "/connexion" not in page.url, "connexion refusée"
    return page, erreurs


def test_iphone_pages_sans_erreur_ni_debordement(site, navigateur):
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    for chemin in PAGES:
        r = page.goto(site + chemin)
        assert r.status == 200, f"{chemin} : {r.status}"
        page.wait_for_load_state("networkidle")
        largeur = page.evaluate("document.documentElement.scrollWidth")
        assert largeur <= 390, f"{chemin} déborde : {largeur} px de large sur un écran de 390"
        assert page.locator("nav.onglets").is_visible(), \
            f"{chemin} : barre d'onglets du bas absente"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_pc_et_mode_sombre(site, navigateur):
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, color_scheme="dark")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/bibliotheque")
    page.wait_for_load_state("networkidle")
    fond = page.evaluate("getComputedStyle(document.documentElement).backgroundColor")
    rgb = [int(x) for x in fond[fond.index("(") + 1:fond.index(")")].split(",")[:3]]
    assert sum(rgb) / 3 < 80, f"mode sombre non appliqué (fond {fond})"
    assert page.evaluate("document.documentElement.scrollWidth") <= 1280
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_note_overtype_et_formule(site, navigateur):
    """OverType : le Markdown se met en forme en écrivant, le champ garde son nom ; ∑ ouvre le clavier MathLive."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/notes/nouvelle")
    page.wait_for_load_state("networkidle")
    assert page.locator(".boite-overtype textarea#texte-note[name=contenu]").count() == 1
    page.locator("#texte-note").fill("## Titre\n\nDu **gras** ici")
    page.wait_for_timeout(200)
    apercu = page.locator(".boite-overtype .overtype-preview")
    assert apercu.locator("strong").count() >= 1 and "gras" in apercu.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    # Texte posé par la page (case cochée, conflit…) : la mise en forme suit
    page.evaluate("document.getElementById('texte-note').value = 'Nouveau **texte**'")
    assert "Nouveau" in apercu.inner_text()
    # Aperçu : tout l'éditeur se cache
    page.evaluate("document.getElementById('texte-note').hidden = true")
    assert not page.locator(".boite-overtype").is_visible()
    page.evaluate("document.getElementById('texte-note').hidden = false")
    page.click("#bouton-formule")
    page.wait_for_selector("math-field.champ-maths", timeout=15000)
    page.evaluate("document.querySelector('math-field').value = '\\\\frac{1}{2}'")
    page.click("#valider-formule")
    assert "$\\frac{1}{2}$" in page.locator("#texte-note").input_value()
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_menus_restent_dans_l_ecran(site, navigateur):
    """Floating UI : le menu ••• de l'en-tête s'ouvre dans l'écran (PC)."""
    contexte = navigateur.new_context(viewport={"width": 1100, "height": 700})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/bibliotheque")
    page.wait_for_load_state("networkidle")
    menu = page.locator("details.menu-plus").first
    if menu.count():
        menu.locator("summary").click()
        page.wait_for_timeout(300)
        boite = menu.locator(".feuille-haut").bounding_box()
        assert boite and boite["x"] >= 0 and boite["x"] + boite["width"] <= 1100 and boite["y"] + 10 < 700
        assert "feuille-flottante" in menu.locator(".feuille-haut").get_attribute("class")
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_onglets_a_glisser(site, navigateur):
    """SortableJS : glisser une rubrique change sa position (les menus « Position » suivent)."""
    contexte = navigateur.new_context(viewport={"width": 1100, "height": 900})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    page.wait_for_load_state("networkidle")
    lignes = page.locator("#ordre-rubriques tr[data-cle]")
    if lignes.count() >= 2:
        premiere = lignes.nth(0).get_attribute("data-cle")
        source, cible = lignes.nth(0).locator(".glisser-rubrique"), lignes.nth(2)
        sb, cb = source.bounding_box(), cible.bounding_box()
        page.mouse.move(sb["x"] + sb["width"] / 2, sb["y"] + sb["height"] / 2)
        page.mouse.down()
        for i in range(1, 11):
            page.mouse.move(sb["x"] + 10, sb["y"] + (cb["y"] + cb["height"] - sb["y"]) * i / 10)
            page.wait_for_timeout(30)
        page.mouse.up()
        page.wait_for_timeout(300)
        assert lignes.nth(0).get_attribute("data-cle") != premiere
        positions = [lignes.nth(i).locator("select").input_value() for i in range(lignes.count())]
        assert positions == [str(i + 1) for i in range(lignes.count())]
    assert not erreurs, "\n".join(erreurs)
    contexte.close()
