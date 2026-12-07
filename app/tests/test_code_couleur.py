"""Commandes en couleur (Pygments) : site et PDF, Cisco IOS maison, jamais de HTML injecté."""
from pathlib import Path

from claunote import code_couleur, main, pdf

MD = """```cisco
Switch(config-if)# switchport access vlan 10
! accès
R1(config)# interface Gi0/1
R1(config-if)# ip address 192.168.1.1 255.255.255.0
```

```bash
echo "<script>alert(1)</script>" && [ 1 < 2 ]
```

```langage-inconnu
<b>tel quel</b>
```"""


def test_site_colore_et_echappe():
    r = main.rendu_markdown(MD)
    assert '<pre class="code-hl"><code class="language-cisco">' in r
    assert '<span class="gp">Switch(config-if)#</span>' in r and '<span class="k">vlan</span>' in r
    assert '<span class="nv">Gi0/1</span>' in r and '<span class="m">192.168.1.1</span>' in r
    assert '<span class="c1">! accès</span>' in r
    assert "<script>" not in r and "&lt;script&gt;" in r and "&amp;&amp;" in r
    assert '<pre><code class="language-langage-inconnu">&lt;b&gt;tel quel&lt;/b&gt;' in r


def test_pdf_colore_aussi():
    r = str(pdf.md(MD))
    assert '<pre class="code-hl"><code class="language-bash">' in r and "<script>" not in r
    assert ".code-hl .k" in str(pdf._env.globals["code_css"])


def test_code_css_a_jour():
    fichier = Path(code_couleur.__file__).parent / "static" / "code.css"
    assert fichier.read_text() == code_couleur.css(), "relancer : python -m claunote.code_couleur > claunote/static/code.css"


def test_sans_langage_ou_trop_long_inchange():
    brut = '<pre><code>ls</code></pre><pre><code class="language-bash">' + "x" * 70_000 + "</code></pre>"
    assert code_couleur.colorer(brut) == brut
