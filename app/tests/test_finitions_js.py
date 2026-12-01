"""static/finitions.js : les effets ne doivent jamais laisser la page dans un état bloqué si l'animation est coupée."""
from pathlib import Path

JS = (Path(__file__).parent.parent / "claunote" / "static" / "finitions.js").read_text()


def test_voile_du_changement_de_theme_toujours_retire():
    bloc = JS.split("function revelerTheme")[1].split("// ── 11.")[0]
    assert "setTimeout(() => voile.remove()" in bloc


def test_menu_se_referme_meme_si_l_animation_est_coupee():
    bloc = JS.split("window.fermerMenu")[1].split("document.addEventListener")[0]
    assert "setTimeout(fin" in bloc and "if (fini) return" in bloc
