"""Schémas dessinés par l'IA dans les fiches, épreuves, quiz et réponses du chat.

L'IA écrit un bloc de code dans son Markdown ; le serveur en fait une image SVG, la même sur le site et
dans le PDF (WeasyPrint n'exécute pas de JavaScript : tout est dessiné ici, rien dans le navigateur).

    ```dot Légende             Graphviz place les boîtes et les flèches tout seul
    digraph { A -> B }   ──►   (organigramme, réseau, arbre, cycle, étapes, états, MCD…)
    ```
                                                            ┌─► site : <figure class="schema"><svg>…
    ```svg Légende             dessin libre, nettoyé   ─────┤
    <svg viewBox=…>…</svg>     (courbe, circuit, frise,     └─► PDF  : le même <svg>
    ```                        géométrie, échange de trames…)

Un schéma illisible (code faux) est retiré du support à la génération (nettoyer) : jamais de code brut
à la place d'un dessin.
"""
import functools
import hashlib
import html
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

from markupsafe import Markup

LANGAGES = {"dot": "dot", "graphviz": "dot", "svg": "svg"}
# Bloc ```dot|svg Légende … ``` ou <svg>…</svg> écrit directement
# Un autre bloc de code (```html, ```python…) est reconnu pour être laissé tel quel : un <svg> d'exemple dans le
# code d'un TP web n'est ni dessiné à sa place, ni retiré du code s'il est incomplet
MOTIF = re.compile(r"^[ \t]*```[ \t]*(?P<langage>dot|graphviz|svg)\b[ \t]*(?P<legende>[^\n]*)\n(?P<code>.*?)^[ \t]*```[ \t]*$"
                   r"|^[ \t]*```(?P<autre>[^\n]*)\n.*?^[ \t]*```[ \t]*$"
                   r"|(?P<nu><svg\b[^>]*>.*?</svg>)", re.M | re.S | re.I)
JETON = "SCHEMAJETON{}FIN"
RE_JETON = re.compile(r"(?:<p>\s*)?SCHEMAJETON(\d+)FIN(?:\s*</p>)?")
TAILLE_MAX = 60_000  # caractères d'un schéma : au-delà, ce n'est plus un schéma
LISIBLE = 540        # largeur en dessous de laquelle un schéma large n'est plus rétréci
LARGEUR_MAX = 760    # pixels sur le site ; le PDF le ramène à la largeur de la page

SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG)
ET.register_namespace("xlink", XLINK)
# Dessin seulement : pas de script, de style global, d'image externe, de lien ni de HTML embarqué
BALISES = {"svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
           "text", "tspan", "marker", "lineargradient", "radialgradient", "stop", "clippath", "use", "symbol",
           "pattern"}
# Attributs de dessin seulement : tout autre nom est retiré (hx-…, data-hx-…, on…). HTMX exécute les siens dès que la
# page s'ouvre : un schéma piégé dans une note publique agissait au nom de la personne qui la lisait.
ATTRIBUTS = set("""
    alignment-baseline baseline-shift clip-path clip-rule clippathunits color color-interpolation cx cy d direction
    display dominant-baseline dx dy fill fill-opacity fill-rule font font-family font-size font-stretch font-style font-variant
    font-weight fr fx fy gradienttransform gradientunits height href id lengthadjust letter-spacing marker-end marker-mid
    marker-start markerheight markerunits markerwidth offset opacity orient overflow paint-order pathlength
    patterncontentunits patterntransform patternunits points preserveaspectratio r refx refy rotate rx ry
    shape-rendering spreadmethod stop-color stop-opacity stroke stroke-dasharray stroke-dashoffset stroke-linecap
    stroke-linejoin stroke-miterlimit stroke-opacity stroke-width style text-anchor text-decoration text-rendering
    textlength transform transform-origin unicode-bidi vector-effect version viewbox visibility width word-spacing
    writing-mode x x1 x2 y y1 y2""".split())
CLASSES = {"graph", "cluster", "node", "edge"}   # celles de Graphviz, lues par animations.js (« Rejouer »)
XML = "http://www.w3.org/XML/1998/namespace"
URL_EXTERNE = re.compile(r"url\(\s*['\"]?(?!#)", re.I)


def _style_sur(style: str) -> str:
    """« fill:red; font-size:14px » : les mêmes propriétés que les attributs. Un « \\ » cacherait un url(…)."""
    gardees = [d.strip() for d in style.split(";")
               if d.partition(":")[0].strip().lower() in ATTRIBUTS and "\\" not in d and "/*" not in d]
    return "; ".join(gardees)


def _attribut_sur(nom: str, valeur: str) -> bool:
    espace, _, court = nom.rpartition("}")
    espace, court = espace.lstrip("{"), court.lower()
    if espace:   # xlink:href et xml:space ; tout autre préfixe est inconnu du dessin
        permis = (espace, court) in ((XLINK, "href"), (XML, "space"))
    else:
        permis = court in ATTRIBUTS or (court == "class" and set(valeur.split()) <= CLASSES)
    return permis and not URL_EXTERNE.search(valeur) and "javascript:" not in valeur.lower() \
        and (court != "href" or valeur.startswith("#"))

# Allure par défaut des schémas Graphviz (couleurs du site) ; le code de l'IA peut les changer
DOT = ["dot", "-Tsvg", "-Gbgcolor=transparent", "-Gfontname=DejaVu Sans", "-Gfontsize=12", "-Gpad=0.15",
       "-Nfontname=DejaVu Sans", "-Nfontsize=12", "-Nshape=box", "-Nstyle=rounded,filled", "-Nfillcolor=#fdf1ea",
       "-Ncolor=#d97757", "-Npenwidth=1.2", "-Nmargin=0.14,0.08", "-Efontname=DejaVu Sans", "-Efontsize=10",
       "-Ecolor=#6f6b63", "-Earrowsize=0.8"]


# Le code d'un schéma vient d'une note ou de l'IA : Graphviz n'y lit aucun fichier du disque. Les attributs qui en
# ouvrent un (image, shapefile, imagepath, fontpath, <IMG SRC> d'une étiquette HTML) font refuser le schéma. (Le mode
# « serveur web » de Graphviz, SERVER_NAME, empêche les versions récentes de dessiner quoi que ce soit.)
# Le nom d'un attribut peut être écrit entre guillemets (« "image"="…" »), entre chevrons (« <image>=… »), en morceaux
# collés (« "ima" + "ge" »), coupé par « \ » en fin de ligne ou suivi d'un commentaire : le texte est aussi vérifié
# sous ces formes recollées (refus au moindre doute, jamais d'acceptation de plus).
LIT_UN_FICHIER = re.compile(r"\b(image|shapefile|imagepath|fontpath)[\"'>]?\s*=|<\s*img\b", re.I)


def lit_un_fichier(code: str) -> bool:
    sans_coupures = re.sub(r"\\\r?\n", "", code)
    sans_commentaires = re.sub(r"/\*.*?(\*/|$)|//[^\n]*|^\s*#[^\n]*", " ", sans_coupures, flags=re.S | re.M)
    formes = set()
    for t in (code, sans_coupures, sans_commentaires):
        formes |= {t, re.sub(r"[\"']\s*\+\s*[\"']", "", t)}
    for t in list(formes):
        formes.add(re.sub(r"\s*(/\*.*?\*/|//[^\n]*\n)\s*", "", t, flags=re.S))
    return any(LIT_UN_FICHIER.search(t) for t in formes)


# Les secrets de .env (base, jetons, mots de passe) ne lui sont pas transmis.
SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|MOT_DE_PASSE|KEY|CLE|DATABASE|^CLAUNOTE|^KDRIVE|^CLOUDFLARE|^TURNSTILE|^VAPID|"
                    r"^PRONOTE|^POSTGRES|^PG", re.I)


def env_dot() -> dict:
    return {k: v for k, v in os.environ.items() if not SECRET.search(k)}


def graphviz_present() -> bool:
    return shutil.which("dot") is not None


def _nombre(valeur: str | None) -> float | None:
    m = re.match(r"\s*([0-9.]+)\s*(pt|px)?\s*$", valeur or "")
    if not m:
        return None
    try:
        return float(m.group(1)) * (4 / 3 if m.group(2) == "pt" else 1)
    except ValueError:
        return None


RE_ESPERLUETTE = re.compile(r"&(?!#\d+;|#x[0-9a-fA-F]+;)(?:([A-Za-z][A-Za-z0-9]*);)?")


def _entite(m) -> str:
    """« & » seul → &amp; ; entité HTML (&nbsp;, &eacute;) → son caractère ; entités XML gardées."""
    nom = m.group(1)
    if nom is None:
        return "&amp;"
    if nom in ("lt", "gt", "amp", "quot", "apos"):
        return m.group(0)
    caractere = html.unescape(m.group(0))
    return "&amp;" + nom + ";" if caractere == m.group(0) else html.escape(caractere)


def nettoyer_svg(code: str) -> str | None:
    """SVG sûr et redimensionnable (balises de dessin seulement), ou None s'il est illisible."""
    code = code.strip()
    debut = code.find("<svg")
    if debut < 0 or len(code) > TAILLE_MAX or "<!ENTITY" in code:
        return None
    code = code[debut:]
    if "xmlns=" not in code.split(">", 1)[0]:
        code = code.replace("<svg", f'<svg xmlns="{SVG}"', 1)
    if "xlink:" in code and "xmlns:xlink" not in code.split(">", 1)[0]:
        code = code.replace("<svg", f'<svg xmlns:xlink="{XLINK}"', 1)
    code = RE_ESPERLUETTE.sub(_entite, code)   # « TCP & UDP », « &nbsp; » : XML invalide, le dessin disparaissait
    code = re.sub(r"<(?![A-Za-z_/!?])", "&lt;", code)   # « x < 5 », « a <= b » dans un texte : jamais une balise
    try:
        # Sans danger : expat récent (≥ 2.4) bloque les entités en boucle, ElementTree ne charge aucune entité externe
        racine = ET.fromstring(code)   # nosec B314
    except ET.ParseError:
        return None
    if racine.tag != f"{{{SVG}}}svg":
        return None

    def propre(el) -> bool:
        if not isinstance(el.tag, str) or not el.tag.startswith(f"{{{SVG}}}") \
                or el.tag.split("}", 1)[1].lower() not in BALISES:
            return False
        for nom, valeur in list(el.attrib.items()):
            if not _attribut_sur(nom, valeur) or el is racine and nom.lower() in ("class", "id"):
                del el.attrib[nom]
            elif nom.lower() == "style":
                el.set(nom, _style_sur(valeur))
        for enfant in list(el):
            if not propre(enfant):
                reste = enfant.tail
                el.remove(enfant)
                if reste and reste.strip():  # texte qui suivait la balise retirée : gardé
                    el.text = (el.text or "") + reste
        return True

    propre(racine)
    # Identifiants propres à ce schéma : deux schémas d'une même page ne se marchent pas dessus (flèches, dégradés)
    prefixe = "s" + hashlib.sha1(code.encode(), usedforsecurity=False).hexdigest()[:8] + "-"
    for el in racine.iter():
        for nom, valeur in list(el.attrib.items()):
            court = nom.split("}", 1)[-1].lower()
            if court == "id":
                el.set(nom, prefixe + valeur)
            elif court == "href":
                el.set(nom, "#" + prefixe + valeur[1:])
            elif "url(" in valeur:
                el.set(nom, re.sub(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", lambda m: f"url(#{prefixe}{m.group(1)})", valeur))
    if not any(True for _ in racine.iter() if _ is not racine and _.tag.split("}", 1)[-1] not in ("title", "desc", "defs")):
        return None
    # Taille : une viewBox (déduite de width/height au besoin), puis largeur naturelle bornée ; le CSS fait le reste
    boite = [float(x) for x in re.findall(r"-?[0-9.]+(?:e-?\d+)?", racine.get("viewBox") or "")][:4]
    largeur, hauteur = _nombre(racine.get("width")), _nombre(racine.get("height"))
    if len(boite) != 4 or boite[2] <= 0 or boite[3] <= 0:
        if not largeur or not hauteur:
            return None
        boite = [0, 0, largeur, hauteur]
        racine.set("viewBox", f"0 0 {largeur:g} {hauteur:g}")
    largeur = min(largeur or boite[2], LARGEUR_MAX)
    racine.set("width", f"{largeur:.0f}")
    racine.set("height", f"{largeur * boite[3] / boite[2]:.0f}")
    # Sur téléphone, un schéma large garde une taille lisible et défile dans son cadre plutôt que de rétrécir
    racine.set("style", f"min-width:{min(largeur, LISIBLE):.0f}px")
    racine.set("role", "img")
    # Le registre des préfixes est commun à tout le programme (d'autres bibliothèques y écrivent) : remis ici
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", XLINK)
    return ET.tostring(racine, encoding="unicode")


@functools.lru_cache(maxsize=256)
def dot_en_svg(code: str) -> str | None:
    """Graphviz → SVG nettoyé ; None si le code est faux ou si Graphviz n'est pas installé."""
    if len(code) > TAILLE_MAX or lit_un_fichier(code) or not graphviz_present():
        return None
    try:
        r = subprocess.run(DOT, input=code.encode(), capture_output=True, timeout=20, cwd="/", env=env_dot())
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or b"<svg" not in r.stdout:
        return None
    svg = re.sub(r"<!DOCTYPE.*?>", "", r.stdout.decode("utf-8", "replace"), count=1, flags=re.S)
    return nettoyer_svg(svg)


def langage(code: str) -> str | None:
    """Devine le langage d'un schéma donné sans bloc (champ « schema » d'un quiz)."""
    code = code.strip()
    if code.startswith("<svg") or code.startswith("<?xml"):
        return "svg"
    return "dot" if re.match(r"(strict\s+)?(di)?graph\b", code, re.I) and "{" in code else None


def dessiner(code: str, quoi: str | None = None) -> str | None:
    quoi = quoi or langage(code)
    return nettoyer_svg(code) if quoi == "svg" else dot_en_svg(code.strip()) if quoi == "dot" else None


def _bloc(m) -> tuple[str, str, str]:
    """(langage, code, légende) d'un bloc trouvé par MOTIF ; un bloc seul dans une chaîne est accepté."""
    if m.group("nu"):
        return "svg", m.group("nu"), ""
    return LANGAGES[m.group("langage").lower()], m.group("code"), m.group("legende").strip()


def figure(code: str | None, legende: str = "") -> Markup:
    """<figure> d'un schéma (bloc ```…``` ou code seul) ; vide s'il est illisible."""
    code = (code or "").strip()
    m = next((x for x in MOTIF.finditer(code) if x.group("autre") is None), None)
    quoi = None
    if m:
        quoi, code, legende = _bloc(m)[0], _bloc(m)[1], legende or _bloc(m)[2]
    svg = dessiner(code, quoi)
    if not svg:
        return Markup("")
    titre = f"<figcaption>{html.escape(legende, quote=False)}</figcaption>" if legende else ""
    return Markup(f'<figure class="schema">{svg}{titre}</figure>')


def proteger(texte: str) -> tuple[str, list[str]]:
    """Remplace chaque schéma par un jeton avant le Markdown ; renvoie (texte, [figures HTML]).
    Un schéma illisible reste un bloc de code ordinaire."""
    figures: list[str] = []

    def jeton(m):
        if m.group("autre") is not None:
            return m.group(0)
        quoi, code, legende = _bloc(m)
        rendu = figure(m.group(0), legende)
        if not rendu:
            return m.group(0)
        figures.append(str(rendu))
        return f"\n\n{JETON.format(len(figures) - 1)}\n\n"
    return _separer_citations(MOTIF.sub(jeton, texte or "")), figures


COUPE = "CITATIONCOUPEFIN"


def _separer_citations(texte: str) -> str:
    """Deux citations séparées par une ligne vide restent deux blocs (Markdown les fusionnerait) :
    « > **À retenir** … » puis « > **Attention** … » donnent deux encadrés."""
    lignes, dans_code, sortie = texte.split("\n"), False, []
    for i, ligne in enumerate(lignes):
        if ligne.lstrip().startswith("```"):
            dans_code = not dans_code
        sortie.append(ligne)
        if not dans_code and not ligne.strip() and 0 < i < len(lignes) - 1 \
                and lignes[i - 1].startswith(">") and lignes[i + 1].startswith(">"):
            sortie += [COUPE, ""]
    return "\n".join(sortie)


def restaurer(rendu: str, figures: list[str]) -> str:
    """Remet les schémas à leur place dans le HTML, et colore les encadrés."""
    return RE_JETON.sub(lambda m: figures[int(m.group(1))] if int(m.group(1)) < len(figures) else "",
                        encadres(re.sub(rf"<p>{COUPE}</p>\n?", "", rendu)))


RE_CODE = re.compile(r"(<code\b[^>]*>)(.*?)(</code>)", re.S)


def code_lisible(rendu: str) -> str:
    """Le texte est neutralisé (& → &amp;, < → &lt;) AVANT le Markdown, qui échappe encore le contenu du code :
    « WHERE age < 18 » ou « a && b » sortaient en « &lt; », « &amp;&amp; » dans les blocs et le code en ligne.
    Le code est ramené à un seul échappement (toujours sûr : rien n'y redevient une balise).
    « ```{ .bash #id .classe } » : l'identifiant et les classes choisis par l'auteur ne vont pas dans la page."""
    rendu = re.sub(r"<pre [^>]*>", "<pre>", rendu)
    return RE_CODE.sub(lambda m: m.group(1) + re.sub(r"&amp;(amp|lt);", r"&\1;", m.group(2)) + m.group(3), rendu)


def nettoyer(texte: str) -> tuple[str, int, int]:
    """À la génération : retire les schémas illisibles. Renvoie (texte, schémas gardés, schémas retirés).
    Sans Graphviz installé (poste de développement), les schémas dot sont gardés tels quels."""
    gardes = retires = 0

    def trier(m):
        nonlocal gardes, retires
        if m.group("autre") is not None:
            return m.group(0)
        quoi, code, _ = _bloc(m)
        if (quoi == "dot" and not graphviz_present()) or dessiner(code, quoi):
            gardes += 1
            return m.group(0)
        retires += 1
        return ""
    return re.sub(r"\n{3,}", "\n\n", MOTIF.sub(trier, texte or "")), gardes, retires


def sans_schemas(texte: str) -> str:
    """Le texte sans ses schémas (extraits, recherche, cartes mentales)."""
    return MOTIF.sub(lambda m: m.group(0) if m.group("autre") is not None else "", texte or "")


# --- Encadrés : « > **À retenir** … » devient un bloc coloré (site et PDF) ---------------------

ENCADRES = {"retenir": r"à retenir|a retenir|l'essentiel|essentiel|à savoir|par cœur|à connaître",
            "attention": r"attention|piège|pièges|erreur fréquente|erreurs fréquentes|à ne pas confondre",
            "exemple": r"exemple|exemples|application|cas concret",
            "methode": r"méthode|astuce|conseil|moyen mnémotechnique|mnémo",
            "definition": r"définition|définitions|vocabulaire",
            "ia": r"hors de tes cours|pas dans tes cours|hors cours"}
RE_ENCADRE = re.compile(r"<blockquote>\s*<p>\s*<strong>\s*(?P<mot>" + "|".join(f"(?P<{k}>{v})" for k, v in ENCADRES.items())
                        + r")\b", re.I)


def encadres(rendu: str) -> str:
    """Donne sa couleur à une citation qui commence par un mot-clé en gras (À retenir, Attention, Exemple…)."""
    def classe(m):
        genre = next(k for k in ENCADRES if m.group(k))
        return f'<blockquote class="encadre e-{genre}"><p><strong>{m.group("mot")}'
    return RE_ENCADRE.sub(classe, rendu)
