"""Menu Actualités dans un vrai navigateur : une seule rangée d'onglets, « ••• », « Sujets », et un article lu qui ne saute pas."""
import datetime as dt
import re

import pytest

pytest.importorskip("playwright.sync_api")
from tests.test_actualites import SUJETS, carte  # noqa: E402
from tests.test_navigateur import IPHONE, _attendre, _connecter, navigateur, site  # noqa: E402,F401
from tests.test_site import anonyme  # noqa: E402,F401


@pytest.fixture
def fil(monkeypatch):
    """Huit articles d'aujourd'hui, dont deux déjà lus (7 et 8) ; ce qu'on lit dans la page est retenu."""
    from claunote import db
    lus = {7, 8}

    def articles(*a, **k):
        return [{**carte(i), "publie_le": dt.datetime.now(dt.timezone.utc), "titre": f"Nouvelle numéro {i} {'abcdefgh'[i - 1] * 20}",
                 "favori": False, "lu": i in lus} for i in range(1, 9)], 8
    monkeypatch.setattr(db, "articles", articles)
    monkeypatch.setattr(db, "sujets", lambda **k: [{**SUJETS[0], "n": 1, "recherche_id": None, "recherche_erreur": None}])
    monkeypatch.setattr(db, "flux_liste", lambda **k: [{"id": 1, "titre": "Ex", "url": "https://ex.fr/feed", "categorie": "Linux",
                                                     "sujet_id": None, "releve_le": dt.datetime.now(dt.timezone.utc)}])
    monkeypatch.setattr(db, "histoire_lue", lambda i: lus.add(i) or [i])
    return lus


def _replie(page, i: int) -> bool:
    return page.locator(f"details.deja-lus #a{i}").count() == 1


def test_un_article_lu_reste_en_place_jusqu_au_prochain_chargement(site, navigateur, fil):  # noqa: F811
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    assert _replie(page, 7) and not page.locator("#a7 .titre").is_visible()
    page.locator("#a2 .marquer-lu").click()
    page.evaluate("document.getElementById('contenu').dataset.empreinte = 'avant'")
    page.wait_for_timeout(4200)
    page.evaluate("window.dispatchEvent(new Event('online'))")   # la page se relit toute seule
    _attendre(page, "document.getElementById('contenu').dataset.empreinte !== 'avant'")
    assert fil == {2, 7, 8} and not _replie(page, 2) and _replie(page, 7)
    page.reload()
    assert _replie(page, 2)
    # Lien vers un article rangé (retour de lecture) : le bloc s'ouvre dessus
    page.goto("about:blank")
    page.goto(site + "/actualites#a2")
    page.locator("#a2 .titre").wait_for(state="visible")
    # Clavier : j ne va pas dans un bloc replié
    page.locator("details.deja-lus > summary").click()
    page.wait_for_timeout(400)
    for _ in range(12):
        page.keyboard.press("j")
    assert page.locator(".focus-clavier").get_attribute("id") == "a6"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_onglets_menus_et_loupe_sur_iphone(site, navigateur, fil):  # noqa: F811
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    for chemin, actif in (("/actualites", "Pour toi"), ("/actualites?vue=tout", "Tout"), ("/actualites?vue=favoris", "Favoris"),
                          ("/actualites/failles", "Failles")):
        page.goto(site + chemin)
        page.wait_for_load_state("networkidle")
        onglets = page.locator(".onglets-actu a")
        assert onglets.all_inner_texts() == ["Pour toi", "Tout", "Favoris", "Failles"]
        assert page.locator(".onglets-actu [aria-current=page]").inner_text() == actif
        for i in range(4):   # tous entiers à l'écran, et assez grands pour le doigt
            b = onglets.nth(i).bounding_box()
            assert b["x"] >= 0 and b["x"] + b["width"] <= 390 and b["height"] >= 44, (chemin, i, b)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.goto(site + "/actualites?vue=tout")
    page.wait_for_load_state("networkidle")
    assert not page.locator(".recherche-actu").is_visible()
    page.locator("a.icone-entete[data-ouvrir-recherche]").tap()
    assert page.locator(".recherche-actu").is_visible() and page.get_by_text("Chercher partout").is_visible()
    page.locator(".menu-actu > summary").tap()
    page.wait_for_timeout(400)
    page.locator("[data-affichage=titres]").tap()
    assert page.evaluate("document.documentElement.classList.contains('actu-titres')")
    page.locator("h1").tap()   # toucher ailleurs ferme le menu
    _attendre(page, "!document.querySelector('.menu-actu').open")
    page.locator(".sujets-actu > summary").tap()
    page.get_by_role("link", name="Linux").tap()
    page.wait_for_url(re.compile("categorie=Linux"))
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_pc_les_filtres_s_ouvrent_depuis_le_menu(site, navigateur, fil):  # noqa: F811
    """Sur ordinateur, l'en-tête n'a pas de loupe mais un champ : sans cette entrée, les filtres n'auraient que la touche /."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    page.locator(".menu-actu > summary").click()
    page.get_by_role("button", name="Chercher et filtrer").click()
    assert page.locator(".recherche-actu input[name=q]").evaluate("e => e === document.activeElement")
    page.locator(".menu-actu > summary").click()
    page.wait_for_timeout(700)
    page.get_by_role("button", name="Raccourcis clavier").click()
    assert page.locator(".raccourcis").is_visible()
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_entree_sur_un_menu_n_ouvre_pas_l_article_choisi(site, navigateur, fil):  # noqa: F811
    """Un article choisi avec j, puis Tab jusqu'à « ••• » et Entrée : le menu s'ouvre, l'article non."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    page.keyboard.press("j")
    assert page.locator(".focus-clavier").count() == 1
    page.locator(".menu-actu > summary").focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert page.url.endswith("/actualites") and page.evaluate("document.querySelector('.menu-actu').open")
    page.keyboard.press("Escape")
    page.evaluate("document.activeElement.blur()")
    with page.expect_navigation():
        page.keyboard.press("Enter")   # sans rien d'autre sous le clavier : l'article choisi
    assert "/lire" in page.url
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_boutons_d_un_article_assez_grands_au_doigt(site, navigateur, fil):  # noqa: F811
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    for bouton in ("#a1 .favori", "#a1 .marquer-lu"):
        b = page.locator(bouton).bounding_box()
        assert b["width"] >= 44 and b["height"] >= 44 and b["x"] + b["width"] <= 390, (bouton, b)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_tout_est_lu_seulement_s_il_ne_reste_rien(site, navigateur, fil, monkeypatch):  # noqa: F811
    """Les 30 premiers sont lus, la page suivante non : « Tout est lu » mentait."""
    from claunote import db
    fil.update(range(1, 9))
    vrais = db.articles
    monkeypatch.setattr(db, "articles", lambda *a, **k: (vrais()[0], 45))
    monkeypatch.setattr(db, "nb_actualites_nouvelles", lambda: 12)
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, _ = _connecter(contexte, site)
    page.goto(site + "/actualites")
    assert page.locator(".ligne-jour h2").inner_text() == "Tout est lu sur cette page"
    monkeypatch.setattr(db, "nb_actualites_nouvelles", lambda: 0)
    page.reload()
    assert page.locator(".ligne-jour h2").inner_text() == "Tout est lu"
    contexte.close()
