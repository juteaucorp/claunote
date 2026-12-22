"""Schéma à trous dans un vrai Chromium : légendes trouvées, cachées, révélées, comptées ; droits de l'enregistrement."""
import pytest

pytest.importorskip("playwright.sync_api")
from claunote import db, points_faibles, schemas  # noqa: E402
from tests.demo import parcours  # noqa: E402
from tests.test_base_comptes import URL, base  # noqa: E402,F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: E402,F401  (fixture)
from tests.test_navigateur_reviser import page  # noqa: E402,F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
H = {"origin": "http://localhost"}
SVG = """```svg Le modèle
<svg viewBox="0 0 400 200" width="400" height="200"><text x="200" y="20" font-size="18" text-anchor="middle">Titre du schéma</text>
<text x="60" y="80" font-size="14" text-anchor="middle">Couche</text><text x="60" y="97" font-size="14" text-anchor="middle">réseau</text>
<text x="200" y="80" font-size="14">Transport</text><text x="300" y="150" font-size="14" transform="rotate(-20 300 150)">Liaison</text>
<text x="10" y="180" font-size="14">42</text><text x="380" y="180" font-size="14">x</text></svg>
```"""
DOT = '```dot Réseau\ndigraph { label="Mon réseau"; a [label="Pare-feu"]; b [label="Cœur\\n(niveau 3)"]; a -> b [label="trunk"] }\n```'
CACHES = "[...document.querySelectorAll('.cache-trou')].length"
CACHES_TEXTES = "[...document.querySelectorAll('figure.schema svg text')].filter((t) => t.style.visibility === 'hidden').map((t) => t.textContent)"


def _fiche(contenu, compte=1):
    with db.pour_compte(compte):
        r = db.creer_revision("fiche", "Modèle réseau", [], matiere="Réseaux")
        db.maj_revision(r, "pret", contenu=contenu)
    return r


def _tour(page, savoir):  # noqa: F811
    """Un tour : répond à chaque légende selon savoir(rang) ; renvoie les légendes révélées."""
    vues = []
    while page.locator(".panneau-trous button", has_text="Révéler").count():
        page.click(".panneau-trous button:has-text('Révéler')")
        vues.append(page.inner_text(".panneau-trous strong"))
        page.wait_for_timeout(380)
        page.click(f".panneau-trous button:has-text('{'Je savais' if savoir(len(vues) - 1) else 'Je ne savais pas'}')")
    return vues


def test_svg_libre_un_tour_puis_les_ratees(page):  # noqa: F811
    r = _fiche(SVG)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"/revision/{r}")
    avant = page.evaluate("document.querySelector('figure.schema svg').innerHTML.length")
    page.click(".trous-depart")
    # Titre, « 42 » et « x » restent ; les deux lignes « Couche / réseau » sont une seule légende
    assert page.evaluate(CACHES) == 3 and page.evaluate(CACHES_TEXTES) == ["Couche", "réseau", "Transport", "Liaison"]
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    # Chaque cache couvre bien son texte, même tourné
    assert page.evaluate("""() => { const c = [...document.querySelectorAll('.cache-trou')].map((e) => e.getBoundingClientRect());
      return [...document.querySelectorAll('figure.schema svg text')].filter((t) => t.style.visibility === 'hidden').every((t) => {
        const b = t.getBoundingClientRect(), x = b.x + b.width / 2, y = b.y + b.height / 2;
        return c.some((r) => r.left <= b.left + 1 && r.right >= b.right - 1 && y > r.top && y < r.bottom && x > r.left); }); }""")
    # Double appui sur « Révéler » : la réponse n'est pas donnée à sa place
    page.dblclick(".panneau-trous button:has-text('Révéler')")
    assert "C'était : Couche réseau" in page.inner_text(".panneau-trous")
    page.wait_for_timeout(380)
    page.keyboard.press("Enter")   # au clavier : le premier bouton, « Je ne savais pas »
    assert _tour(page, lambda i: i == 0) == ["Transport", "Liaison"]
    page.wait_for_selector(".panneau-trous :text('noté dans tes points faibles')")
    assert "1 sur 3" in page.inner_text(".panneau-trous") and page.locator(".cache-trou.rate").count() == 2
    with db.pour_compte(1):
        assert [(p["notion"], p["ratees"], p["reponses"]) for p in points_faibles.liste(1) if p["matiere"] == "Réseaux"
                and p["notion"] == "Modèle réseau"] == [("Modèle réseau", 2, 3)]
    # Revoir les ratées : seulement elles, et rien n'est compté deux fois
    page.click("text=Revoir les 2 ratées")
    assert page.evaluate(CACHES_TEXTES) == ["Couche", "réseau", "Liaison"]
    assert _tour(page, lambda i: True) == ["Couche réseau", "Liaison"]
    page.click(".panneau-trous button:has-text('Fermer')")
    assert page.evaluate(CACHES) == 0 and page.evaluate(CACHES_TEXTES) == []
    assert page.evaluate("document.querySelector('figure.schema svg').innerHTML.replace(/ style=\"\"/g, '').length") <= avant
    with db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM reponses_quiz WHERE revision_id = %s", (r,)).fetchone()["n"] == 3
    assert not page.erreurs


@pytest.mark.skipif(not schemas.graphviz_present(), reason="Graphviz absent")
def test_graphviz_et_sans_reseau(page):  # noqa: F811
    r = _fiche(DOT)
    page.goto(f"/revision/{r}")
    page.click(".trous-depart")
    assert sorted(page.evaluate(CACHES_TEXTES)) == ["(niveau 3)", "Cœur", "Pare-feu", "trunk"] and page.evaluate(CACHES) == 3
    assert page.locator("figure.schema svg title").count() == 0      # « a », « b » : la réponse au survol
    # Toucher un cache y va, le toucher encore le révèle
    page.locator(".cache-trou").last.click()
    page.locator(".cache-trou.courant").click()
    assert "C'était" in page.inner_text(".panneau-trous")
    page.wait_for_timeout(380)
    page.route("**/schema", lambda x: x.abort())
    page.click(".panneau-trous button:has-text('Je savais')")
    _tour(page, lambda i: False)
    page.wait_for_selector(".panneau-trous :text('pas encore enregistré')")
    page.unroute("**/schema")
    page.click(".panneau-trous button:has-text('Réessayer')")
    page.wait_for_selector(".panneau-trous :text('noté dans tes points faibles')")
    page.click(".panneau-trous button:has-text('Recommencer')")
    page.click(".panneau-trous button:has-text('Arrêter')")
    assert page.locator("figure.schema svg title").count() > 1 and page.evaluate(CACHES) == 0


@pytest.mark.skipif(not schemas.graphviz_present(), reason="Graphviz absent")
def test_reseau_en_largeur_de_gauche_a_droite(page):  # noqa: F811
    r = _fiche('```dot\ndigraph { rankdir=LR; a [label="Internet"]; b [label="Pare-feu"]; c [label="Commutateur"]; '
               'd [label="Bureaux"]; e [label="Serveurs"]; a -> b -> c; c -> d; c -> e }\n```')
    page.goto(f"/revision/{r}")
    page.click(".trous-depart")
    vues = _tour(page, lambda i: False)
    assert vues[:3] == ["Internet", "Pare-feu", "Commutateur"] and sorted(vues[3:]) == ["Bureaux", "Serveurs"]
    page.wait_for_selector(".panneau-trous :text('noté dans tes points faibles')")
    # Des légendes ratées ne sont pas des questions de quiz : la session de 10 minutes ne les propose pas
    with db.pour_compte(1):
        assert not [q for q in points_faibles.questions_a_refaire(1) if q["revision_id"] == r]


def test_dans_une_note_sans_enregistrement_et_pas_dans_un_quiz(page):  # noqa: F811
    with parcours.client("admin") as c:
        note = c.post("/notes", data={"titre": "S", "contenu": SVG}, headers=H).headers["location"].split("?")[0].split("#")[0]
    envois = []
    page.on("request", lambda q: q.method == "POST" and envois.append(q.url))
    page.goto(note)
    page.click("#bascule-apercu")   # sa note s'ouvre dans l'éditeur : le schéma se voit dans l'aperçu
    page.click(".trous-depart")
    _tour(page, lambda i: False)
    assert "0 sur 3" in page.inner_text(".panneau-trous") and not [u for u in envois if u.endswith("/schema")]
    import json
    with db.pour_compte(1):
        q = db.creer_revision("quiz", "Q", [])
        db.maj_revision(q, "pret", contenu=json.dumps([{"question": "?", "choix": ["a", "b"], "reponse": 0, "schema": SVG, "explication": ""}]))
    page.goto(f"/revision/{q}")
    page.wait_for_selector("figure.schema svg")
    assert page.locator(".panneau-trous").count() == 0
    vide = _fiche('```svg\n<svg viewBox="0 0 10 10"><rect width="9" height="9"/><text x="1" y="5">Seul</text></svg>\n```')
    page.goto(f"/revision/{vide}")
    page.wait_for_selector("figure.schema svg")
    assert page.locator(".panneau-trous").count() == 0 and not page.erreurs


def test_droits_de_l_enregistrement(demo):  # noqa: F811
    a_l_admin = _fiche(SVG)
    a_camille = _fiche(SVG, demo["camille"])
    with parcours.client("camille") as c:
        envoi = lambda r, **d: c.post(f"/revision/{r}/schema", data={"ratees": 1, "total": 3, **d}, headers=H).status_code  # noqa: E731
        assert envoi(a_camille) == 204 and envoi(a_l_admin) == 404
        assert envoi(a_camille, ratees=4) == 400 and envoi(a_camille, total=0, ratees=0) == 400 and envoi(a_camille, total=9999) == 400
    db.maj_compte(demo["admin"], tout_voir=True)
    with parcours.client("admin") as c:   # « Tout voir » : la fiche d'un autre s'ouvre, mais ne change pas ses points faibles
        assert c.post(f"/revision/{a_camille}/schema", data={"ratees": 1, "total": 3}, headers=H).status_code == 403
        assert "data-schema-trous" not in c.get(f"/revision/{a_camille}").text
    db.maj_compte(demo["dominique"], droits=["bibliotheque"])
    with parcours.client("dominique") as c:
        assert c.post(f"/revision/{a_camille}/schema", data={"ratees": 1, "total": 3}, headers=H).status_code == 403
    with db.connect() as c:
        assert [r["compte_id"] for r in c.execute("SELECT DISTINCT compte_id FROM reponses_quiz WHERE revision_id = ANY(%s)", ([a_l_admin, a_camille],))] == [demo["camille"]]
