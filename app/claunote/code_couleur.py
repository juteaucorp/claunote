"""Commandes et configurations en couleur dans les fiches, notes, cours et PDF (Pygments, côté serveur).

    ```bash / ```powershell / ```cisco …  ──► Markdown ──► <pre><code class="language-bash">…</code></pre>
                                                                  │  colorer()
                                                                  ▼
                                   <pre class="code-hl"><code class="language-bash"><span class="k">…</span>…</code></pre>

Aucun JavaScript : le même HTML sert au site et aux PDF (WeasyPrint). Un bloc sans langage ou d'un langage
inconnu reste tel quel. Pygments n'a pas de Cisco IOS : petit analyseur maison (CiscoIos), pour le BTS SISR.
Couleurs : static/code.css, régénéré par `python -m claunote.code_couleur > claunote/static/code.css`.
"""
import html
import re

from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexer import RegexLexer, bygroups
from pygments.lexers import get_lexer_by_name
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, String, Text, Whitespace
from pygments.util import ClassNotFound

RE_BLOC = re.compile(r'<pre><code class="language-([\w+#.-]{1,30})">(.*?)</code></pre>', re.S)
TAILLE_MAX = 60_000   # bloc plus long : laissé sans couleur (une fiche n'a pas de script de 60 Ko)


class CiscoIos(RegexLexer):
    """Commandes Cisco IOS (routeurs, commutateurs) : invites, mots-clés, interfaces, adresses, commentaires « ! »."""
    name = "Cisco IOS"
    aliases = ["cisco", "ios", "cisco-ios", "ciscoios", "packet-tracer"]
    COMMANDES = (
        "access-list", "address", "aaa", "banner", "channel-group", "clock", "configure", "copy", "crypto",
        "default-router", "description", "dns-server", "do", "duplex", "enable", "encapsulation", "end", "exit",
        "hostname", "interface", "ip", "ipv6", "line", "login", "logging", "mode", "nat", "native", "network",
        "no", "ntp", "ospf", "passive-interface", "password", "ping", "range", "reload", "rip", "route",
        "router", "router-id", "secret", "service", "show", "shutdown", "snmp-server", "spanning-tree", "speed",
        "ssh", "standby", "switchport", "terminal", "traceroute", "transport", "trunk", "username", "version",
        "vlan", "vtp", "write", "access", "allowed", "helper-address", "dhcp", "pool", "excluded-address",
        "running-config", "startup-config", "permit", "deny", "any", "host", "eq", "inside", "outside",
        "overload", "area", "default-gateway", "domain-name", "key", "generate", "rsa", "modulus", "vty",
        "console", "input", "output", "brief", "priority", "preempt", "portfast", "bpduguard",
    )
    tokens = {
        "root": [
            (r"^\s*!.*$", Comment.Single),
            (r"^([\w.-]+(?:\([\w-]+\))?[#>])(\s*)", bygroups(Generic.Prompt, Whitespace)),
            (r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b", Number),
            (r"\b(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}\b", Number.Hex),                        # adresse MAC
            # Interfaces : « Gi0/1 », « GigabitEthernet 0/1.10 », « Vlan10 » (mais « vlan 10 » = mot-clé + numéro)
            (r"(?i)\b(?:(?:Gigabit|Fast|TenGigabit)?Ethernet|Gi|Fa|Te|Se|Serial)\s?\d+(?:/\d+)+(?:\.\d+)?\b",
             Name.Variable),
            (r"(?i)\b(?:Vlan|Loopback|Lo|Port-channel|Po|Tunnel)\d+(?:\.\d+)?\b", Name.Variable),
            (r"\b(?:%s)\b" % "|".join(re.escape(c) for c in COMMANDES), Keyword),
            (r'"[^"]*"', String),
            (r"\b\d+\b", Number.Integer),
            (r"[|<>]", Operator),
            (r"\s+", Whitespace),
            (r"\S", Text),
        ],
    }


def _lexer(langage: str):
    langage = langage.lower()
    if langage in CiscoIos.aliases:
        return CiscoIos()
    try:
        return get_lexer_by_name(langage)
    except ClassNotFound:
        return None


_FORMAT = HtmlFormatter(nowrap=True)


def colorer(rendu: str) -> str:
    """Les blocs de code d'un HTML déjà produit par Markdown, colorés selon leur langage (```bash…)."""
    def remplacer(m):
        langage, contenu = m.group(1), m.group(2)
        lexer = _lexer(langage)
        if lexer is None or len(contenu) > TAILLE_MAX:
            return m.group(0)
        code = highlight(html.unescape(contenu), lexer, _FORMAT).rstrip("\n")   # Pygments rééchappe < > & "
        return f'<pre class="code-hl"><code class="language-{html.escape(langage)}">{code}</code></pre>'
    if "<pre><code class=\"language-" not in rendu:
        return rendu
    return RE_BLOC.sub(remplacer, rendu)


def _regles(style: str) -> str:
    defs = HtmlFormatter(style=style, nobackground=True).get_style_defs(".code-hl")
    return re.sub(r"\s*/\*.*?\*/", "", defs)   # sans les commentaires « /* Keyword */ » : fichier deux fois plus léger


def css() -> str:
    """Couleurs clair (Pygments « default ») et sombre (« github-dark »), sans fond : le bloc garde celui du site."""
    clair, sombre = _regles("default"), _regles("github-dark")
    sombre_regles = "\n".join(l for l in sombre.splitlines() if l.startswith(".code-hl ."))
    def sous(prefixe):
        return "\n".join(prefixe + " " + l for l in sombre_regles.splitlines())
    lignes_clair = "\n".join(l for l in clair.splitlines() if l.startswith(".code-hl ."))
    return ("/* Généré par `python -m claunote.code_couleur` (Pygments) : ne pas modifier à la main */\n"
            + lignes_clair + "\n@media (prefers-color-scheme: dark) {\n"
            + sous(':root:not([data-theme="clair"])') + "\n}\n" + sous(':root[data-theme="sombre"]') + "\n")


if __name__ == "__main__":
    print(css(), end="")
