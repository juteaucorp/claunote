"""Scripts du navigateur : un texte venu d'un compte (titre de note, de fiche…) n'y redevient jamais du HTML."""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "claunote" / "static"


def test_titre_vigie_reecrit_en_texte_pas_en_html():
    """Le décodage Vigie réécrit les morceaux de texte (node.data) : passer par innerHTML exécutait un titre
    de note « <img onerror=…> »."""
    js = (STATIC / "animations.js").read_text()
    decoder = js[js.index("function decoder("):js.index("// ── 12.")]
    assert "innerHTML" not in decoder and "n.data = " in decoder


def test_finitions_sans_html_et_coupees_si_moins_d_animations():
    """Micro-animations (static/finitions.js) : jamais de innerHTML, et rien si l'appareil demande moins d'animations."""
    js = (STATIC / "finitions.js").read_text()
    assert "innerHTML" not in js
    assert "prefers-reduced-motion: reduce" in js


def test_aucun_marqueur_de_conflit_git():
    """Un « <<<<<<< » oublié après une fusion casse tout le script (plus aucune animation)."""
    racine = Path(__file__).resolve().parents[1] / "claunote"
    fautifs = [str(f) for f in racine.rglob("*") if f.suffix in (".js", ".html", ".py", ".css") and "vendor" not in f.parts
               and any(l.startswith(("<<<<<<< ", ">>>>>>> ")) for l in f.read_text(errors="ignore").splitlines())]
    assert fautifs == []


def test_haptique_seulement_au_vrai_toucher():
    """Retours haptiques (static/haptique.js) : jamais de HTML injecté, seulement les touchers réels, rien sur PC."""
    js = (STATIC / "haptique.js").read_text()
    assert "innerHTML" not in js
    assert "e.isTrusted" in js and "pointer: coarse" in js
    assert "interrupteur.checked = interrupteur.defaultChecked" in js   # le rafraîchissement invisible n'est pas bloqué
