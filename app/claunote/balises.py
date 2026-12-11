"""Les quelques balises HTML permises dans le Markdown des notes, fiches et PDF.

Tout le HTML brut est neutralisé avant le rendu (« < » → « &lt; »). Ces balises-ci, sans attribut, sont
ensuite remises, parce que Markdown n'a pas d'équivalent et que Word, Google Docs ou Docling les produisent :

    <br>                  retour à la ligne dans une case de tableau
    <u>souligné</u>       soulignement (Word, Google Docs, bouton « S » de l'éditeur)
    <sub>2</sub> <sup>2</sup>   indice, exposant (H₂O, m²) gardés par l'import Word

Une paire n'est remise que si elle s'ouvre et se ferme dans le même paragraphe, sans couper une autre
balise (« <u>a **b</u> c** » reste écrit tel quel) : jamais de HTML mal imbriqué dans la page.
"""
import re

from markdown.extensions import Extension


class VraisNumeros(Extension):
    """Liste numérotée : « 8. » commence à 8 (<ol start="8">). Python-Markdown repart à 1 par défaut : une liste
    coupée par un tableau (« 7. Tableau », le tableau, puis « 8. … ») reprenait à 1."""

    def extendMarkdown(self, md):
        md.parser.blockprocessors["olist"].LAZY_OL = False


OPTIONS_MARKDOWN = {"extensions": ["tables", "fenced_code", VraisNumeros()]}

RE_SAUT = re.compile(r"&lt;br\s*/?&gt;", re.I)
RE_PAIRE = re.compile(r"&lt;(u|sub|sup)&gt;((?:(?!&lt;/?(?:u|sub|sup)&gt;).)*?)&lt;/\1&gt;", re.I | re.S)
RE_BALISE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>")
EN_LIGNE = {"strong", "em", "code", "a", "u", "sub", "sup", "span", "del", "s", "br", "img"}
VIDES = {"br", "img"}


def _equilibre(dedans: str) -> bool:
    """Les balises entre <u> et </u> : en ligne seulement, et chacune fermée à l'intérieur."""
    pile = []
    for m in RE_BALISE.finditer(dedans):
        fermante, nom, auto = m.group(1), m.group(2).lower(), m.group(3)
        if nom not in EN_LIGNE:
            return False
        if nom in VIDES or auto:
            continue
        if not fermante:
            pile.append(nom)
        elif not pile or pile.pop() != nom:
            return False
    return not pile


def restaurer(rendu: str) -> str:
    """HTML sorti de Markdown → les balises permises redeviennent de vraies balises."""
    rendu = RE_SAUT.sub("<br>", rendu)

    def paire(m):
        if not _equilibre(m.group(2)):
            return m.group(0)
        nom = m.group(1).lower()
        return f"<{nom}>{m.group(2)}</{nom}>"
    for _ in range(8):   # imbriquées (« <u>H<sub>2</sub>O</u> ») : l'intérieur d'abord, puis l'extérieur
        neuf = RE_PAIRE.sub(paire, rendu)
        if neuf == rendu:
            break
        rendu = neuf
    return rendu
