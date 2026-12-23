"""Contre-contrôle des menus dans un vrai Chromium : ancres sous l'en-tête, clavier, cibles de 44 px, contraste, noms."""
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from claunote import db  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_menus_contre import poser_edt  # noqa: E402
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
MESURES = Path(__file__).with_name("mesures.js").read_text(encoding="utf-8").split("\n", 1)[1]
# Barre d'outils des notes : 9 boutons de front à 390 px, 38 px de large (44 de haut) ; et ce qui est au fil du texte
TOLERE = ("/notes/",)


def _cours():
    with db.pour_compte(1), db.connect() as c:
        return c.execute("SELECT id FROM documents WHERE compte_id = 1 AND statut = 'classe' AND transcription > '' "
                         "ORDER BY id LIMIT 1").fetchone()["id"]


def test_une_ancre_arrive_sous_l_en_tete(page):  # noqa: F811
    page.emulate_media(reduced_motion="reduce")   # sans la petite glissade d'arrivée
    poser_edt(("RESEAUX", 1440, 1500, {}))
    for taille in ({"width": 390, "height": 700}, {"width": 1280, "height": 700}):
        page.set_viewport_size(taille)
        for adresse in ("/agenda#emploi-du-temps", "/agenda#ical", f"/doc/{_cours()}?reglages=1#classement", "/reviser#deja"):
            page.goto("about:blank")
            page.goto(adresse)
            page.wait_for_timeout(300)
            bas, haut = page.evaluate("() => [document.querySelector('header').getBoundingClientRect().bottom, "
                                      "document.getElementById(location.hash.slice(1)).getBoundingClientRect().top]")
            assert haut >= bas - 1, (adresse, taille)


def test_jours_au_clavier_et_focus_rendu_au_menu(page):  # noqa: F811
    poser_edt(("RESEAUX", 1440, 1500, {}), ("ANGLAIS", 2880, 2940, {}))
    page.goto("/agenda?vue=emploi-du-temps")
    page.focus(".edt-onglet[aria-selected=true]")
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.getAttribute('aria-selected')") == "true"
    assert "Anglais" in page.inner_text("[role=tabpanel]:not([hidden])")
    page.keyboard.press("ArrowRight")   # dernier jour : rien ne bouge
    assert "Anglais" in page.inner_text("[role=tabpanel]:not([hidden])")
    with db.pour_compte(1), db.connect() as c:
        n = c.execute("SELECT id FROM notes WHERE compte_id = 1 AND archive_le IS NULL ORDER BY id LIMIT 1").fetchone()["id"]
    page.goto(f"/notes/{n}")
    page.focus(".menu-note > summary")
    page.keyboard.press("Enter")
    page.focus(".menu-note button.danger")
    page.keyboard.press("Enter")
    page.wait_for_selector("dialog.confirmation")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.activeElement.matches('.menu-note > summary')")
    assert not page.erreurs


@pytest.mark.parametrize("sombre", [False, True])
def test_cibles_contraste_et_noms(page, sombre):  # noqa: F811
    """À 390 px : 44 px à toucher (la zone peut déborder du dessin), 4,5 de contraste, un nom à chaque champ."""
    poser_edt(("RESEAUX", -1, 1, {}), ("ANGLAIS", 1440, 1500, {}))
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme="dark" if sombre else "light", reduced_motion="reduce")
    doc, defauts = _cours(), []
    with db.pour_compte(1), db.connect() as c:
        c.execute("UPDATE documents SET statut = 'a_verifier' WHERE id = (SELECT max(id) FROM documents WHERE compte_id = 1 AND statut = 'classe')")
    for u in ("/bibliotheque", f"/doc/{doc}?reglages=1", "/deposer", "/agenda?vue=emploi-du-temps", "/notes", "/notes/nouvelle?vide=1",
              "/organiser", "/a-verifier", "/hors-cours", "/reglages", "/notifications", "/cursus", "/reglages/memoire", "/raccourci"):
        page.goto(u)
        m = page.evaluate(MESURES)
        petites = [p for p in m["petites"] if not (u.startswith(TOLERE) and p[0].endswith("x44"))]
        defauts += [(u, k, v) for k, v in (("petites", petites), ("contraste", [c for c in m["contraste"] if "overtype" not in c[2]]),
                                           ("sans nom", m["sansnom"]), ("déborde", max(0, m["deborde"]))) if v]
    assert not defauts, "\n".join(map(str, defauts))
