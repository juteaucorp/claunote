"""Bonjour la fuite (bonjourlafuite.eu.org) : la liste des fuites de données françaises, en articles lisibles.

Son flux RSS donne seulement « 🟢 Darty » et la liste des données, et tous ses liens mènent à la même page (seule
l'ancre change) : lu comme un flux ordinaire, il ne donnerait qu'un seul article, au titre incompréhensible.

    « 🟢 Darty » + Nom, Adresse email  ──►  « Fuite de données chez Darty »
    🟢 confirmée · 🟠 revendiquée           « Fuite confirmée le 21/12/2026. Données touchées : Nom, Adresse email. »
"""
import datetime as dt
import re
from urllib.parse import unquote, urlsplit

HOTE = "bonjourlafuite.eu.org"
SITE = f"https://{HOTE}/"
FLUX = SITE + "feed.xml"
NOM = "Bonjour la fuite"
JOURS = 14          # une fuite plus ancienne ajoutée après coup est une archive, pas une nouvelle
PREFIXE = "Fuite de données chez "
PREFIXE_DOUTE = "Fuite revendiquée, non confirmée, chez "


def est(url: str | None) -> bool:
    try:
        return (urlsplit(url or "").hostname or "").removeprefix("www.") == HOTE
    except ValueError:
        return False


def est_article(a: dict) -> bool:
    return str(a.get("cle") or "").startswith(HOTE + "/#")


def confirmee(a: dict) -> bool:
    return est_article(a) and str(a.get("titre") or "").startswith(PREFIXE)


def organisme(a: dict) -> str:
    """Le nom de l'organisme touché, d'après le titre donné par `article`."""
    return str(a.get("titre") or "").removeprefix(PREFIXE).removeprefix(PREFIXE_DOUTE)


def article(item: dict, donnees: list[str]) -> dict | None:
    """Un article du flux (voir actualites.lire_flux) réécrit pour être compris seul ; None si ce n'est pas une fuite."""
    ancre = unquote(urlsplit(item["lien"]).fragment)
    nom = re.sub(r"^\W+", "", item["titre"]).strip()
    if not ancre or not nom:
        return None
    sure = "🟢" in item["titre"]   # sans le rond vert du site, on n'affirme rien
    extrait = f"{'Fuite confirmée' if sure else 'Fuite revendiquée, pas confirmée'}, datée du {item['publie_le']:%d/%m/%Y}."
    if donnees:
        extrait += f" Données touchées : {', '.join(donnees)}."
    return {**item, "cle": f"{HOTE}/#{ancre}"[:400], "titre": ((PREFIXE if sure else PREFIXE_DOUTE) + nom)[:300],
            "extrait": extrait[:600]}


def dater_arrivee(items: list[dict], maintenant: dt.datetime | None = None):
    """Le site date la fuite, pas son ajout à la liste, souvent plusieurs jours après : une fuite récente découverte
    par un relevé prend l'heure du relevé, sinon elle serait déjà « trop ancienne » pour sonner."""
    maintenant = maintenant or dt.datetime.now(dt.timezone.utc)
    for i in items:
        if i["publie_le"] >= maintenant - dt.timedelta(days=JOURS):
            i["publie_le"] = maintenant
