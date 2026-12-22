"""Menus de Cours, d'un cours et d'Ajouter dans un vrai Chromium, au format iPhone (registre des menus, n° 1, 2 et 5)."""
import pytest

pytest.importorskip("playwright.sync_api")
from claunote import db  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
DEBORDE = "document.documentElement.scrollWidth - innerWidth"


def _un(sql):
    with db.connect() as c:
        return c.execute(sql).fetchone()


def test_des_cours_au_texte_et_a_l_original(page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/bibliotheque")
    assert page.evaluate(DEBORDE) <= 0 and page.locator(".lignes-matieres > a").count() > 1
    page.locator(".lignes-matieres > a").first.click()
    page.wait_for_url("**/liste?**")
    # Rendre publique : demande d'abord ; annuler ne change rien
    page.locator('form[action="/bibliotheque/visibilite"] button').first.click()
    page.get_by_role("button", name="Annuler").first.click()
    with db.pour_compte(1):
        doc = _un("SELECT id FROM documents WHERE compte_id = 1 AND statut = 'classe' AND transcription > '' ORDER BY id LIMIT 1")["id"]
    page.goto(f"/doc/{doc}")
    assert page.is_visible("#vue-texte") and not page.is_visible("#vue-original") and page.evaluate(DEBORDE) <= 0
    page.locator("#choix-vue a", has_text="Original").click()
    page.wait_for_selector("#vue-original", state="visible")
    assert not page.is_visible("#vue-texte")
    page.locator("#reglages-doc > summary").click()
    assert page.is_visible("h2#classement") and page.evaluate(DEBORDE) <= 0
    page.goto(f"/doc/{doc}?reglages=1#classement")   # « Corriger », depuis Mes derniers dépôts
    assert page.is_visible("h2#classement")
    assert not page.erreurs


def test_deposer_et_suivre(page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/deposer")
    assert not page.is_visible("#envoyer") and not page.is_visible("#zone") and page.is_visible(".photo")
    assert page.evaluate(DEBORDE) <= 0
    pdf = {"mimeType": "application/pdf", "buffer": b"%PDF-1.4\n%%EOF"}
    page.set_input_files("#fichiers", [{"name": "tp-vlan.pdf", **pdf}, {"name": "secret.key", **pdf}])
    assert page.is_visible("#envoyer") and "1 fichier à envoyer" in page.inner_text("#selection")
    # Réseau coupé : rien n'est annoncé envoyé, la sélection reste et repart en un geste
    page.evaluate("() => { const vrai = window.setTimeout; window.setTimeout = (f, ms) => vrai(f, Math.min(ms || 0, 20)); }")
    page.route("**/deposer?paquet=1", lambda r: r.abort())
    page.click("#envoyer")
    page.wait_for_function("() => document.querySelector('#envoyer').textContent.includes('Reprendre')")
    page.unroute("**/deposer?paquet=1")
    page.dblclick("#envoyer")
    page.wait_for_selector("#maj-depots >> text=tp-vlan.pdf")
    assert "en attente d'analyse" in page.inner_text("#maj-depots") and not page.is_visible("#envoyer")
    with db.sans_compte():
        lignes = _un("SELECT count(*) AS n, min(kdrive_id) AS k FROM depots WHERE nom = 'tp-vlan.pdf'")
    assert lignes["n"] == 1   # le double appui n'envoie qu'une fois
    # Le worker range le document : la ligne change toute seule, et mène au classement
    with db.pour_compte(1):
        i = db.creer(lignes["k"], "tp-vlan.pdf")
        db.maj(i, statut="classe", niveau="BTS2", matiere="Réseaux", type="TP", titre="TP VLAN")
    page.wait_for_selector("#maj-depots >> text=rangé dans Réseaux · TP", timeout=30000)
    page.locator(".depot-range .fin a").first.click()
    page.wait_for_url(f"**/doc/{i}?reglages=1**")
    assert page.is_visible("h2#classement") and not page.erreurs
