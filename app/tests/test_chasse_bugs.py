"""Chasse aux bugs après #166-#174 : cases à cocher dans une citation, cases du PDF d'une note, formules des
extraits, « Aussi chez » sans site répété, note enregistrée avant Dupliquer."""
import re
from pathlib import Path

from claunote import notes

TEMPLATES = Path(__file__).resolve().parent.parent / "claunote" / "templates"

NOTE = ("- [ ] a\n- [x] b\n> - [ ] dans une citation\n- [ ] après\n\n```\n- [ ] dans du code\n```\n- [ ] dernière\n")


def test_rang_des_cases_identique_entre_apercu_et_texte():
    from claunote import main
    rendu = str(main.rendu_note(NOTE, cochables=True))
    rangs = [int(r) for r in re.findall(r'data-case="(\d+)"', rendu)]
    assert rangs == [0, 1, 2, 3, 4]   # la case de la citation est une vraie case de l'aperçu
    # La case n° 2 de l'aperçu (dans la citation) est bien celle cochée dans le texte, et la dernière marche
    assert "> - [x] dans une citation" in notes.cocher(NOTE, 2, True)
    assert notes.cocher(NOTE, 4, True).rstrip().endswith("- [x] dernière")
    assert "- [ ] dans du code" in notes.cocher(NOTE, 4, True)   # jamais dans un bloc de code


def test_js_compte_aussi_les_cases_des_citations():
    js = (TEMPLATES / "note.html").read_text()
    assert "(?:>[ \\t]?)*" in js   # même règle que notes.CASE_SOURCE côté serveur


def test_pdf_d_une_note_montre_des_cases_pas_des_crochets():
    t = notes.cases_en_symboles(NOTE)
    assert "- ☐ a" in t and "- ☑ b" in t and "> - ☐ dans une citation" in t and "- ☐ dernière" in t
    assert "- [ ] dans du code" in t   # le code reste tel quel


def test_extrait_garde_les_formules():
    assert notes.extrait("La suite $u_n$ et **gras** _italique_") == "La suite $u_n$ et gras italique"


def test_aussi_chez_un_site_une_seule_fois():
    from claunote import main
    tpl = (TEMPLATES / "actualites.html").read_text()
    expr = re.search(r"\{% set autres = (.*?) %\}", tpl).group(1)
    a = {"source": "Numerama", "aussi": [{"source": "Numerama"}, {"source": "01net"}, {"source": "01net"},
                                         {"source": "Clubic"}]}
    rendu = main.templates.env.from_string("{{ (" + expr + ")|map(attribute='source')|join(',') }}").render(a=a)
    assert rendu == "01net,Clubic"


def test_actions_de_la_note_attendent_l_enregistrement():
    js = (TEMPLATES / "note.html").read_text()
    bloc = js[js.index('document.addEventListener("submit", async'):]
    assert "await enregistrer()" in bloc[:600] and "f.submit()" in bloc[:600]
