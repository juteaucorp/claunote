"""Réviser dans un vrai Chromium, sur la base de démonstration : ce que les tests HTTP ne voient pas.

Sauté sans Chromium ou sans CLAUNOTE_TEST_DB (voir test_navigateur.py et test_base_comptes.py).
"""
import json
import socket
import threading
import time

import pytest

pytest.importorskip("playwright.sync_api")
from claunote import db, question, schemas  # noqa: E402
from tests.demo import graine, parcours  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur import _chromium  # noqa: E402

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}


@pytest.fixture
def page(demo):  # noqa: F811
    import uvicorn

    from claunote import main
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serveur = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    fil = threading.Thread(target=serveur.run, daemon=True)
    fil.start()
    while not serveur.started:
        time.sleep(0.05)
    p, chromium = _chromium()
    page = chromium.new_context(service_workers="block", base_url=f"http://127.0.0.1:{port}").new_page()
    page.erreurs = []
    page.on("console", lambda m: m.type == "error" and "Failed to load resource" not in m.text and page.erreurs.append(m.text))
    page.on("pageerror", lambda e: page.erreurs.append(str(e)))
    page.goto("/connexion")
    page.fill("input[name=utilisateur]", "admin")
    page.fill("input[name=mot_de_passe]", graine.MOT_DE_PASSE)
    with page.expect_navigation():
        page.press("input[name=mot_de_passe]", "Enter")
    # Fondu d'arrivée fini : un test qui passe aussitôt en taille de téléphone le couperait (« Transition was aborted »)
    page.evaluate("""async () => { await new Promise((f) => requestAnimationFrame(() => requestAnimationFrame(f)));
                                   if (document.activeViewTransition) await document.activeViewTransition.finished; }""")
    yield page
    chromium.close()
    p.stop()
    serveur.should_exit = True
    fil.join(8)


def _cours():
    with db.connect() as c:
        i = c.execute("SELECT id FROM documents WHERE compte_id = 1 ORDER BY id LIMIT 1").fetchone()["id"]
        c.execute("UPDATE documents SET statut = 'classe', niveau = 'BTS2', matiere = 'Réseaux', public = false "
                  "WHERE id = %s", (i,))
    return i


@pytest.mark.parametrize("sans_nettoyage", [False, True])
def test_schema_piege_n_agit_pas(page, monkeypatch, sans_nettoyage):
    """Un invité publie un schéma avec des attributs HTMX : l'ouvrir n'envoie rien au nom de l'admin. Chaque barrière
    suffit : la liste blanche, puis hx-disable si un attribut passait un jour le nettoyage."""
    if sans_nettoyage:
        monkeypatch.setattr(schemas, "_attribut_sur", lambda nom, valeur: True)
    cours = _cours()
    piege = (f'```svg\n<svg viewBox="0 0 10 10"><rect width="9" height="9" hx-post="/doc/{cours}/visibilite" '
             'hx-trigger="load" hx-swap="none" hx-vals=\'{"valeur":"public"}\'/></svg>\n```')
    with parcours.client("camille") as c:
        r = c.post("/notes", data={"titre": "Schéma", "contenu": piege}, headers=H)
        note = int(r.headers["location"].split("?")[0].split("#")[0].rsplit("/", 1)[1])
        assert c.post(f"/notes/{note}/visibilite", data={"valeur": "public"}, headers=H).status_code == 303
    envois = []
    page.on("request", lambda q: "/visibilite" in q.url and envois.append(q.url))
    page.goto(f"/partages/note/{note}")
    page.wait_for_selector(".rendu-note svg rect", state="attached")
    page.wait_for_timeout(700)
    assert ('hx-post="/doc/' in page.content()) == sans_nettoyage
    assert envois == [] and not db.document(cours)["public"]


def test_double_toucher_sur_une_carte(page):
    r = db.creer_revision("cartes", "S", [_cours()])
    db.maj_revision(r, "pret", contenu="[]")
    db.creer_cartes(r, [{"recto": "a", "verso": "b"}])
    envois = []
    page.on("request", lambda q: q.url.endswith("/noter") and envois.append(q.url))
    page.goto(f"/cartes/session?paquet={r}")
    page.click(".flashcard")
    page.dblclick('.notes-carte form:has(input[name=note][value="4"]) button')
    page.wait_for_timeout(800)
    assert len(envois) == 1 and not page.erreurs


def test_chat_vide_le_champ_apres_l_envoi(page, monkeypatch):
    monkeypatch.setattr(question, "repondre_ia", lambda *a, **k: ("ok", {}, [], "x", None))
    with db.pour_compte(1):
        conv = db.creer_conversation("q", None, None)
    page.goto(f"/demander/{conv}")
    assert page.locator("#bouton-formule").count() == 0      # sans le service de formules
    page.check("input[name=mode][value=local]", force=True)
    page.fill("textarea[name=question]", "switch")
    page.click("#saisie-question button.principal")
    page.wait_for_selector("#fil .msg.eleve")
    page.wait_for_function("() => document.querySelector('textarea[name=question]').value === ''", timeout=3000)
    assert not page.erreurs


def test_demande_en_une_phrase_defile_vers_la_reponse(page):
    _cours()
    page.goto("/reviser")
    page.evaluate("window.vus = []; Element.prototype.scrollIntoView = function () { vus.push(this.id); }")
    page.fill("#texte-demande", "une fiche de réseaux")
    page.press("#texte-demande", "Enter")
    page.wait_for_selector("#compris .phrase")
    page.wait_for_function("() => vus.includes('compris')", timeout=3000)
    assert not page.erreurs


def test_oral_le_temps_repart_apres_continuer(page):
    r = db.creer_revision("oral", "S", [_cours()])
    db.maj_revision(r, "pret", contenu=json.dumps({"accueil": "a", "questions": [{"question": "q1"}, {"question": "q2"}]}))
    page.goto(f"/revision/{r}")
    page.click("#commencer-oral")
    page.fill("[name=texte_0]", "bla")
    page.locator(".suivante:visible").click()
    page.locator(".rendre:visible").click()
    page.get_by_text("Continuer l'oral").click()
    avant = page.locator(".chrono:visible").inner_text()
    page.wait_for_function("t => [...document.querySelectorAll('.chrono')].some(c => c.offsetParent && c.textContent !== t "
                           "&& c.textContent !== '0:00' && c.textContent !== '0:01')", arg=avant, timeout=6000)


def test_cocher_une_tache_envoie_l_etat_voulu(page):
    import datetime as dt
    jour = dt.date.today()
    k = db.creer_campagne("BTS", "", jour, jour)
    db.maj_campagne(k, "pret", {"jours": [{"date": str(jour), "titre": "", "taches": [
        {"matiere": "M", "quoi": "Relire", "duree": 30, "support": ""}]}]})
    page.goto(f"/campagne/{k}")
    db.basculer_tache(k, f"{jour}:0")                  # cochée entre-temps sur un autre appareil
    for coche in (True, False):
        with page.expect_response(lambda r: r.url.endswith("/tache")):
            page.locator(".taches input[type=checkbox]").set_checked(coche)
        assert bool(db.campagne(k)["faits"]) == coche
