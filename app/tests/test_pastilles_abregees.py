"""Pastilles des onglets : 1281 → « 1,2k » (arrondi vers le bas), même règle en Python et en JS, nombre exact en title."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from claunote import nombres

RACINE = Path(__file__).parent.parent / "claunote"
CAS = {0: "0", 7: "7", 999: "999", 1000: "1k", 1049: "1k", 1099: "1k", 1100: "1,1k", 1281: "1,2k", 1999: "1,9k",
       12345: "12,3k", 99999: "99,9k", 999999: "999,9k", 1000000: "1M", 1234567: "1,2M", -1281: "-1,2k"}


@pytest.mark.parametrize("n,attendu", CAS.items())
def test_abrege_fr(n, attendu):
    assert nombres.abrege(n) == attendu


def test_abrege_anglais_avec_un_point():
    assert nombres.abrege(1281, "en") == "1.2k" and nombres.abrege(1281, "en-GB") == "1.2k"
    assert nombres.abrege(1000, "en") == "1k"


def test_pastille_garde_le_nombre_exact():
    html = str(nombres.pastille(1281))
    assert '>1,2k</span>' in html and 'data-n="1281"' in html
    assert 'title="1 281"' in html and 'aria-label="1 281"' in html
    assert str(nombres.pastille(939, "compteur")) == '<span class="compteur">939</span>'
    assert ">pause<" in str(nombres.pastille("pause"))      # onglet Analyses en pause : tel quel


def test_js_meme_regle_que_python():
    node = shutil.which("node")
    if not node:
        pytest.skip("node absent")
    base = (RACINE / "templates" / "base.html").read_text()
    fonction = base.split("window.abregeNombre = ")[1].split("};")[0] + "}"
    script = (f"const f = {fonction};\nconst cas = {json.dumps(list(CAS))};\n"
              "console.log(JSON.stringify([cas.map((n) => f(n, 'fr')), f(1281, 'en')]));")
    sortie = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
    assert sortie == [list(CAS.values()), "1.2k"]


def test_toutes_les_pastilles_d_onglets_passent_par_pastille():
    for nom in ("base.html", "_onglets.html", "reglages.html"):
        t = (RACINE / "templates" / nom).read_text()
        assert '<span class="badge">{{' not in t and '<span class="compteur">{{' not in t, nom
    base = (RACINE / "templates" / "base.html").read_text()
    for x in ("actus", "nb_cours, 'compteur'", "cartes_dues", "evals", "plus_n", "a_regler"):
        assert f"pastille({x})" in base, x


def test_animation_compare_les_vrais_nombres():
    js = (RACINE / "static" / "animations.js").read_text()
    assert "b.dataset.n" in js and "exact >= ancienExact" in js
