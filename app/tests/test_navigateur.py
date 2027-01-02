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


def _fondu_coupe(texte):
    """Message de Chromium, pas une erreur de nos scripts (aucun ne lance de transition) : le fondu entre deux pages
    (@view-transition, ordinateur) coupé parce que le test change de page ou de taille avant sa fin."""
    return str(texte).startswith("Transition was aborted because of invalid state")


def _connecter(contexte, site):
    page = contexte.new_page()
    erreurs = []
    page.on("pageerror", lambda e: _fondu_coupe(e) or erreurs.append(f"{page.url} : {e}"))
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


def _attendre(page, js, secondes=10):
    """Attend que l'expression soit vraie. wait_for_function l'évalue dans la page, ce que sa CSP refuse ; et la page
    peut se recharger entre-temps."""
    fin = time.monotonic() + secondes
    while True:
        try:
            if page.evaluate(js):
                return
        except ErreurPlaywright as e:
            if "navigation" not in e.message:
                raise
        assert time.monotonic() < fin, f"jamais vrai : {js}"
        page.wait_for_timeout(50)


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
        assert round(resume.bounding_box()["height"], 2) >= 44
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
    menu = page.locator("details.menu-plus")
    assert menu.count() == 1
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
    assert lignes.count() >= 3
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
    page.locator("#choix-vue a", has_text="Original").click()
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
    page.locator("#choix-vue a", has_text="Original").click()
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
    assert lignes.count() >= 3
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
    page.locator("dialog.confirmation").wait_for(state="detached")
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


# --- Rafraîchissement invisible (static/site.js) ----------------------------------------------------------

FAUX_DIRECT = """window.EventSource = function () { this.readyState = 1; window.__direct = this; };"""


def _en_direct(contexte, site, chemin):
    """Page ouverte, flux temps réel remplacé par window.__direct.onmessage() ; doigt loin de l'écran (4 s de calme)."""
    contexte.add_init_script(FAUX_DIRECT)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + chemin)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(4200)
    return page, erreurs


def _relectures(page, attente_ms=0):
    """Heures des relectures invisibles ; chacune dure au moins attente_ms."""
    vues = []

    def passer(route):
        if route.request.headers.get("x-rafraichir"):
            vues.append(time.monotonic())
            if attente_ms:
                page.wait_for_timeout(attente_ms)
        route.continue_()
    page.route("**/*", passer)
    return vues


def test_rafraichissement_garde_les_elements_en_place(site, navigateur, monkeypatch):
    """Le contenu change sur place : un seul #contenu, et ce qui n'a pas changé reste le même élément (ses clics aussi).
    Idiomorph recevait #contenu lui-même : il le mettait dans l'ancien et recréait toute la page."""
    from claunote import db
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _en_direct(contexte, site, "/bibliotheque")
    page.evaluate("document.querySelector('#contenu h1').temoin = 'le même'")
    monkeypatch.setattr(db, "nb_a_verifier", lambda: 4)
    page.evaluate("__direct.onmessage()")
    page.get_by_text("4 documents à vérifier").first.wait_for(timeout=8000)
    assert page.locator("#contenu").count() == 1
    assert page.evaluate("document.querySelector('#contenu h1').temoin") == "le même"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_confirmation_ouverte_jamais_pour_la_ligne_suivante(site, navigateur, monkeypatch):
    """« Supprimer pour de bon ? » reste à l'écran pendant que la liste change (autre appareil). Le contenu change sur
    place : le formulaire qui attendait le « oui » devenait celui d'un autre élément, effacé à sa place."""
    import datetime as dt

    from claunote import supprimes
    liste, effaces = [], []

    def element(i, titre):
        return {"id": i, "genre": "note", "genre_affiche": "Note", "titre": titre, "jours_restants": 20,
                "le": dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)}
    liste[:] = [element(1, "Ancienne note")]
    monkeypatch.setattr(supprimes, "liste", lambda: list(liste))
    monkeypatch.setattr(supprimes, "effacer", lambda sid: effaces.append(sid) or True)
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _en_direct(contexte, site, "/supprimes")
    page.locator("[aria-label='Supprimer pour de bon']").first.click()
    page.locator("dialog.confirmation[open]").wait_for()
    liste.insert(0, element(2, "Note à garder"))
    page.wait_for_timeout(4200)
    page.evaluate("__direct.onmessage()")
    page.wait_for_timeout(1500)
    page.locator("dialog.confirmation .danger-plein").click()
    page.wait_for_url("**/supprimes")
    page.wait_for_timeout(500)
    assert effaces == [1]
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_menu_ouvert_pas_referme_par_un_rechargement(site, navigateur, monkeypatch):
    """Page « recharger » (Réviser) : un menu ouvert plus de 4 s ne se referme pas sous le doigt ; la page suit après."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _en_direct(contexte, site, "/reviser")
    page.locator("details.menu-plus > summary").click()
    page.evaluate("window.temoin = 1; document.getElementById('contenu').dataset.empreinte = 'avant'")
    page.wait_for_timeout(4200)
    page.evaluate("__direct.onmessage()")
    page.wait_for_timeout(1500)
    assert page.evaluate("window.temoin === 1 && document.querySelector('details.menu-plus').open")
    page.keyboard.press("Escape")
    _attendre(page, "window.temoin === undefined", 12)
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


@pytest.mark.parametrize("ecran", ["pc", "iphone"])
def test_actualites_garde_ce_que_tu_lis_apres_un_rafraichissement(site, navigateur, monkeypatch, ecran):
    """La mise à jour automatique ne referme ni « Pas encore lus » (même quand son nombre, ou un autre bloc, change), ni
    le point ouvert, et n'éteint pas le bouton « Titres »."""
    import datetime as dt

    from claunote import actualites, db
    maintenant = time.time()
    anciens = ["Ancien A", "Ancien B"]
    monkeypatch.setattr(actualites, "point", lambda: {"le": maintenant, "ids": [1, 2, 3], "en_bref": f"Bref {len(anciens)}.", "points": [
        {"titre": "Du jour", "texte": "Texte du jour", "ids": [1]},
        *({"titre": t, "texte": f"Texte {t}", "ids": [2 + i], "garde": True, "ajoute_le": maintenant - 3600} for i, t in enumerate(anciens))]})
    monkeypatch.setattr(db, "articles_par_ids", lambda ids: [
        {"id": i, "titre": "F", "lien": f"https://ex.fr/{i}", "lu": False, "alerte": False, "source": "Ex",
         "cree_le": dt.datetime.now(dt.timezone.utc)} for i in ids])
    contexte = navigateur.new_context(**(IPHONE if ecran == "iphone" else {"viewport": {"width": 1280, "height": 800}}))
    page, erreurs = _en_direct(contexte, site, "/actualites")
    page.locator("details.anciens > summary").click()
    page.locator(".titre-point", has_text="Ancien B").click()
    if page.locator("[data-affichage=titres]").count():
        page.locator("[data-affichage=titres]").click()
    # Un autre bloc dépliant disparaît aussi : le nombre total de blocs change
    page.evaluate("document.getElementById('contenu').append(Object.assign(document.createElement('details'), {innerHTML: '<summary>Autre</summary>'}))")
    del anciens[0]
    page.wait_for_timeout(4200)
    page.evaluate("__direct.onmessage()")
    page.get_by_text("Bref 1.").wait_for(timeout=8000)
    page.wait_for_timeout(100)
    assert page.locator("details.anciens > summary").inner_text().strip() == "Pas encore lus · 1"
    assert page.get_by_text("Texte Ancien B").is_visible()
    assert page.locator(".titre-point", has_text="Ancien B").get_attribute("aria-expanded") == "true"
    assert page.locator(".titre-point", has_text="Du jour").get_attribute("aria-expanded") == "false"
    if page.locator("[data-affichage=titres]").count():
        assert page.locator("[data-affichage=titres]").get_attribute("aria-pressed") == "true"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_rafraichissement_attend_pdf_ouvert_et_carte_tenue(site, navigateur):
    """Un PDF ouvert dans la page, ou une carte d'« À vérifier » tenue à la souris : le contenu ne change pas dessous."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _en_direct(contexte, site, "/bibliotheque")
    for classe in ("lecteur-pdf-pages", "en-glisse"):
        page.evaluate("""(c) => { const z = document.getElementById('contenu'); z.dataset.empreinte = 'avant';
                                  z.insertAdjacentHTML('beforeend', `<div class="${c} temoin"></div>`); }""", classe)
        page.evaluate("__direct.onmessage()")
        page.wait_for_timeout(1200)
        assert page.locator(".temoin").count() == 1, classe
        page.evaluate("document.querySelector('.temoin').className = 'temoin'")
        page.evaluate("__direct.onmessage()")
        _attendre(page, "!document.querySelector('.temoin')")
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_changement_pendant_une_relecture_pas_oublie(site, navigateur):
    """Une fiche finit pendant que la page se relit : elle se relit encore juste après, pas une minute plus tard."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _en_direct(contexte, site, "/bibliotheque")
    vues = _relectures(page, 1500)
    page.evaluate("__direct.onmessage()")
    page.wait_for_timeout(900)
    page.evaluate("__direct.onmessage()")
    page.wait_for_timeout(4500)
    assert len(vues) == 2, vues
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_changement_juste_avant_de_quitter_l_appli(site, navigateur):
    """L'appli passe derrière juste après un changement et revient dans les 5 s : la page se met quand même à jour."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _en_direct(contexte, site, "/bibliotheque")
    vues = _relectures(page)
    cacher = """(c) => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => c });
                         document.dispatchEvent(new Event('visibilitychange')); }"""
    page.evaluate("__direct.onmessage()")
    page.wait_for_timeout(1500)
    assert len(vues) == 1
    page.evaluate("__direct.onmessage()")
    page.evaluate(cacher, True)
    page.wait_for_timeout(700)
    page.evaluate(cacher, False)
    page.wait_for_timeout(1200)
    assert len(vues) == 2, vues
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_logo_regarde_encore_apres_un_changement_pendant_sa_relecture(site, navigateur):
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    page, erreurs = _en_direct(contexte, site, "/bibliotheque")
    vues = []

    def lent(route):
        vues.append(1)
        page.wait_for_timeout(1000)
        route.continue_()
    page.route("**/generations?*", lent)
    page.evaluate("document.dispatchEvent(new CustomEvent('claunote:evenement'))")
    page.wait_for_timeout(700)
    page.evaluate("document.dispatchEvent(new CustomEvent('claunote:evenement'))")
    page.wait_for_timeout(2500)
    assert len(vues) == 2
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_file_d_analyse_apparue_toute_seule(site, navigateur, monkeypatch):
    """Page Analyses ouverte sur une file vide : un fichier arrive, on peut le cocher et appliquer sans recharger."""
    from claunote import db
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800})
    page, erreurs = _en_direct(contexte, site, "/analyses")
    assert page.locator("#file").count() == 0
    monkeypatch.setattr(db, "file_analyse", lambda: [
        {"kdrive_id": i, "nom": f"tp{i}.pdf", "chemin": f"BTS1/tp{i}.pdf", "lot": "BTS1", "taille": 0, "decision": "analyser",
         "moteur": None, "essais": 0, "cree_le": None, "doc_id": None} for i in (5, 6)])
    page.evaluate("__direct.onmessage()")
    page.wait_for_selector("#file", timeout=8000)
    assert page.locator("#appliquer").is_disabled()
    page.locator("#file input[name=ids]").first.check()
    assert page.locator("#appliquer").is_enabled() and page.inner_text("#nb") == "1"
    page.check("#tout")
    assert page.inner_text("#nb") == "2"
    page.select_option("#file select[name=action]", "supprimer")
    page.click("#appliquer")
    assert "corbeille kDrive" in page.locator("dialog.confirmation[open]").inner_text()
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


# --- Gestes (static/gestes.js) ----------------------------------------------------------------------------

def _pointeur(page, selecteur, points, fin="pointerup"):
    """Un doigt posé sur l'élément, déplacé de point en point, puis levé (ou pris par le système : pointercancel)."""
    page.evaluate("""([s, points, fin]) => { const el = document.querySelector(s);
      const e = (t, [x, y]) => el.dispatchEvent(new PointerEvent(t, { bubbles: true, pointerId: 5, pointerType: 'touch', clientX: x, clientY: y }));
      e('pointerdown', points[0]); points.slice(1).forEach((p) => e('pointermove', p)); e(fin, points[points.length - 1]); }""",
                  [selecteur, points, fin])


@pytest.fixture
def seance(site, navigateur, monkeypatch):
    """Séance de flashcards ouverte sur iPhone ; notees = les notes envoyées."""
    from claunote import db
    from tests.test_site import CARTE
    monkeypatch.setattr(db, "prochaine_carte", lambda paquet=None, nouvelles_max=None: CARTE)
    monkeypatch.setattr(db, "revision", lambda i: {"id": i, "genre": "cartes", "sujet": "VLAN", "statut": "pret"})
    contexte = navigateur.new_context(**IPHONE, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    notees = []

    def noter(route):
        corps = route.request.post_data or ""
        notees.append(corps.split('name="note"')[1].split()[0] if 'name="note"' in corps else corps)
        route.fulfill(status=204)
    page.route("**/noter", noter)

    def ouvrir(reponse=""):
        page.goto(site + "/cartes/session?paquet=8")
        page.wait_for_load_state("networkidle")
        page.evaluate("""(t) => { if (t) document.querySelector('.verso').textContent = t;
                                  document.getElementById('reponse').open = true; }""", reponse)
        page.wait_for_timeout(900)
        return page
    yield ouvrir, notees, contexte
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_flashcard_longue_defile_sans_etre_notee(seance):
    """Réponse plus haute que l'écran : le doigt vers le haut la fait défiler (elle était notée « Facile » sans être lue) ;
    → et ← notent toujours."""
    ouvrir, notees, contexte = seance
    page = ouvrir("Étape de configuration du trunk. " * 90)
    assert page.evaluate("document.querySelector('.flashcard').offsetHeight") > 844
    assert "Facile" not in page.inner_text(".aide-glisser")
    cdp = contexte.new_cdp_session(page)

    def doigt(type_, x=None, y=None):
        cdp.send("Input.dispatchTouchEvent", {"type": type_, "touchPoints": [] if x is None else [{"x": x, "y": y}]})
    doigt("touchStart", 200, 600)
    for i in range(1, 13):
        doigt("touchMove", 200, 600 - 20 * i)
        page.wait_for_timeout(16)
    doigt("touchEnd")
    page.wait_for_timeout(900)
    assert page.evaluate("scrollY") > 100 and notees == []
    doigt("touchStart", 100, 400)
    for i in range(1, 13):
        doigt("touchMove", 100 + 18 * i, 400)
        page.wait_for_timeout(16)
    doigt("touchEnd")
    page.wait_for_timeout(900)
    assert notees == ["4"]


def test_flashcard_courte_glisse_dans_les_quatre_sens(seance):
    ouvrir, notees, _ = seance
    page = ouvrir()
    assert "Facile" in page.inner_text(".aide-glisser")
    _pointeur(page, ".flashcard", [[200, 400], [200, 340], [200, 240]])
    page.wait_for_timeout(700)
    assert notees == ["5"]


def test_flashcard_glisse_interrompu_ne_note_pas(seance):
    """Appel ou geste d'iOS pendant le glissé (pointercancel) : la carte revient, rien n'est noté."""
    ouvrir, notees, _ = seance
    page = ouvrir()
    _pointeur(page, ".flashcard", [[100, 300], [160, 300], [260, 300]], "pointercancel")
    page.wait_for_timeout(1000)
    assert notees == [] and page.locator(".flashcard").is_visible()


def test_article_glisse_une_seule_fois_apres_un_rafraichissement(site, navigateur):
    """L'article gardé par le rafraîchissement ne reçoit pas ses gestes deux fois (« Favori » s'annulait lui-même), et un
    glissé interrompu ne fait rien."""
    contexte = navigateur.new_context(**IPHONE, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/actualites")
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => { document.getElementById('contenu').insertAdjacentHTML('beforeend',
        '<ul class="actus"><li id="a1"><p>Article</p><button type="button" class="favori">★</button></li></ul>');
      window.favoris = 0; document.querySelector('#a1 .favori').addEventListener('click', () => { window.favoris += 1; });
      const pret = () => document.dispatchEvent(new CustomEvent('claunote:contenu'));
      pret(); document.getElementById('a1').className = ''; pret(); }""")
    assert "glissable-x" in page.locator("#a1").get_attribute("class")
    _pointeur(page, "#a1", [[300, 300], [240, 300], [120, 300]], "pointercancel")
    assert page.evaluate("favoris") == 0
    page.wait_for_timeout(700)
    _pointeur(page, "#a1", [[300, 300], [240, 300], [120, 300]])
    assert page.evaluate("favoris") == 1
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_deux_doigts_sur_deux_boutons(site, navigateur):
    """Le premier bouton touché reprend sa taille même si un deuxième doigt se pose ailleurs."""
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/analyses")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(700)
    tailles = page.evaluate("""async () => { const [a, b] = document.querySelectorAll('main button:not(:disabled)');
      const e = (el, t, i) => el.dispatchEvent(new PointerEvent(t, { bubbles: true, pointerId: i, pointerType: 'touch' }));
      e(a, 'pointerdown', 1); e(b, 'pointerdown', 2); await new Promise((o) => setTimeout(o, 200));
      e(a, 'pointerup', 1); e(b, 'pointerup', 2); await new Promise((o) => setTimeout(o, 1500));
      return [a.style.transform, b.style.transform]; }""")
    assert tailles == ["", ""]
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_zoom_sans_attendre_les_images_plus_bas(site, navigateur):
    """Le zoom s'ouvre même si une image « lazy » loin en bas n'est pas encore demandée, et la charge ensuite."""
    contexte = navigateur.new_context(**IPHONE, service_workers="block")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages")
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => { const image = (id, lazy) => { const i = new Image(); i.id = id; i.dataset.zoom = '';
        if (lazy) i.loading = 'lazy'; i.src = '/static/icone-192.png?' + id; i.width = i.height = 60; return i; };
      const main = document.querySelector('main'), vide = document.createElement('div'); vide.style.height = '9000px';
      main.prepend(image('haut')); main.append(vide, image('bas', true)); scrollTo(0, 0); }""")
    _attendre(page, "document.getElementById('haut').naturalWidth > 0")
    assert page.evaluate("document.getElementById('bas').naturalWidth") == 0
    page.click("#haut")
    page.wait_for_selector(".pswp--open", timeout=5000)
    _attendre(page, "document.getElementById('bas').naturalWidth > 0")
    page.keyboard.press("ArrowRight")
    _attendre(page, "[...document.querySelectorAll('.pswp__img')].some((i) => (i.src || '').endsWith('?bas') && i.naturalWidth === 192)")
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


# --- Clavier, contraste, petits écrans --------------------------------------------------------------------

def test_menu_plus_au_clavier(site, navigateur):
    """Menu ••• : Échap le ferme et rend le focus au bouton ; il se ferme aussi quand Tab en sort."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages")
    page.wait_for_load_state("networkidle")
    ouvert = "document.querySelector('details.menu-plus').open"
    page.focus("details.menu-plus > summary")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    page.keyboard.press("Tab")
    assert page.evaluate(ouvert) and page.evaluate("!!document.activeElement.closest('.feuille-haut')")
    page.keyboard.press("Escape")
    _attendre(page, "!" + ouvert)
    assert page.evaluate("document.activeElement.matches('details.menu-plus > summary')")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    page.evaluate("[...document.querySelectorAll('.menu-plus .feuille-haut :is(a, button)')].filter(e => e.getClientRects().length).pop().focus()")
    page.keyboard.press("Tab")
    _attendre(page, "!" + ouvert)
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_apparence_au_clavier_et_cercle_du_theme(site, navigateur):
    """Flèche sur « Clair ou sombre » : le nouveau thème s'ouvre en cercle, le focus reste sur le choix, et l'anneau du
    choix ne disparaît pas quand il a le focus."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800})
    contexte.add_init_script("""new MutationObserver((ms) => { if (ms.some((m) => [...m.addedNodes].some((n) => n.className === 'voile-theme')))
      window.__cercle = true; }).observe(document, { subtree: true, childList: true });""")
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages/apparence")
    page.wait_for_load_state("networkidle")
    page.focus("input[name=mode]:checked")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    page.wait_for_timeout(300)
    assert page.evaluate("getComputedStyle(document.querySelector('.option:has(input:focus-visible) .mini')).boxShadow") != "none"
    with page.expect_navigation():
        page.keyboard.press("ArrowRight")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.activeElement.name + document.activeElement.checked") == "modetrue"
    page.check("input[name=mode][value=sombre]")
    _attendre(page, "document.documentElement.dataset.theme === 'sombre' && window.__cercle")
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


@pytest.mark.parametrize("theme", ["clair", "sombre"])
def test_contraste_augmente_avec_une_saison(site, navigateur, theme):
    """« Contraste augmenté » (iPhone : Accessibilité) agit aussi avec un thème de saison : texte secondaire à 7:1."""
    lire = """() => { const c = document.createElement('canvas').getContext('2d'), l = (v) => {
        c.fillStyle = getComputedStyle(document.documentElement).getPropertyValue(v); c.fillRect(0, 0, 1, 1);
        const [r, g, b] = [...c.getImageData(0, 0, 1, 1).data].map((x) => { x /= 255; return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; });
        return .2126 * r + .7152 * g + .0722 * b; };
      const e = document.createElement('p'); e.className = 'doux'; document.body.append(e);
      const s = getComputedStyle(e).color, f = l('--fond-doux'); document.documentElement.style.setProperty('--essai', s);
      const t = l('--essai'); return (Math.max(t, f) + .05) / (Math.min(t, f) + .05); }"""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800}, contrast="more", service_workers="block")
    page, erreurs = _connecter(contexte, site)
    for saison in ("hiver", "ete"):
        page.request.post(site + "/reglages/apparence", form={"mode": theme, "habillage": saison}, headers={"Origin": site})
        page.goto(site + "/reglages")
        assert page.evaluate("document.documentElement.dataset.saison") == saison
        assert page.evaluate(lire) >= 7, saison
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


@pytest.mark.parametrize("largeur", [390, 320])
def test_compteur_de_cours_sur_une_ligne(site, navigateur, monkeypatch, largeur):
    """« Cours 288 » dans la barre du bas : une seule ligne, la barre ne grandit pas, rien ne sort de l'onglet."""
    from claunote import db
    monkeypatch.setattr(db, "nb_documents", lambda: 288)
    contexte = navigateur.new_context(**{**IPHONE, "viewport": {"width": largeur, "height": 844}})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/reglages")
    m = page.evaluate("""() => { const a = document.getElementById('maj-o-cours'), b = document.getElementById('maj-o-notes');
      const r = (e) => e.getBoundingClientRect(), s = a.querySelector('span');
      return { n: s.textContent, a: r(a).height, b: b.firstElementChild ? r(s).height : 0, dehors: Math.max(r(a).left - r(s).left, r(s).right - r(a).right) }; }""")
    assert "288" in m["n"] and m["b"] < 24 and m["dehors"] <= 0, m
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_reperes_visibles_etat_et_joindre(site, navigateur):
    """Point « en cours » de l'État du serveur coloré, « Joindre un fichier » entouré au clavier."""
    contexte = navigateur.new_context(viewport={"width": 1280, "height": 800})
    page, erreurs = _connecter(contexte, site)
    page.goto(site + "/etat")
    assert page.evaluate("""() => { const p = document.createElement('span'); p.className = 'point actif';
      document.getElementById('contenu').append(p); return getComputedStyle(p).backgroundColor; }""") != "rgba(0, 0, 0, 0)"
    page.goto(site + "/reviser/nouvelle")
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => { document.querySelectorAll('details').forEach((d) => { d.open = true; });
                             document.querySelectorAll('[hidden]').forEach((d) => { d.hidden = false; }); }""")
    champ = page.locator(".joindre-bouton input").first
    champ.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.name") == "pieces"
    assert page.evaluate("getComputedStyle(document.activeElement.parentElement).outlineStyle") == "solid"
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_onglet_ouvert_visible_et_liens_de_44_px(site, navigateur):
    contexte = navigateur.new_context(**IPHONE)
    page, erreurs = _connecter(contexte, site)
    for chemin in ("/etat", "/etat/sauvegardes", "/etat/erreurs", "/reglages/fonctionnalites", "/reglages/memoire", "/supprimes", "/organiser", "/hors-cours"):
        page.goto(site + chemin)
        r = page.evaluate("""() => { const a = document.querySelector('.onglets-page .actif').getBoundingClientRect();
            return {gauche: a.left, droite: a.right, haut: a.height, page: scrollX + scrollY}; }""")
        # Au centième de pixel : Chromium rend 43,99998 pour 44 px placés entre deux pixels
        assert r["gauche"] >= 0 and r["droite"] <= 390 and round(r["haut"], 2) >= 44 and r["page"] == 0, f"{chemin} : {r}"
    page.goto(site + "/deposer")
    assert round(page.locator(".aide-repliee summary").first.bounding_box()["height"], 2) >= 44
    assert not erreurs, "\n".join(erreurs)
    contexte.close()


def test_visite_annonce_ranger_seulement_s_il_est_au_menu(site, navigateur):
    contexte = navigateur.new_context(**IPHONE)
    page, _ = _connecter(contexte, site)
    for avec in (True, False):
        page.goto(site + "/reglages")
        page.wait_for_load_state("networkidle")
        if not avec:   # compte sans le droit de ranger : l'entrée n'est pas dans son menu Plus
            page.evaluate("document.querySelectorAll(\"a[href='/a-verifier']\").forEach((a) => a.remove())")
        page.locator("[data-visite]").click()
        while page.locator(".driver-popover-title").inner_text() != "Plus":
            avant = page.locator(".driver-popover-title").inner_text()
            assert "BTS" not in page.locator(".driver-popover-description").inner_text()
            page.locator(".driver-popover-next-btn").click()
            _attendre(page, f"document.querySelector('.driver-popover-title')?.textContent !== {avant!r}")
        assert ("Ranger" in page.locator(".driver-popover-description").inner_text()) is avec
    contexte.close()
