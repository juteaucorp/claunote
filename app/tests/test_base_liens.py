"""Aucun lien ni formulaire ne mène à un refus : le site parcouru comme par une personne, avec chaque droit retiré tour
à tour et des fonctionnalités coupées. Un droit retiré enlève le lien, il ne laisse pas une page « Refusé »."""
import json
import re
from urllib.parse import parse_qsl, urljoin, urlsplit

import pytest

from claunote import comptes, db, fonctions, main
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
TOUS = [d for d in comptes.DROITS if d != "claude_demande"]
LIEN = re.compile(r'<a\b[^>]*?\shref="([^"]+)"')
FORMULAIRE = re.compile(r'<form\b(?=[^>]*\bmethod="post")[^>]*?\saction="([^"]+)"|\bformaction="([^"]+)"')
A_PART = re.compile(r"^/(static|deconnexion|apercu)|/(fichier|pdf|export|anki|image|livret)$|\.(zip|md)$")
PAR_SORTE = 3   # pages ouvertes par sorte d'adresse : /doc/{doc_id}, /liste?matiere,niveau…


def _sorte(url):
    s = urlsplit(url)
    r = next((r.path for r in main.app.routes if "GET" in (getattr(r, "methods", None) or ()) and r.path_regex.match(s.path)), None)
    return r and r + "?" + ",".join(sorted(k for k, _ in parse_qsl(s.query)))


def refus(client, compte) -> set[tuple]:
    """(page, lien ou formulaire refusé) en partant de l'accueil."""
    vus, par_sorte, file, trouves = set(), {}, [("/", "")], set()
    while file:
        url, de = file.pop(0)
        chemin = urlsplit(url).path
        if url in vus or A_PART.search(chemin):
            continue
        vus.add(url)
        sorte = _sorte(url)
        par_sorte[sorte] = par_sorte.get(sorte, 0) + 1
        if sorte is None:
            trouves.add((de, url))
        if sorte is None or par_sorte[sorte] > PAR_SORTE:
            continue
        r = client.get(url)
        if r.status_code in (302, 303, 307):
            file.append((urljoin(url, r.headers["location"]).removeprefix("http://localhost"), url))
        elif r.status_code != 200:
            trouves.add((de, url))
        elif "html" in r.headers.get("content-type", ""):
            page = re.sub(r"<script\b.*?</script>", "", r.text, flags=re.S)
            for a in FORMULAIRE.findall(page):
                cible = urlsplit(urljoin(url, a[0] or a[1])).path
                if not comptes.peut(compte, comptes.droit_requis(cible, "POST")):
                    trouves.add((url, "POST " + cible))
            for h in LIEN.findall(page.replace("&amp;", "&")):
                if not re.match(r"[a-z]+:|#", h):
                    file.append((urljoin(url, h).split("#")[0], url))
    return trouves


@pytest.mark.parametrize("sans", ["bibliotheque", "organiser", "reviser", "notes", "agenda", "deposer"])
def test_sans_un_droit_aucun_lien_refuse(demo, sans):  # noqa: F811
    camille = db.compte_par_identifiant("camille")["id"]
    db.maj_compte(camille, droits=[d for d in TOUS if d != sans])
    comptes.oublier()
    with parcours.client("camille") as c:
        assert refus(c, db.compte(camille)) == set()


@pytest.mark.parametrize("coupee", ["cours", "scolarite", "revisions"])
def test_fonction_coupee_aucun_lien_refuse(demo, coupee):  # noqa: F811
    db.etat_ecrire(fonctions.CLE, json.dumps([coupee]))
    fonctions.oublier()
    try:
        with parcours.client("admin") as c:
            assert refus(c, db.compte(1)) == set()
    finally:
        fonctions.oublier()
