"""Collage depuis Word / Google Docs dans une note (HTML → Markdown), import d'un .docx, et leurs routes."""
import io

import pytest
import zipfile

from claunote import collage, lecture, main
from tests.test_notes import FaussesNotes  # noqa: F401
from tests.test_site import DOC, anonyme, client  # noqa: F401  (fixtures du site)
from claunote.pages import notes as pages_notes

# Ce que Word (Windows) met vraiment dans le presse-papiers, en plus court
WORD = """<html xmlns:o="urn:schemas-microsoft-com:office:office"><head><style>p.MsoNormal{margin:0}</style>
<!--[if gte mso 9]><xml><o:OfficeDocumentSettings></o:OfficeDocumentSettings></xml><![endif]--></head><body>
<!--StartFragment--><h1>Les <b>VLAN</b></h1>
<p class=MsoNormal>Un VLAN est un <b><span style='font-size:12pt'>réseau</span></b><b> local</b> <i>virtuel</i>.<o:p>&nbsp;</o:p></p>
<p class=MsoNormal><o:p>&nbsp;</o:p></p>
<p class=MsoListParagraphCxSpFirst style='text-indent:-18.0pt;mso-list:l0 level1 lfo1'><![if !supportLists]><span
style='font-family:Symbol;mso-list:Ignore'>·<span style='font:7.0pt "Times New Roman"'>&nbsp;&nbsp; </span></span><![endif]>Niveau 2</p>
<p class=MsoListParagraphCxSpLast style='margin-left:72pt;mso-list:l0 level2 lfo1'><span style='mso-list:Ignore'>o<span>&nbsp; </span></span>trunk 802.1Q</p>
<p class=MsoListParagraph style='mso-list:l1 level1 lfo2'><span style='mso-list:Ignore'>1.<span>&nbsp; </span></span>Premier</p>
<p class=MsoListParagraph style='mso-list:l1 level1 lfo2'><span style='mso-list:Ignore'>2.<span>&nbsp; </span></span>Second</p>
<table class=MsoTableGrid border=1><tr><td><p><b>Port</b></p></td><td><p><b>Mode</b></p></td></tr>
<tr><td><p>Fa0/1</p></td><td><p>access</p><p>VLAN 10</p></td></tr><tr><td colspan=2>tout | rien</td></tr></table>
<p>Fin avec * étoile et <a href="https://example.org">un lien</a> <a href="javascript:alert(1)">piège</a></p>
<!--EndFragment--></body></html>"""


def test_word_titres_gras_listes_tableau():
    md = collage.html_en_markdown(WORD)
    assert md.startswith("# Les VLAN\n\n") or md.startswith("# Les **VLAN**\n\n")
    assert "Un VLAN est un **réseau local** _virtuel_." in md
    assert "- Niveau 2\n    - trunk 802.1Q" in md                 # sous-liste Word au bon niveau
    assert "1. Premier\n2. Second" in md                         # puces dessinées par Word retirées
    assert "·" not in md and "OfficeDocumentSettings" not in md and "p.MsoNormal" not in md
    assert "| Port " in md and "**Port**" not in md               # en-têtes : déjà en gras
    assert "| access <br> VLAN 10 |" in md                        # deux paragraphes dans une case
    assert "tout \\| rien" in md                                  # | du texte échappé
    assert "\\* étoile" in md and "[un lien](https://example.org)" in md
    assert "javascript" not in md and "[un lien](https://example.org) piège" in md


def test_word_paragraphes_numerotes_un_par_un():
    html = "".join(f"<p style='mso-list:l3 level1 lfo4'><span style='mso-list:Ignore'>1.</span> {x}</p>" for x in "abc")
    assert collage.html_en_markdown(html) == "1. a\n2. b\n3. c"


def test_google_docs_n_est_pas_tout_en_gras():
    gdocs = ('<meta charset="utf-8"><b style="font-weight:normal;" id="docs-internal-guid-1"><p dir="ltr">'
             '<span style="font-weight:400">Texte </span><span style="font-weight:700">gras</span>'
             '<span style="font-style:italic">penché</span></p>'
             '<ul><li><p><span>un</span></p></li><ul><li><p>sous</p></li></ul><li>deux</li></ul></b>')
    assert collage.html_en_markdown(gdocs) == "Texte **gras**_penché_\n\n- un\n    - sous\n- deux"


def test_listes_html_tableau_irregulier_et_code():
    html = ("<ol start='3'><li>trois<ul><li>détail</li></ul></li><li>quatre</li></ol>"
            "<table><tr><th>A</th><th>B</th><th>C</th></tr><tr><td rowspan=2>x</td><td>y</td></tr><tr><td>z</td></tr></table>"
            "<pre>show vlan\n  brief</pre><p><code>ping</code> <span style='font-family:Consolas'>ipconfig</span></p>")
    md = collage.html_en_markdown(html)
    assert "3. trois\n    - détail\n4. quatre" in md
    lignes = [l for l in md.split("\n") if l.startswith("|")]
    assert len(lignes) == 4 and all(l.count("|") == 4 for l in lignes)   # cases manquantes complétées
    assert "```\nshow vlan\n  brief\n```" in md
    assert "`ping ipconfig`" in md                               # police Consolas = code aussi


def test_rien_de_dangereux_et_vide():
    assert collage.html_en_markdown("") == ""
    assert collage.html_en_markdown("<script>alert(1)</script><style>p{}</style><img src=x onerror=y>") == ""
    md = collage.html_en_markdown("<p>#1 priorité</p><p>&lt;b&gt;pas du HTML&lt;/b&gt;</p>")
    assert md.startswith("\\#1 priorité") and "<b>pas du HTML</b>" in md   # texte, neutralisé au rendu


def test_rendu_d_une_case_sur_deux_lignes():
    rendu = main.rendu_markdown("| a | b |\n| - | - |\n| x <br> y | `<br>` |")
    assert "x <br> y" in rendu and "<code>&lt;br&gt;</code>" in rendu   # code affiché tel quel
    assert "<script" not in main.rendu_markdown("<script> <br onload=x>")


def test_ecrire_tableau_aligne():
    assert collage.ecrire_tableau([["Port", "Mode"], ["Fa0/1"]]) == (
        "| Port  | Mode |\n| ----- | ---- |\n| Fa0/1 |      |")


def _docx(corps: str) -> bytes:
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{corps}</w:body></w:document>")
    return b.getvalue()


DOCX = _docx(
    '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Routage</w:t></w:r></w:p>'
    '<w:p><w:r><w:t xml:space="preserve">Le </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>routeur</w:t></w:r>'
    '<w:r><w:t xml:space="preserve"> relie les réseaux.</w:t></w:r></w:p>'
    '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>statique</w:t></w:r></w:p>'
    '<w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>ip route</w:t></w:r></w:p>'
    '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Réseau</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Passerelle</w:t></w:r></w:p></w:tc></w:tr>'
    '<w:tr><w:tc><w:p><w:r><w:t>10.0.0.0/8</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>192.168.1.1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')


def test_docx_sans_docling(tmp_path, monkeypatch):
    monkeypatch.setattr(lecture, "office", lambda chemin, **k: None)
    f = tmp_path / "cours.docx"
    f.write_bytes(DOCX)
    md = collage.docx_en_markdown(f)
    assert md.startswith("# Routage\n\nLe **routeur** relie les réseaux.")
    assert "- statique\n    - ip route" in md
    assert "| Réseau     | Passerelle  |" in md and "| 10.0.0.0/8 | 192.168.1.1 |" in md


def test_docx_avec_docling(tmp_path, monkeypatch):
    monkeypatch.setattr(lecture, "office", lambda chemin, **k: "# Titre\n\n<!-- image -->\n\n\n\nTexte")
    f = tmp_path / "x.docx"
    f.write_bytes(DOCX)
    assert collage.docx_en_markdown(f) == "# Titre\n\nTexte"


def test_routes_coller_et_importer(client, monkeypatch):
    FaussesNotes().installer(monkeypatch)
    monkeypatch.setattr(lecture, "office", lambda chemin, **k: None)
    r = client.post("/notes/coller", data={"html": "<h2>Titre</h2><ul><li><b>un</b></li></ul>"})
    assert r.status_code == 200 and r.json() == {"markdown": "## Titre\n\n- **un**"}
    r = client.post("/notes/importer", files={"fichier": ("Mon cours.docx", DOCX)})
    assert r.status_code == 200 and r.json()["titre"] == "Mon cours" and "# Routage" in r.json()["markdown"]
    r = client.post("/notes/importer", files={"fichier": ("vieux.doc", b"x")})
    assert r.status_code == 400 and ".docx" in r.json()["detail"]
    r = client.post("/notes/importer", files={"fichier": ("faux.docx", b"pas un zip")})
    assert r.status_code == 400 and "Word" in r.json()["detail"]


def test_editeur_a_les_outils(client, monkeypatch):
    FaussesNotes().installer(monkeypatch)
    monkeypatch.setattr(pages_notes, "_matieres_note", lambda: [])
    r = client.get("/notes/nouvelle")
    assert r.status_code == 200
    for x in ('id="bouton-tableau"', 'id="bouton-word"', 'id="editeur-tableau"', "/notes/coller", "/notes/importer"):
        assert x in r.text


# --- Collages et fichiers piégés (audit sécurité 2026-11-30) ---------------------------------------------

def test_collage_tres_imbrique_ne_plante_pas():
    """« <b> » × 100 000 : plus de RecursionError ni de fermetures qui parcourent une pile géante."""
    import time
    debut = time.monotonic()
    md = collage.html_en_markdown("<div>" * 100_000 + "texte gardé" + "</div>" * 100_000)
    assert "texte gardé" in md
    md = collage.html_en_markdown("<b>" * 100_000 + "x" + "</i>" * 100_000)
    assert "x" in md
    assert time.monotonic() - debut < 20


def test_collage_ne_garde_ni_script_ni_lien_javascript():
    md = collage.html_en_markdown('<a href="javascript:alert(1)">lien</a><script>alert(2)</script>'
                                  '<img src=x onerror=alert(3)><p>texte</p>')
    assert "alert(2)" not in md and "onerror" not in md and "<" not in md


def test_docx_bombe_zip_refusee(tmp_path):
    import zipfile
    chemin = tmp_path / "bombe.docx"
    with zipfile.ZipFile(chemin, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        with z.open("word/document.xml", "w", force_zip64=True) as f:
            morceau = b"\0" * (1 << 20)
            for _ in range(collage.XML_MAX // len(morceau) + 2):
                f.write(morceau)
    assert chemin.stat().st_size < 2_000_000
    with pytest.raises(ValueError, match="décompressé"):
        collage.docx_en_markdown(chemin)


# --- Liste numérotée coupée par un tableau, soulignement (demande d'Anto 2026-12-11) -------------------

def test_word_liste_coupee_par_un_tableau_garde_ses_numeros():
    """Capture d'Anto : « 7. Tableau », le tableau, puis la liste repartait à 1 au lieu de 8."""
    li = "<p style='mso-list:l0 level1 lfo1'><span style='mso-list:Ignore'>{n}.<span>&nbsp; </span></span>{t}</p>"
    html = (li.format(n=6, t="Limites") + li.format(n=7, t="Tableau")
            + "<table><tr><td>Fonction</td><td>Apport</td></tr><tr><td>Collecter</td><td>vols</td></tr></table>"
            + li.format(n=8, t="Processus") + li.format(n=9, t="Standardisation"))
    md = collage.html_en_markdown(html)
    assert "6. Limites\n7. Tableau\n\n| Fonction" in md
    assert md.endswith("| Collecter | vols   |\n\n8. Processus\n9. Standardisation")
    rendu = main.rendu_markdown(md)
    assert '<ol start="6">' in rendu and '<ol start="8">' in rendu


def test_html_li_value_et_numeros_rendus():
    assert collage.html_en_markdown("<ol><li value='8'>huit</li><li>neuf</li></ol>") == "8. huit\n9. neuf"
    rendu = main.rendu_markdown("1. a\n2. b\n\n| x | y |\n|---|---|\n| 1 | 2 |\n\n3. c\n4. d")
    assert rendu.count("<ol") == 2 and '<ol start="3">' in rendu and "<ol>" in rendu   # une liste qui part de 1 : sans start


def test_soulignement_word_google_docs_et_html():
    word = ("<p class=MsoNormal>Le <u>pare-feu</u> et <span style='text-decoration:underline;text-underline:single'>"
            "le <b>routeur</b></span> <span style='text-underline:none'>rien</span></p>")
    assert collage.html_en_markdown(word) == "Le <u>pare-feu</u> et <u>le **routeur**</u> rien"
    gdocs = ('<b style="font-weight:normal;" id="docs-internal-guid-1"><p dir="ltr">'
             '<span style="text-decoration:underline;text-decoration-skip-ink:none">Titre souligné</span> '
             '<a href="https://ex.org"><span style="text-decoration:underline">lien</span></a></p></b>')
    assert collage.html_en_markdown(gdocs) == "<u>Titre souligné</u> [lien](https://ex.org)"   # lien : déjà souligné


def test_rendu_souligne_indice_exposant_et_pieges():
    rendu = main.rendu_markdown("Le <u>**VLAN**</u> H<sub>2</sub>O m<sup>2</sup> <U>maj</U>")
    assert "<u><strong>VLAN</strong></u>" in rendu and "H<sub>2</sub>O" in rendu and "m<sup>2</sup>" in rendu
    assert "<u>maj</u>" in rendu
    # Mal imbriqué, attribut, autre balise, code : laissés écrits tels quels
    rendu = main.rendu_markdown('<u>a **b</u> c** <u onclick="x">y</u> <b>z</b> `<u>code</u>`\n\n<u>début\n\nfin</u>')
    assert "<u>" not in rendu and "onclick" not in rendu.replace("&lt;u onclick", "") and "<b>" not in rendu
    assert "&lt;u&gt;a" in rendu and "<code>&lt;u&gt;code&lt;/u&gt;</code>" in rendu


def test_pdf_garde_souligne_et_numeros():
    from claunote import pdf
    rendu = str(pdf.md("7. sept\n\n| a | b |\n|---|---|\n| c | d |\n\n8. huit <u>clé</u>"))
    assert '<ol start="8">' in rendu and "<u>clé</u>" in rendu


NUMEROTATION = ('<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/></w:lvl>'
                '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/></w:lvl></w:abstractNum>'
                '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
                '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>'
                '</w:numbering>')
STYLES = ('<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
          '<w:style w:styleId="ListNumber"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style></w:styles>')


def _num(texte: str, num: int = 1, niveau: int = 0) -> str:
    return (f'<w:p><w:pPr><w:numPr><w:ilvl w:val="{niveau}"/><w:numId w:val="{num}"/></w:numPr></w:pPr>'
            f'<w:r><w:t>{texte}</w:t></w:r></w:p>')


def test_docx_sans_docling_numeros_apres_tableau_puces_et_souligne(tmp_path, monkeypatch):
    monkeypatch.setattr(lecture, "office", lambda chemin, **k: None)
    corps = (_num("un") + _num("détail", niveau=1) + '<w:p><w:pPr><w:pStyle w:val="ListNumber"/></w:pPr><w:r><w:t>deux</w:t></w:r></w:p>'
             + '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
             + _num("trois") + _num("puce", num=2)
             + '<w:p><w:r><w:t xml:space="preserve">Mot </w:t></w:r><w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t>clé</w:t></w:r>'
             + '<w:r><w:rPr><w:u w:val="none"/></w:rPr><w:t xml:space="preserve"> fin</w:t></w:r></w:p>')
    b = io.BytesIO()
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{corps}</w:body></w:document>")
        z.writestr("word/numbering.xml", NUMEROTATION)
        z.writestr("word/styles.xml", STYLES)
    f = tmp_path / "td.docx"
    f.write_bytes(b.getvalue())
    md = collage.docx_en_markdown(f)
    assert md.startswith("1. un\n    1. détail\n2. deux\n\n| A   | B   |")
    assert "\n\n3. trois\n\n- puce\n\nMot <u>clé</u> fin" in md


def test_docx_docling_demande_les_balises(tmp_path, monkeypatch):
    vu = {}
    monkeypatch.setattr(lecture, "office", lambda chemin, **k: vu.update(k) or "Texte <u>souligné</u>")
    f = tmp_path / "x.docx"
    f.write_bytes(DOCX)
    assert collage.docx_en_markdown(f) == "Texte <u>souligné</u>" and vu == {"balises_html": True}


def test_editeur_bouton_souligne(client, monkeypatch):
    FaussesNotes().installer(monkeypatch)
    monkeypatch.setattr(pages_notes, "_matieres_note", lambda: [])
    r = client.get("/notes/nouvelle")
    assert 'data-md="souligne"' in r.text and 'souligne: ["<u>", "</u>"' in r.text and 'u: "souligne"' in r.text


def test_puce_avec_du_texte_apres_sa_sous_liste():
    md = collage.html_en_markdown("<ul><li>avant<ul><li>sous</li></ul>après</li><li>suivant</li></ul>")
    assert md == "- avant\n    - sous\n\n    après\n\n- suivant"
    rendu = str(main.rendu_note(md))
    assert "<p>après</p>" in rendu and rendu.count("<ul>") == 2 and "suivant</p>\n</li>" in rendu


def test_code_dans_une_puce_garde_ses_lignes():
    md = collage.html_en_markdown("<ol><li>cmd<pre>ligne1\n  ligne2</pre>puis</li><li>fin</li></ol>")
    rendu = str(main.rendu_note(md))
    assert "<pre><code>ligne1\n  ligne2\n</code></pre>" in rendu and "<p>puis</p>" in rendu and "`" not in md
    assert rendu.count("<li>") == 2


@pytest.mark.parametrize("piege", ["<!--", "<![if", "<!-- StartFragment -->", "<!-- EndFragment", "<!--x-->"])
def test_collage_piege_ne_fige_pas_le_site(piege):
    import time
    debut = time.monotonic()
    collage.html_en_markdown(piege * (160_000 // len(piege)))
    assert time.monotonic() - debut < 5   # « <!-- » : 45 s avant la correction


@pytest.mark.parametrize("piege", ["<", "<li>a</li>", "<p style='mso-list:l0 level1'>1. a</p>"])
def test_long_collage_reste_rapide(piege):
    import time
    debut = time.monotonic()
    collage.html_en_markdown(piege * (1_000_000 // len(piege)))
    assert time.monotonic() - debut < 10   # « < » : 20 s à 800 Ko, « <li> » : 17 s à 240 Ko avant la correction


def test_signe_inferieur_dans_un_texte():
    assert collage.html_en_markdown("<p>a < b et c <= d <b>x</b> <3</p>").replace("\\", "") == "a < b et c <= d **x** <3"


def test_commentaires_et_fragment_retires():
    h = "entête<!--StartFragment--><p>a<!-- b > c -->d</p><![if !x]>e<![endif]><!--EndFragment-->pied"
    assert collage.html_en_markdown(h) == "ad\n\ne"
    assert collage.html_en_markdown("<p>a</p><!-- jamais fermé").startswith("a")
