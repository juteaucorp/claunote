"""Pastilles des onglets : à partir de 1000, le nombre s'abrège (1281 → « 1,2k »), toujours arrondi vers le bas.

    999 → 999   1000 → 1k   1281 → 1,2k   1999 → 1,9k   12 345 → 12,3k   1 234 567 → 1,2M
Virgule à la française, point si la page est en anglais. Le nombre exact reste en title / aria-label.
Même règle côté navigateur : abregeNombre() dans base.html (les deux sont testés ensemble).
"""
from markupsafe import Markup, escape


def abrege(n, langue: str = "fr") -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "" if n is None else str(n)
    if abs(n) < 1000:
        return str(n)
    signe, n = ("-" if n < 0 else ""), abs(n)
    unite, base = ("M", 1_000_000) if n >= 1_000_000 else ("k", 1000)
    dixiemes = n * 10 // base                      # arrondi vers le bas : 1999 → 19 → « 1,9 »
    entier, decimale = divmod(dixiemes, 10)
    texte = str(entier) + (("." if str(langue).lower().startswith("en") else ",") + str(decimale) if decimale else "")
    return signe + texte + unite


def exact(n, langue: str = "fr") -> str:
    """1281 → « 1 281 » (fr, espace fine insécable) ou « 1,281 » (en), pour le title."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "" if n is None else str(n)
    return f"{n:,}".replace(",", "," if str(langue).lower().startswith("en") else " ")


def pastille(n, classe: str = "badge", langue: str = "fr") -> Markup:
    """La pastille entière : <span class="badge" data-n="1281" title="1 281" aria-label="1 281">1,2k</span>.
    Sous 1000, rien de plus que <span class="badge">939</span> (le texte est déjà le nombre exact)."""
    court = abrege(n, langue)
    if court == str(n):                            # moins de 1000, ou pas un nombre (« pause ») : tel quel
        return Markup('<span class="{}">{}</span>').format(classe, escape(court))
    plein = exact(n, langue)
    return Markup('<span class="{}" data-n="{}" title="{}" aria-label="{}">{}</span>').format(
        classe, int(n), plein, plein, court)
