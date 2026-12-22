"""« Lire ici » : le texte complet d'un article d'Actualités, sans pub, menus ni pop-up (Trafilatura).

    carte d'article ──« Lire ici »──► /actualites/<id>/lire
                                          │  cache disque (volume « cache », 7 jours) ?
                                          ├── oui ──► page de lecture
                                          └── non ──► page du site (Internet seulement, 3 Mo max)
                                                       └─► Trafilatura : texte principal en Markdown ──► cache

Le Markdown est rendu par rendu_markdown (HTML brut neutralisé, liens javascript: refusés), sans image ni lien :
rien d'un site tiers n'est chargé par la page. Échec (site fermé, page vide, paywall) : None → lien vers le site.
"""
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

import httpx
from rapidfuzz import fuzz

from claunote import actualites

DOSSIER = (Path(os.environ["CACHE_DIR"]) / "articles" if os.environ.get("CACHE_DIR")
           else Path(tempfile.gettempdir()) / "claunote-articles")
TAILLE_MAX = 3 * 1024 * 1024        # octets de page téléchargés au plus
GARDE = 7 * 86400                   # texte gardé 7 jours (un article change rarement après coup)
ECHEC_GARDE = 3600                  # un échec n'est pas retenté avant 1 h (site lent, paywall)
DOSSIER_MAX = 100 * 1024 * 1024
_ecrits = {"n": 0}
TEXTE_MIN = 200                     # en dessous : pas un article (page d'accueil, paywall, vidéo seule)


def _fichier(url: str) -> Path:
    return DOSSIER / (hashlib.sha256(url.encode()).hexdigest() + ".json")


def telecharger(url: str, client: httpx.Client | None = None) -> str | None:
    """HTML de la page (redirections vérifiées une à une par le client des flux : jamais le réseau local)."""
    if not actualites.lien_sur(url):
        return None
    c = client or actualites._client()
    if client is None:
        c.timeout = httpx.Timeout(10)   # la page attend : 10 s au plus, sinon lien vers le site
    try:
        with c.stream("GET", url, headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"}) as r:
            if r.status_code != 200 or "html" not in r.headers.get("content-type", "html").lower():
                return None
            donnees = bytearray()
            for morceau in r.iter_bytes():
                donnees += morceau
                if len(donnees) > TAILLE_MAX:
                    return None
            return bytes(donnees).decode(r.encoding or "utf-8", errors="replace")
    except (httpx.HTTPError, *actualites.ADRESSE_INVALIDE):
        return None
    finally:
        if client is None:
            c.close()


def extraire(page: str, url: str = "") -> dict | None:
    """Texte principal de la page en Markdown + titre, auteur, date ; None si ce n'est pas un article."""
    import trafilatura
    texte = trafilatura.extract(page, url=url or None, output_format="markdown", include_comments=False,
                                include_tables=True, include_images=False, include_links=False,
                                favor_precision=True)
    # (pas de deduplicate=True : sa mémoire dure autant que le site, une dépêche reprise partout finissait vide)
    if not texte or len(texte) < TEXTE_MIN:
        return None
    meta = trafilatura.extract_metadata(page, default_url=url or None)
    premiere, _, reste = texte.partition("\n")
    if premiere.startswith("# ") and getattr(meta, "title", None) and \
            fuzz.ratio(premiere[2:].strip().lower(), meta.title.strip().lower()) >= 90:
        texte = reste.lstrip()   # le titre est déjà affiché en haut de la page : pas deux fois
    return {"texte": texte, "titre": getattr(meta, "title", None), "auteur": getattr(meta, "author", None),
            "date": getattr(meta, "date", None), "site": getattr(meta, "sitename", None)}


MOTS_PAR_MINUTE = 230   # lecture à l'écran, en français


def minutes_de_lecture(texte: str) -> int:
    """Temps de lecture affiché en haut de l'article (au moins 1 min)."""
    return max(1, round(len((texte or "").split()) / MOTS_PAR_MINUTE))


def lire(url: str, client: httpx.Client | None = None) -> dict | None:
    fichier = _fichier(url)
    try:
        enregistre = json.loads(fichier.read_text())
        age = time.time() - fichier.stat().st_mtime
        if age < (GARDE if enregistre else ECHEC_GARDE):
            return enregistre
    except (OSError, ValueError):
        pass
    page = telecharger(url, client)
    article = extraire(page, url) if page else None
    try:
        DOSSIER.mkdir(parents=True, exist_ok=True)
        fichier.write_text(json.dumps(article, ensure_ascii=False))
        _ecrits["n"] += 1
        if _ecrits["n"] % 50 == 0:
            actualites.elaguer_vignettes(DOSSIER_MAX, dossier=DOSSIER)
    except OSError:
        pass
    return article
