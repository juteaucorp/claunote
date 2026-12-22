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
from tests.conftest import patcher_site

PAGES = ["/bibliotheque", "/reviser", "/actualites", "/notes", "/agenda", "/agenda/resultats", "/reglages", "/deposer", "/progression", "/cartes", "/etat", "/organiser", "/archives", "/comptes", "/comptes/inviter", "/comptes/1", "/etat/ressources", "/etat/sauvegardes", "/cursus"]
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


def test_essentiel_s_ouvre_apres_la_mise_a_jour_automatique(site, navigateur, monkeypatch):
    """Téléphone : un point de « L'essentiel » s'ouvre au toucher, même recréé par la mise à jour automatique ; le bloc
    « Pas encore lus » est replié, s'ouvre au clavier et fait 44 px de haut."""
    import datetime as dt

    from claunote import actualites, db
    maintenant = time.time()
    monkeypatch.setattr(actualites, "point", lambda: {"le": maintenant, "ids": [1, 2], "en_bref": "Bref.", "points": [
        {"titre": "Du jour", "texte": "Texte du jour", "ids": [1]},
        {"titre": "Ancien", "texte": "Texte ancien", "ids": [2], "garde": True, "ajoute_le": maintenant - 3600}]})
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [
        {"id": i, "titre": "F", "lien": f"https://ex.fr/{i}", "lu": False, "alerte": False, "source": "Ex",
         "cree_le": dt.datetime.now(dt.timezone.utc)} for i in ids])
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    page.wait_for_load_state("networkidle")
    for _ in range(2):   # au chargement, puis après un remplacement complet du contenu
        assert not page.get_by_text("Texte du jour").is_visible() and not page.get_by_text("Texte ancien").is_visible()
        page.locator(".titre-point", has_text="Du jour").click()
        assert page.get_by_text("Texte du jour").is_visible()
        resume = page.locator("details.anciens > summary")
        assert resume.bounding_box()["height"] >= 44
        resume.focus()
        page.keyboard.press("Enter")
        page.locator(".titre-point", has_text="Ancien").click()
        assert page.get_by_text("Texte ancien").is_visible()
        page.evaluate("""() => { const z = document.getElementById("contenu"), s = z.querySelector("details.anciens");
          s.open = false; z.querySelectorAll(".ouvert").forEach((l) => l.classList.remove("ouvert")); z.innerHTML = z.innerHTML; }""")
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


NOTE_LONGUE = ("# Titre\n8. Le processus décisionnel est impacté, l'augmentation du nombre d'informations disponibles "
               "améliore la phase d'intelligence en la rendant plus rapide et plus précise. La phase de choix évolue "
               "aussi avec la possibilité d’ajouter une maintenance prédictive. De  manière générale, le processus "
               "décisionnel devient collectif.\n- puce **gras** *ital* `code` [lien](http://a.b)\n> citation\nTexte")
METRIQUES = ["font-family", "font-size", "letter-spacing", "word-spacing", "text-wrap-style", "white-space-collapse",
             "text-wrap-mode", "word-break", "overflow-wrap", "hyphens", "tab-size", "text-indent", "text-transform"]


@pytest.mark.parametrize("ecran", ["pc", "iphone"])
def test_note_curseur_aligne(site, navigateur, ecran):
    """Le curseur tombe là où on écrit (#198) : le texte mis en forme d'OverType passe à la ligne exactement comme
    le champ invisible posé dessus. text-wrap: pretty sur les li (finitions) décalait les retours à la ligne."""
    contexte = navigateur.new_context(**(IPHONE if ecran == "iphone" else {"viewport": {"width": 1100, "height": 800}}))
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/notes/nouvelle")
    page.wait_for_load_state("networkidle")
    page.locator("#texte-note").fill(NOTE_LONGUE)
    page.wait_for_timeout(200)
    ecarts = page.evaluate("""(props) => {
      const champ = document.getElementById('texte-note'), apercu = document.querySelector('.overtype-preview');
      const t = getComputedStyle(champ), o = [];
      if (champ.clientWidth !== apercu.clientWidth) o.push(`largeur ${champ.clientWidth} ≠ ${apercu.clientWidth}`);
      for (const e of [apercu, ...apercu.querySelectorAll('*')]) {
        const c = getComputedStyle(e);
        for (const k of props) if (c.getPropertyValue(k) !== t.getPropertyValue(k))
          o.push(`${e.tagName}.${e.className} ${k}: ${c.getPropertyValue(k)} ≠ ${t.getPropertyValue(k)}`);
      }
      return o; }""", METRIQUES)
    assert not ecarts, "\n".join(ecarts)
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
    lignes = page.locator("#ordre-rubriques li[data-cle]")
    if lignes.count() >= 2:
        premiere = lignes.nth(0).get_attribute("data-cle")
        # La liste dans l'écran (la page est plus longue depuis les saisons et icônes) : la souris glisse sur du visible
        page.evaluate("window.scrollBy(0, document.getElementById('ordre-rubriques').getBoundingClientRect().top - 150)")
        page.wait_for_timeout(200)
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


def test_lecture_article_progression_et_extrait(site, navigateur, monkeypatch):
    """Mode lecture : temps de lecture, barre qui avance au défilement, passage surligné → « Ajouter à mes notes »."""
    from claunote import article_complet, db
    a = {"id": 7, "lien": "https://exemple.fr/fuite", "titre": "Fuite", "titre_ia": None, "flux_id": 1}
    monkeypatch.setattr(db, "article", lambda i: a if i == 7 else None)
    texte = "\n\n".join(f"Paragraphe {i} : une longue phrase sur la fuite de données et le mot de passe à changer vite."
                        for i in range(80))
    monkeypatch.setattr(article_complet, "lire", lambda url, client=None: {"texte": texte, "titre": "Fuite", "site": "exemple.fr"})
    ajouts = []
    monkeypatch.setattr(db, "ajouter_a_note_titree", lambda titre, m: ajouts.append(m) or 5)
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites/7/lire")
    page.wait_for_load_state("networkidle")
    assert "min de lecture" in page.inner_text(".meta")
    barre = page.locator(".progression-lecture span")
    page.mouse.wheel(0, 3000)
    page.wait_for_timeout(300)
    assert "scaleX(0)" not in (barre.get_attribute("style") or "scaleX(0)")
    assert page.locator("#extrait-note").is_hidden()
    page.evaluate("""() => { const p = document.querySelector('.texte-lecture p'); const r = document.createRange();
                     r.selectNodeContents(p); getSelection().removeAllRanges(); getSelection().addRange(r); }""")
    page.wait_for_selector("#extrait-note:not([hidden])")
    page.click("#extrait-note")
    page.wait_for_selector("#extrait-toast.visible a[href='/notes/5']")
    assert ajouts and ajouts[0].startswith("> Paragraphe 0")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_scan_zoom_et_pdf_dans_l_appli(site, navigateur, monkeypatch, tmp_path):
    """PhotoSwipe s'ouvre sur le scan ; PDF.js dessine les pages du PDF et y cherche un mot."""
    from fastapi.responses import FileResponse
    from weasyprint import HTML

    from claunote import db, main
    pdf = tmp_path / "cours.pdf"
    HTML(string="<h1>VLAN</h1><p>Le trunk 802.1Q.</p><p style='page-break-before: always'>Routage OSPF</p>").write_pdf(pdf)
    png = tmp_path / "scan.png"
    png.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                  "1f15c4890000000d49444154789c6360f8cf000002010100a5f6450d0000000049454e44ae426082"))
    original = db.document
    nom = {"v": "cours.pdf"}
    monkeypatch.setattr(db, "document", lambda i: {**original(i), "nom": nom["v"]} if original(i) else None)
    patcher_site(monkeypatch, "_servir", lambda kd, n: FileResponse(pdf if n.endswith(".pdf") else png))
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/doc/1")
    page.wait_for_load_state("networkidle")
    page.click(".lecteur-pdf-ouvrir")
    page.wait_for_selector(".lecteur-pdf-page canvas", timeout=20000)
    assert page.locator(".lecteur-pdf-page").count() == 2
    page.fill(".lecteur-pdf-outils input", "ospf")
    page.wait_for_selector(".lecteur-pdf-trouvees button", timeout=10000)
    assert page.locator(".lecteur-pdf-trouvees button").all_inner_texts() == ["2"]
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    nom["v"] = "scan.png"
    page.goto(site + "/doc/1")
    page.wait_for_load_state("networkidle")
    page.click("img.scan-image")
    page.wait_for_selector(".pswp--open", timeout=10000)
    assert len(contexte.pages) == 1   # plus d'onglet ouvert : le zoom reste dans l'appli
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_visite_guidee(site, navigateur):
    """Driver.js : la visite montre les rubriques (l'admin ne l'a pas d'office, Réglages la relance)."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1100)
    assert page.locator(".driver-popover").count() == 0   # admin : pas de visite automatique
    page.click("[data-visite]")
    page.wait_for_selector(".driver-popover.visite-claunote", timeout=10000)
    assert "Bienvenue" in page.inner_text(".driver-popover-title")
    page.click(".driver-popover-next-btn")
    page.wait_for_timeout(400)
    assert page.inner_text(".driver-popover-title") != "Bienvenue sur Claunote 👋"
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert page.evaluate("localStorage.getItem('claunote-visite-' + document.querySelector('script[data-visite], script[src*=visite]').dataset.compte)") == "1"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_carte_des_notions(site, navigateur, monkeypatch):
    """d3 dessine un point par cours et les ponts entre années ; la recherche efface le reste."""
    from claunote import notions
    noeuds = [{"id": i, "niveau": n, "matiere": m, "titre": t, "mots_cles": []} for i, (n, m, t) in enumerate([
        ("Seconde", "Maths", "Base 2"), ("BTS1", "Réseaux", "Adressage IP"), ("BTS2", "Réseaux", "Sous-réseaux"),
        ("BTS2", "Réseaux", "VLSM"), ("Terminale", "NSI", "Binaire"), ("3e", "Techno", "Réseau domestique")], 1)]
    liens = [{"de": 1, "vers": 3, "sim": 0.8}, {"de": 2, "vers": 3, "sim": 0.9}, {"de": 3, "vers": 4, "sim": 0.92},
             {"de": 5, "vers": 1, "sim": 0.85}, {"de": 6, "vers": 2, "sim": 0.7}]
    monkeypatch.setattr(notions, "carte", lambda: notions.construire(noeuds, liens))
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/bibliotheque/carte")
    page.wait_for_load_state("networkidle")
    assert page.locator("#graphe circle").count() == 6 and page.locator("#graphe line.pont").count() == 4
    page.fill("#chercher-notion", "reseau")
    page.wait_for_timeout(100)
    assert page.locator("#graphe circle.efface").count() == 2   # Maths et NSI : ni « réseau » dans le titre ni dans la matière
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


@pytest.mark.parametrize("largeur", [390, 320])
def test_apparence_iphone_au_doigt(site, navigateur, largeur):
    """Réglages → Apparence sur iPhone : rien ne déborde, cases et ronds de 44 px au doigt, et une rubrique glissée
    au doigt par sa poignée change de place (la ligne glissée garde sa forme : liste, plus un tableau)."""
    contexte = navigateur.new_context(**{**IPHONE, "viewport": {"width": largeur, "height": 844}})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.scrollWidth") <= largeur
    petites = page.evaluate("""() => [...document.querySelectorAll('.navigation .case-cible, .navigation .glisser-rubrique')]
      .map(e => e.getBoundingClientRect()).filter(r => r.height < 43.5).length""")
    assert petites == 0, f"{petites} cibles de moins de 44 px"
    lignes = page.locator("#ordre-rubriques li[data-cle]")
    if lignes.count() >= 3:
        premiere = lignes.nth(0).get_attribute("data-cle")
        # La liste en haut de l'écran, loin de la barre d'onglets du bas (qui prendrait le doigt)
        page.evaluate("window.scrollBy(0, document.getElementById('ordre-rubriques').getBoundingClientRect().top - 150)")
        page.wait_for_timeout(200)
        h = lignes.nth(0).locator(".glisser-rubrique").bounding_box()
        cible = lignes.nth(2).bounding_box()
        cdp = contexte.new_cdp_session(page)
        x, y = h["x"] + h["width"] / 2, h["y"] + h["height"] / 2
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        etapes = 20
        for i in range(1, etapes + 1):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
                {"x": x, "y": y + (cible["y"] + cible["height"] - y) * i / etapes}]})
            page.wait_for_timeout(25)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_timeout(400)
        assert lignes.nth(0).get_attribute("data-cle") != premiere, "glisser au doigt sans effet"
        positions = [lignes.nth(i).locator("select").input_value() for i in range(lignes.count())]
        assert positions == [str(i + 1) for i in range(lignes.count())]
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


@pytest.mark.parametrize("largeur", [390, 320])
def test_saisons_et_icones_sur_iphone(site, navigateur, largeur):
    """Réglages → Apparence : les saisons et les icônes tiennent sur un iPhone, rien ne déborde ; la saison choisie
    change toute l'appli (bouton principal bleu en hiver)."""
    contexte = navigateur.new_context(**{**IPHONE, "viewport": {"width": largeur, "height": 844}})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    assert page.locator(".apparence:not(.navigation) button.principal").count() == 0   # plus de bouton : enregistré au choix
    with page.expect_navigation():
        page.check("input[name=habillage][value=hiver]")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.scrollWidth") <= largeur
    debordent = page.evaluate("""() => [...document.querySelectorAll('.choix.saisons .option, .choix.icones .option')]
      .filter(e => e.scrollWidth > e.clientWidth + 1).length""")
    assert debordent == 0
    assert page.evaluate("document.documentElement.dataset.saison") == "hiver"
    fond = page.evaluate("getComputedStyle(document.querySelector('button.principal')).backgroundColor")
    assert fond == "rgb(42, 108, 171)", fond
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_apparence_enregistree_des_le_choix(site, navigateur):
    """Réglages → Apparence : choisir « Sombre » enregistre tout de suite (sans bouton) et garde la position."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    page.wait_for_load_state("networkidle")
    with page.expect_navigation():
        page.check("input[name=mode][value=sombre]")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.dataset.theme") == "sombre"
    assert page.locator("input[name=mode][value=sombre]").is_checked()
    with page.expect_navigation():
        page.check("input[name=mode][value=auto]")
    page.wait_for_load_state("networkidle")
    assert page.locator("input[name=mode][value=auto]").is_checked()
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_pages_lentes_chemins_longs_sur_iphone(site, navigateur, monkeypatch):
    """Serveur → Ressources : de longs chemins dans « Pages les plus lentes » ne font plus déborder la page (capture d'Anto)."""
    from claunote import sante
    pages = [{"chemin": c, "n": n, "moyenne_ms": m, "max_ms": m * 2} for c, n, m in [
        ("/export/fichier/{kdrive_id}", 10, 1743), ("/reviser/revision/{rev_id}/pdf", 1, 865),
        ("/actualites/{article_id}/lire", 1, 280), ("/mise-a-jour/etat", 174, 336)]]
    monkeypatch.setattr(sante, "vue", lambda *a, **k: {
        "derniere": None, "coeurs": 4, "actualites": {"n": 0}, "seuil_actualites": 3000, "serie": [],
        "conteneurs": {"liste": [], "frais": True, "le": None}, "pages": pages})
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    for largeur in (390, 320):
        page.set_viewport_size({"width": largeur, "height": 844})
        page.goto(site + "/etat/ressources")
        page.wait_for_load_state("networkidle")
        assert page.get_by_text("/export/fichier/").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth") <= largeur
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


OBSERVER_TITRE = """
window.__decode = false;
new MutationObserver((ms) => { if (ms.some((m) => m.target.parentElement && m.target.parentElement.closest('#contenu h1')
  && m.target.data.includes('\\u258c'))) window.__decode = true; })
  .observe(document, { subtree: true, characterData: true });
"""


def test_vigie_titres_decodes_partout_et_sans_saison(site, navigateur):
    """Style Vigie : le titre de chaque page se « décode » (même rangé dans un en-tête, avec une icône, un lien ou un
    compteur) puis revient au vrai texte ; la page cachée ne prend pas le fond de la saison choisie."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    with page.expect_navigation():
        page.check("input[name=habillage][value=hiver]")
    page.goto(site + "/actualites/vigie")
    assert page.evaluate("document.documentElement.dataset.saison") is None
    assert page.evaluate("document.documentElement.dataset.style") == "vigie"
    page.goto(site + "/reglages/apparence")
    with page.expect_navigation():
        page.check("input[name=habillage][value=vigie]")
    contexte.add_init_script(OBSERVER_TITRE)
    manquants = []
    for chemin in PAGES + ["/actualites/vigie"]:
        page.goto(site + chemin)
        page.wait_for_load_state("networkidle")
        if not page.locator("#contenu h1").count():
            continue
        page.wait_for_timeout(1100)
        texte = page.locator("#contenu h1").first.inner_text()
        if not page.evaluate("window.__decode") or "▌" in texte:
            manquants.append(f"{chemin} : {texte!r}")
    assert not manquants, "titres non décodés :\n" + "\n".join(manquants)
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_logo_anneau_et_info_bulle(site, navigateur, monkeypatch):
    """Création IA en cours : l'anneau tourne à la place du papillon ; survol (souris) ou appui long (doigt) = une
    info-bulle qui dit ce qui est en cours ; un appui court ouvre toujours l'accueil."""
    from claunote import db
    monkeypatch.setattr(db, "generations", lambda compte_id, suivies=(): {
        "actives": ["r5"], "finies": [], "quoi": {"r5": "Création de la fiche « <b>VLAN</b> »"}})
    for ecran in ("pc", "iphone"):
        contexte = navigateur.new_context(**(IPHONE if ecran == "iphone" else {"viewport": {"width": 1280, "height": 800}}))
        page, erreurs = _connecter(contexte, site)
        page.goto(site + "/reviser")
        page.wait_for_load_state("networkidle")
        assert page.locator("#logo-anime .anneau").evaluate("e => getComputedStyle(e).opacity") == "1"
        bulle = page.locator("#bulle-logo")
        assert bulle.is_hidden()
        if ecran == "pc":
            page.hover("#logo-anime")
        else:
            page.dispatch_event(".marque", "touchstart")
            page.wait_for_timeout(600)
        bulle.wait_for(state="visible")
        assert "Création de la fiche « <b>VLAN</b> »…" in bulle.inner_text()   # texte, jamais du HTML
        assert bulle.locator(".bulle-titre").text_content() == "En cours"
        boite, logo = bulle.bounding_box(), page.locator("#logo-anime").bounding_box()
        assert boite["y"] > logo["y"] + logo["height"] and boite["x"] + boite["width"] <= (390 if ecran == "iphone" else 1280)
        assert not erreurs, "\n".join(erreurs)
        contexte.close()


@pytest.mark.parametrize("ecran", ["pc", "iphone"])
def test_note_mise_en_forme_sans_remonter(site, navigateur, ecran):
    """Gras, liste, titre… au milieu d'une longue note : la page reste où elle est. OverType remettait sa hauteur
    à « auto » pour la mesurer, la page raccourcissait d'un coup et le navigateur la ramenait tout en haut."""
    contexte = navigateur.new_context(**(IPHONE if ecran == "iphone" else {"viewport": {"width": 1100, "height": 800}}))
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/notes/nouvelle")
    page.wait_for_load_state("networkidle")
    page.locator("#texte-note").fill("\n\n".join(f"Paragraphe {i} avec du texte pour remplir la note." for i in range(120)))
    page.wait_for_timeout(200)
    placer = """() => { const t = document.getElementById('texte-note'), i = t.value.indexOf('Paragraphe 80');
      t.focus({ preventScroll: true }); t.setSelectionRange(i, i + 10);
      window.scrollTo(0, scrollY + t.getBoundingClientRect().top + t.offsetHeight * .66 - 300); return scrollY; }"""
    actions = [f"[data-md={q}]" for q in ("gras", "italique", "souligne", "liste", "numero", "case", "citation", "titre",
                                          "code")] + ["[data-histo=undo]", "Control+b"]
    for action in actions:
        avant, contenu = page.evaluate(placer), page.locator("#texte-note").input_value()
        page.wait_for_timeout(100)
        if action.startswith("["):
            bouton = page.locator(action)
            bouton.tap() if ecran == "iphone" else bouton.click()
        else:
            page.keyboard.press(action)
        page.wait_for_timeout(250)
        apres = page.evaluate("scrollY")
        assert avant > 1000, f"note trop courte pour le test ({avant})"
        assert abs(apres - avant) < 50, f"{action} : la page a sauté de {avant} à {apres}"
        assert page.locator("#texte-note").input_value() != contenu, f"{action} : rien n'a changé"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def _note_ouverte(site, navigateur, monkeypatch, contenu):
    from tests.test_notes import FaussesNotes
    carnet = FaussesNotes()
    carnet.installer(monkeypatch)
    i = carnet.creer("Titre", contenu)["id"]
    contexte = navigateur.new_context(service_workers="block")
    page, _ = _connecter(contexte, site)
    page.goto(f"{site}/notes/{i}")
    page.wait_for_load_state("networkidle")
    return carnet.notes[i], page, contexte


def test_grosse_note_s_enregistre(site, navigateur, monkeypatch):
    """Plus de 64 Ko : le navigateur refuse un envoi « keepalive », la note ne s'enregistrait plus jamais."""
    note, page, contexte = _note_ouverte(site, navigateur, monkeypatch, "mot " * 20_000)
    page.fill("[name=titre]", "Import Word")
    page.locator("#etat-note", has_text="Enregistrée ·").wait_for(timeout=8000)
    assert note["titre"] == "Import Word"
    contexte.close()


def test_ctrl_s_pendant_un_envoi_lent_n_oublie_rien(site, navigateur, monkeypatch):
    note, page, contexte = _note_ouverte(site, navigateur, monkeypatch, "début")
    page.evaluate("""() => { const f = window.fetch;   // connexion lente
      window.fetch = (u, o) => o && o.method === 'POST' ? new Promise((r) => setTimeout(r, 1500)).then(() => f(u, o)) : f(u, o); }""")
    page.fill("#texte-note", "un")
    page.wait_for_timeout(1200)   # l'envoi de « un » est en route
    page.fill("#texte-note", "un DEUX")
    page.keyboard.press("Control+s")
    page.wait_for_timeout(5000)
    assert note["contenu"] == "un DEUX"
    contexte.close()


@pytest.mark.parametrize("ecran", ["pc", "iphone"])
def test_confirmation_maison_et_annuler(site, navigateur, ecran):
    """static/controle.js : data-confirmer ouvre la feuille de l'appli (pas la fenêtre du navigateur), « Annuler » ne
    fait rien, l'action ne part qu'après « oui » ; le message posé par le serveur s'affiche avec son bouton Annuler."""
    contexte = navigateur.new_context(**(IPHONE if ecran == "iphone" else {"viewport": {"width": 1280, "height": 800}}))
    page, erreurs = _connecter(contexte, site)
    page.on("dialog", lambda d: (_ for _ in ()).throw(AssertionError(f"fenêtre du navigateur : {d.message}")))
    page.goto(site + "/reglages")
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => {
      const f = document.createElement('form');
      f.method = 'post'; f.action = '/nulle-part'; f.dataset.confirmer = 'Supprimer ce test ? Il reste 30 jours.';
      f.innerHTML = '<button id="b-test">Supprimer</button>';
      f.addEventListener('submit', (e) => { if (!e.defaultPrevented) { window.parti = (window.parti || 0) + 1; e.preventDefault(); } });
      document.querySelector('main').append(f); }""")
    page.click("#b-test")
    feuille = page.locator("dialog.confirmation[open]")
    assert feuille.is_visible() and "Supprimer ce test ?" in feuille.inner_text() and "30 jours" in feuille.inner_text()
    assert page.evaluate("document.activeElement.textContent") == "Annuler"   # jamais l'action qui détruit par défaut
    page.click("dialog.confirmation .confirmation-garder")
    page.wait_for_timeout(250)
    assert page.evaluate("window.parti || 0") == 0 and page.locator("dialog.confirmation").count() == 0
    page.click("#b-test")
    page.click("dialog.confirmation .danger-plein")
    page.wait_for_timeout(250)
    assert page.evaluate("window.parti || 0") == 1
    # Message après une action, avec Annuler (le cookie est lu une seule fois)
    page.evaluate("""() => { document.cookie = 'claunote_fait=' + encodeURIComponent(JSON.stringify(
      {t: 'Note supprimée', a: '/supprimes/3/restaurer'})) + '; path=/'; }""")
    page.reload()
    page.wait_for_load_state("networkidle")
    toast = page.locator(".retour-action.visible")
    toast.wait_for(timeout=3000)
    assert "Note supprimée" in toast.inner_text() and toast.locator(".retour-action-annuler").is_visible()
    assert "claunote_fait" not in page.evaluate("document.cookie")
    assert page.evaluate("document.documentElement.scrollWidth") <= (390 if ecran == "iphone" else 1280)
    assert not erreurs, "\n".join(erreurs)
    contexte.close()
