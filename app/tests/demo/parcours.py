"""Toutes les adresses du site, avec de vrais identifiants de la démonstration, et un client connecté par compte."""
import re
from contextlib import contextmanager

from fastapi.testclient import TestClient

from claunote import db
from tests.demo import graine

# Paramètre d'adresse → requête qui donne un élément du compte (%s)
ELEMENTS = {
    "/doc/{doc_id}": "SELECT id FROM documents WHERE compte_id = %s AND statut = 'classe' ORDER BY id LIMIT 1",
    "/partages/doc/{doc_id}": "SELECT id FROM documents WHERE compte_id = %s AND public AND statut = 'classe' ORDER BY id LIMIT 1",
    "/revision/{rev_id}": "SELECT id FROM revisions WHERE compte_id = %s AND genre = 'fiche' ORDER BY id LIMIT 1",
    "/partages/revision/{rev_id}": "SELECT id FROM revisions WHERE compte_id = %s AND public AND genre = 'fiche' ORDER BY id LIMIT 1",
    "/notes/{note_id}": "SELECT id FROM notes WHERE compte_id = %s ORDER BY id LIMIT 1",
    "/partages/note/{note_id}": "SELECT id FROM notes WHERE compte_id = %s AND public ORDER BY id LIMIT 1",
    "/actualites/{article_id}": "SELECT id FROM articles WHERE compte_id = %s ORDER BY id LIMIT 1",
    "/comptes/{compte_id}": "SELECT %s",
}


def proprietaire(chemin: str, moi: int, autre: int) -> int:
    """À qui prendre l'élément pour que `moi` puisse l'ouvrir : les pages « Partagés » montrent ceux des autres."""
    return autre if chemin.startswith("/partages/") else moi


def routes() -> list[tuple[str, str]]:
    """(méthode, chemin) de chaque route déclarée par le site, dans l'ordre."""
    from claunote import main
    vues = []
    for r in main.app.routes:
        for m in sorted(getattr(r, "methods", None) or ()):
            if m != "HEAD" and (m, r.path) not in vues:
                vues.append((m, r.path))
    return vues


def remplir(chemin: str, compte_id: int) -> str | None:
    """L'adresse avec un élément de ce compte ; None si la démonstration n'en a pas."""
    if "{" not in chemin:
        return chemin
    for prefixe, requete in ELEMENTS.items():
        if chemin == prefixe or chemin.startswith(prefixe + "/"):
            with db.connect() as c:
                ligne = c.execute(requete, (compte_id,)).fetchone()
            if not ligne:
                return None
            pret = re.sub(r"\{[^}]+\}", str(next(iter(ligne.values()))), chemin, count=1)
            return None if "{" in pret else pret
    return None


@contextmanager
def client(identifiant: str | None):
    """Client HTTP du site ; connecté comme ce compte (None : visiteur sans connexion)."""
    from claunote import main
    # « with » : démarrage réel du site (clé de session, limiteur de connexions, migrations des comptes)
    with TestClient(main.app, follow_redirects=False, base_url="http://localhost", raise_server_exceptions=False) as c:
        if identifiant:
            r = c.post("/connexion", data={"utilisateur": identifiant, "mot_de_passe": graine.MOT_DE_PASSE},
                       headers={"origin": "http://localhost"})
            assert r.status_code == 303 and "connexion" not in r.headers["location"], (r.status_code, r.text[:300])
        yield c
