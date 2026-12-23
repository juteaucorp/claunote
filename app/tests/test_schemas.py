import re
import pytest

from claunote import pdf, revision, schemas

DOT = '```dot Le DHCP\ndigraph { rankdir=LR; pc [label="PC"]; pc -> srv [label="1. Discover"] }\n```'
SVG = ('```svg Une trame\n<svg viewBox="0 0 200 100"><script>alert(1)</script><style>p{color:red}</style>'
       '<defs><marker id="f" orient="auto"><path d="M0,0 L8,4 L0,8 z"/></marker></defs>'
       '<path d="M10 50 L150 50" stroke="black" marker-end="url(#f)" onclick="x()"/>'
       '<text x="20" y="20">a &lt; b</text><image href="https://x.test/y.png"/><a href="https://x.test">lien</a>'
       '<rect width="10" height="10" fill="url(https://x.test/z)"/></svg>\n```')
avec_graphviz = pytest.mark.skipif(not schemas.graphviz_present(), reason="Graphviz (dot) n'est pas installé")


def test_svg_nettoye_et_redimensionnable():
    texte, figures = schemas.proteger(f"Avant\n\n{SVG}\n\nAprès")
    assert "SCHEMAJETON0FIN" in texte and "<svg" not in texte and len(figures) == 1
    f = figures[0]
    assert f.startswith('<figure class="schema"><svg') and "<figcaption>Une trame</figcaption>" in f
    for interdit in ("script", "alert", "<style", "onclick", "<image", "x.test", "<a "):
        assert interdit not in f
    assert "a &lt; b" in f and 'width="200"' in f and 'height="100"' in f
    # Les identifiants sont propres au schéma : deux flèches « f » sur une même page ne se mélangent pas
    assert 'id="f"' not in f and "url(#s" in f


def test_svg_sans_viewbox_ou_faux():
    assert 'viewBox="0 0 300 150"' in schemas.nettoyer_svg('<svg width="300" height="150"><rect width="5" height="5"/></svg>')
    assert schemas.nettoyer_svg("<svg><rect/></svg>") is None          # aucune taille
    assert schemas.nettoyer_svg('<svg viewBox="0 0 10 10"><rect>') is None  # XML faux
    assert schemas.nettoyer_svg('<svg viewBox="0 0 10 10"></svg>') is None  # vide
    assert schemas.nettoyer_svg('<!DOCTYPE svg [<!ENTITY a "b">]><svg viewBox="0 0 1 1"><rect/></svg>') is None


@avec_graphviz
def test_dot_dessine_et_code_faux_retire():
    texte, figures = schemas.proteger(f"# Fiche\n\n{DOT}\n\nSuite")
    assert len(figures) == 1 and "Discover" in figures[0] and "<figcaption>Le DHCP</figcaption>" in figures[0]
    faux = "```dot\ndigraph { a -> \n```"
    assert schemas.proteger(faux)[1] == []  # reste un bloc de code à l'affichage
    propre, gardes, retires = schemas.nettoyer(f"Début\n\n{DOT}\n\n{faux}\n\nFin")
    assert (gardes, retires) == (1, 1) and "a -> \n" not in propre and "Discover" in propre and "Fin" in propre


@avec_graphviz
def test_schema_dans_le_site_et_le_pdf(monkeypatch):
    from claunote import main
    contenu = f"## Vue d'ensemble\nVoir [D1].\n\n{DOT}\n\n{SVG}\n\n> **Attention** : piège.\n\n> Citation simple."
    rendu = main.rendu_markdown(contenu)
    assert rendu.count('<figure class="schema">') == 2 and "SCHEMAJETON" not in rendu and "```" not in rendu
    assert '<blockquote class="encadre e-attention">' in rendu and "<blockquote>\n<p>Citation" in rendu
    assert str(pdf.md(contenu)).count("<svg") == 2
    rev = {"sujet": "DHCP", "genre": "fiche", "statut": "pret", "contenu": contenu, "reperes": {}, "sources_web": []}
    assert pdf.revision_pdf(rev, {})[:4] == b"%PDF"


def test_code_ordinaire_intact():
    from claunote import main
    rendu = main.rendu_markdown("```python\nprint('<svg>')\n```\n\n`dot -Tsvg`")
    assert "figure" not in rendu and "print(" in re.sub(r"<[^>]+>", "", rendu)   # coloré par Pygments : texte intact


def test_quiz_melange_et_schema():
    q = ('{"questions": [{"question": "Q", "choix": ["bonne", "b", "c", "d"], "reponse": 0, "explication": "e",'
         ' "schema": "<svg viewBox=\\"0 0 10 10\\"><rect width=\\"5\\" height=\\"5\\"/></svg>"},'
         ' {"question": "R", "choix": ["x", "y", "Les deux"], "reponse": 2, "schema": "<svg>faux"}]}')
    positions = set()
    for _ in range(40):
        a, b = revision.parse_quiz(q, melanger=True)
        assert a["choix"][a["reponse"]] == "bonne" and sorted(a["choix"]) == ["b", "bonne", "c", "d"]
        positions.add(a["reponse"])
        assert b["choix"] == ["x", "y", "Les deux"] and b["reponse"] == 2  # « Les deux » reste en dernier
    assert len(positions) > 1 and "schema" in a and "schema" not in b
    assert revision.parse_quiz(q)[0]["reponse"] == 0  # sans mélange : tel quel
    assert "<svg" in str(schemas.figure(a["schema"]))


def test_prompts_autorisent_les_schemas():
    for genre in ("fiche", "examen", "plan"):
        p = revision.prompt(genre, "VLAN", date_eval=__import__("datetime").date(2030, 1, 2))
        assert "```dot" in p and "```svg" in p and "digraph { rankdir=LR" in p
    assert '"schema"' not in revision.prompt("cartes", "VLAN") and "`schema`" in revision.prompt("quiz", "VLAN")


def test_fiche_dense_pdf():
    """Une fiche sort en synthèse : titre à part, une couleur par partie, questions et réponses repérées."""
    contenu = ("# MATHS — FICHE SYNTHÈSE\n\n## 1. SUITES\nTexte :\n- **q** = $e^{a+b}$ [D1]\n\n## 2. PIÈGES\n- x\n\n"
               "## 3. QUESTIONS\n1. Quoi ?\n\n## RÉPONSES\n1. Ça.")
    titre, corps = pdf.fiche_dense(str(pdf.md(contenu)))
    assert titre == "MATHS — FICHE SYNTHÈSE" and "<h1>" not in corps
    assert 'class="partie c0"><h2>1. SUITES' in corps and 'class="partie c1"><h2>2. PIÈGES' in corps
    assert 'class="partie questions"' in corps and 'class="partie reponses"' in corps
    assert "<li><strong>q</strong> = e<sup>a+b</sup>" in corps
    rev = {"sujet": "Maths", "genre": "fiche", "statut": "pret", "contenu": contenu, "reperes": {}}
    assert pdf.section(rev, {})["dense"] and pdf.revision_pdf(rev, {})[:4] == b"%PDF"
    assert not pdf.section(dict(rev, genre="plan"), {})["dense"]



def test_fiche_dense_aux_couleurs_de_claunote():
    """Marque et logo de Claunote en tête ; ajouts de l'IA en ✚ avec une légende, repères discrets."""
    contenu = "# MATHS — FICHE SYNTHÈSE\n\n## 1. SUITES [IA]\n- **q** = raison [D1][IA]\n\n## 2. PIÈGES\n- x"
    rev = {"sujet": "Maths", "genre": "fiche", "statut": "pret", "contenu": contenu, "reperes": {}}
    s = pdf.section(rev, {})
    assert s["ia"] and "pas dans tes cours" not in str(s["corps"]) and str(s["corps"]).count('class="ia"') == 2
    assert '<span class="ref">D1</span>' in str(s["corps"])
    vus = []
    rendre = pdf.rendre
    pdf.rendre = lambda html: vus.append(html) or b"%PDF"
    try:
        pdf.revision_pdf(rev, {})
    finally:
        pdf.rendre = rendre
    assert "Claunote · fiche synthèse" in vus[0] and "logo.svg" in vus[0] and "= pas dans tes cours" in vus[0]
    assert "table-layout: fixed" in pdf.style()
    # Ailleurs (épreuve, plan), le badge « pas dans tes cours » reste
    assert "pas dans tes cours" in str(pdf.md("x [IA]"))


def test_livret_sans_programme():
    """Le livret d'une campagne ne contient le programme jour par jour que si on le demande."""
    import datetime as dt
    vus = []
    campagne = {"titre": "BTS blanc", "debut": dt.date(2026, 11, 16), "fin": dt.date(2026, 11, 20), "consigne": "",
                "programme": {"jours": [{"date": "2026-11-16", "titre": "", "taches": [
                    {"matiere": "Maths", "quoi": "Suites", "duree": 30, "support": ""}]}]}}
    rendre = pdf.rendre
    pdf.rendre = lambda html: vus.append(html) or b"%PDF"
    try:
        pdf.campagne_pdf(campagne, [], {})
        pdf.campagne_pdf(campagne, [], {}, programme=True)
    finally:
        pdf.rendre = rendre
    assert "Programme jour par jour" not in vus[0] and "Programme jour par jour" in vus[1]


def test_svg_attributs_de_dessin_seulement():
    """Tout attribut inconnu du dessin part : HTMX exécute les siens dès que la page s'ouvre."""
    svg = schemas.nettoyer_svg(
        '<svg viewBox="0 0 10 10" xmlns:e="http://e" hx-get="/a"><g data-hx-post="/x" HX-POST="/y" e:hx-get="/z" data-tag="t" '
        'tabindex="0" class="node"><rect class="ajout-tag" width="9" height="9" hx-post="/doc/1/visibilite" hx-trigger="load" '
        'stroke-dasharray="4 2" style="fill:red; background:url(#a); f\\ill:x; font-size:4px"/></g></svg>')
    assert not re.search(r"hx|data-|tabindex|ajout-tag|background|\\", svg, re.I)
    assert '<g class="node">' in svg and 'stroke-dasharray="4 2"' in svg and 'style="fill:red; font-size:4px"' in svg


def test_contenu_hostile_sans_attribut_actif():
    """Notes piégées essayées une par une : aucune balise ni attribut qui agit n'arrive dans la page."""
    from html.parser import HTMLParser
    from claunote import main
    hx = 'hx-post="/x" hx-trigger="load"'
    dessins = ['<rect width="1" onload="a()" ONCLICK="b()" onbegin="c()" data-hx-get="/y" data-confirmer="x"/>',
               '<rect xmlns:h="http://www.w3.org/1999/xhtml" h:onclick="a()" h:hx-post="/x" width="1"/>',
               '<use href="https://e/x.svg#a"/><use href="data:image/svg+xml,x"/><use xlink:href="javascript:alert(1)"/>',
               '<a href="javascript:alert(1)"><rect width="1"/></a><rect width="2"/>',
               '<rect width="1"><animate attributeName="href" to="javascript:1"/><set attributeName="onclick" to="x"/></rect>',
               '<foreignObject><div xmlns="http://www.w3.org/1999/xhtml" onclick="x">a</div></foreignObject><rect width="1"/>',
               '<rect width="1" style="fill:url(https://e/x);position:fixed"/><style>*{display:none}</style>',
               '<text><![CDATA[</text></svg><img src=x onerror=alert(1)>]]></text>', f'<text>" {hx} "</text>']
    notes = [f"```svg\n<svg viewBox='0 0 10 10'>{d}</svg>\n```\n\n[x](http://a/SCHEMAJETON0FIN)" for d in dessins] + [
        "[x](javascript:alert(1)) [z](java\tscript:alert(1)) ![i](javascript:1) [d](data:text/html,x)",
        f'[x](http://a "t\\" {hx} x=\\"") ![a" {hx} "](http://a/x.png)', f'# T {{: {hx} }}\n\n<div {hx}>a</div>',
        f'```bash" {hx} x="\nls\n```\n\n~~~html {hx}\n<b {hx}>\n~~~', f'[x](http://a/$" {hx} y="$) $<img src=x onerror=1>$',
        f'<u {hx}>x</u> - [ ] <b {hx}>', f'- [ ] " {hx}']
    vus = []

    class Lecteur(HTMLParser):
        def handle_starttag(self, balise, attributs):
            vus.append(balise)
            assert balise not in ("script", "style", "iframe", "foreignobject", "animate", "set", "image", "form"), note
            for nom, valeur in attributs:
                assert not re.match(r"on|hx-|data-(?!case)", nom), (note, nom)
                assert not re.match(r"javascript:|data:", re.sub(r"\s", "", valeur or "").lower()), (note, nom)
                assert "https://e" not in (valeur or ""), (note, nom)
    for note in notes:
        Lecteur().feed(str(main.rendu_note(note, cochables=True)))
    assert vus.count("svg") >= len(dessins) - 1


@avec_graphviz
def test_dot_garde_son_dessin():
    svg = schemas.dot_en_svg('digraph { a -> b [style=dashed]; subgraph cluster_1 { c } }')
    assert all(x in svg for x in ('class="node"', 'class="edge"', 'class="cluster"', "stroke-dasharray", 'text-anchor="middle"',
                                  'font-family="DejaVu Sans"', "transform="))   # animations.js lit ces classes


def test_bloc_de_code_sans_identifiant_ni_classe_de_l_auteur():
    from claunote import main
    rendu = main.rendu_markdown("```{ .bash #compris .bouton hx-get=/x }\nls\n```")
    assert "compris" not in rendu and "bouton" not in rendu and "hx-get" not in rendu and "ls" in rendu


def test_tout_contenu_rendu_est_hors_de_portee_de_htmx():
    """Deuxième barrière : chaque endroit qui affiche du texte rendu (Markdown, schéma, formules) est dans un hx-disable."""
    from html.parser import HTMLParser
    from pathlib import Path
    contenu = re.compile(r"\{\{(?:[^}]*\|\s*(?:maths|schema)\b|\s*(?:x\.)?(?:rendu|contenu|corrige)\s*(?:\}| if)"
                         r"|\s*transcription\s*\|\s*safe)[^{]*?\}\}")
    vus = 0

    class Lecteur(HTMLParser):
        def __init__(self, nom):
            super().__init__()
            self.nom, self.pile = nom, []

        def handle_starttag(self, balise, attributs):
            if balise not in ("input", "br", "img", "hr", "link", "meta", "option"):
                self.pile.append((balise, "hx-disable" in dict(attributs)))

        def handle_endtag(self, balise):
            for i in range(len(self.pile) - 1, -1, -1):
                if self.pile[i][0] == balise:
                    del self.pile[i:]
                    break

        def handle_data(self, texte):
            nonlocal vus
            if "MARQUE" in texte:
                vus += 1
                assert any(d for _, d in self.pile), f"{self.nom} : contenu rendu sans hx-disable (ligne {self.getpos()[0]})"

    dossier = Path(schemas.__file__).parent / "templates"
    for fichier in sorted(dossier.glob("*.html")):
        if fichier.name in ("pdf.html", "base.html"):        # PDF : sans JavaScript ; base : la page entière
            continue
        source = contenu.sub("MARQUE", fichier.read_text(encoding="utf-8"))
        source = re.sub(r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}", lambda m: "\n" * m.group(0).count("\n"), source, flags=re.S)
        Lecteur(fichier.name).feed(source)
    assert vus >= 20
    article = (dossier / "lire_article.html").read_text(encoding="utf-8")
    assert '<div class="texte-lecture" hx-disable>{{ texte }}' in article
    for nom, zone in (("note.html", 'id="apercu-note"'), ("cartes_hors_ligne.html", 'class="carte flashcard"')):   # remplis en JavaScript
        assert re.search(rf"<div[^>]*{zone}[^>]*hx-disable", (dossier / nom).read_text(encoding="utf-8"))
