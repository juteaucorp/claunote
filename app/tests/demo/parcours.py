"""Toutes les adresses du site, avec de vrais identifiants de la démonstration, et un client connecté par compte."""
import re
from contextlib import contextmanager

from fastapi.testclient import TestClient

from claunote import appareils, db
from tests.demo import graine

_REV = "SELECT id FROM revisions WHERE compte_id = %(k)s AND genre = 'fiche'"
_CAMP = "SELECT id FROM campagnes WHERE compte_id = %(k)s"
# Début d'adresse → requête qui donne un élément du compte %(k)s, une colonne par paramètre (le plus précis d'abord)
ELEMENTS = {
    "/partages/doc/{doc_id}": "SELECT id FROM documents WHERE compte_id = %(k)s AND public AND statut = 'classe'",
    "/doc/{doc_id}": "SELECT id FROM documents WHERE compte_id = %(k)s AND statut = 'classe'",
    "/partages/revision/{rev_id}/anki": "SELECT id FROM revisions WHERE compte_id = %(k)s AND public AND genre = 'cartes'",
    "/partages/revision/{rev_id}": _REV + " AND public",
    "/revision/{rev_id}/oral": "SELECT id FROM revisions WHERE compte_id = %(k)s AND genre = 'oral'",
    "/revision/{rev_id}": _REV,
    "/partages/campagne/{campagne_id}": _CAMP + " AND public",
    "/campagne/{campagne_id}": _CAMP + " AND NOT public",
    "/partages/note/{note_id}": "SELECT id FROM notes WHERE compte_id = %(k)s AND public",
    "/notes/{note_id}/historique/{version_id}": "SELECT note_id, id FROM notes_versions WHERE compte_id = %(k)s",
    "/notes/{note_id}/{action}": "SELECT id, 'archiver' AS action FROM notes WHERE compte_id = %(k)s",
    "/notes/{note_id}": "SELECT id FROM notes WHERE compte_id = %(k)s",
    "/actualites/{article_id}": "SELECT id FROM articles WHERE compte_id = %(k)s",
    "/actualites/flux/{flux_id}": "SELECT id FROM flux WHERE compte_id = %(k)s",
    "/actualites/sujets/{sujet_id}": "SELECT id FROM sujets WHERE compte_id = %(k)s",
    "/actualites/incident/{incident_id}": "SELECT id FROM incidents",
    "/demander/message/{msg_id}": "SELECT id FROM messages WHERE compte_id = %(k)s AND role = 'ia'",
    "/demander/{conv_id}": "SELECT id FROM conversations WHERE compte_id = %(k)s",
    "/agenda/saisie/{ident}": "SELECT substr(id, 6) AS id FROM pronote_evenements WHERE compte_id = %(k)s AND id LIKE 'main:%%'",
    "/reviser/controle/{ev_id:path}": "SELECT id FROM pronote_evenements WHERE compte_id = %(k)s AND genre = 'evaluation'",
    "/duel/{duel_id}": "SELECT id FROM duels WHERE createur_id = %(k)s",
    "/supprimes/{sid}": "SELECT id FROM supprimes WHERE compte_id = %(k)s",
    "/reglages/memoire/{souvenir_id}": "SELECT id FROM souvenirs WHERE compte_id = %(k)s",
    "/cartes/{carte_id}": "SELECT id FROM cartes WHERE compte_id = %(k)s",
    "/piece/{piece_id}": "SELECT id FROM pieces_jointes WHERE compte_id = %(k)s",
    "/cles/{cle_id}": "SELECT id FROM cles_acces WHERE compte_id = %(k)s",
    "/import/fichier/{kdrive_id}": "SELECT kdrive_id AS id FROM import_fichiers WHERE compte_id = %(k)s",
    "/comptes/{compte_id}": "SELECT %(k)s::int AS id",
}
# Paramètres qui ne sont pas un élément de la base (administration, action choisie dans une liste)
FIXES = {
    "/static/style-{variante}.css": "/static/style-claunote.css",
    "/installation/{etape}": "/installation/stockage", "/mise-a-jour/{action}": "/mise-a-jour/verifier",
    "/demandes/{quoi}/{item_id}": "/demandes/revision/1", "/archives/{action}": "/archives/supprimer",
    "/comptes/invitations/{invitation_id}/annuler": "/comptes/invitations/1/annuler",
    "/cursus/{i}/modifier": "/cursus/0/modifier", "/cursus/{i}/deplacer": "/cursus/0/deplacer",
    "/cursus/{i}/supprimer": "/cursus/0/supprimer",
}
# Formulaires valides : sans eux, la page répond « formulaire incomplet » avant de regarder à qui est l'élément
FORMULAIRES = {
    "/doc/{doc_id}/classer": {"niveau": "BTS2", "matiere": "Pirate", "type": "Cours", "titre": "Pirate"},
    "/doc/{doc_id}/visibilite": {"valeur": "public"}, "/notes/{note_id}/visibilite": {"valeur": "public"},
    "/revision/{rev_id}/visibilite": {"valeur": "public"}, "/campagne/{campagne_id}/visibilite": {"valeur": "public"},
    "/revision/{rev_id}/renommer": {"titre": "Pirate", "sujet": "Pirate", "nom": "Pirate"},
    "/revision/{rev_id}/modifier": {"demande": "Pirate", "retouche": "Pirate", "texte": "Pirate"},
    "/revision/{rev_id}/schema": {"ratees": "1", "total": "4"},
    "/revision/{rev_id}/oral/reponse": {"i": "0", "texte": "Pirate"}, "/notes/{note_id}": {"titre": "Pirate", "contenu": "Pirate"},
    "/campagne/{campagne_id}/tache": {"cle": "2026-01-01:0"}, "/cartes/{carte_id}/noter": {"note": "4"},
    "/cartes/{carte_id}/modifier": {"recto": "Pirate", "verso": "Pirate"},
    "/reviser/seance/repondre": {"seance": "x", "n": "0", "note": "4"}, "/reviser/seance/tache": {"campagne": "1", "cle": "2026-01-01:0"},
    "/duel/{duel_id}/repondre": {"i": "0", "choix": "0"}, "/actualites/sujets/{sujet_id}": {"nom": "Pirate"},
    "/actualites/flux/{flux_id}/categorie": {"categorie": "Pirate"}, "/doc/{doc_id}/tags": {"tags": "pirate"},
    "/actualites/incident/{incident_id}/suivre": {"suivre": "1"},
    "/agenda/saisie/{ident}": {"genre": "devoir", "matiere": "Pirate", "titre": "Pirate", "date": graine.dans(5)},
    "/agenda/saisie/{ident}/fait": {"fait": "true"},
}


def routes() -> list[tuple[str, str]]:
    """(méthode, chemin) de chaque route déclarée par le site, dans l'ordre."""
    from claunote import main
    vues = []
    for r in main.app.routes:
        for m in sorted(getattr(r, "methods", None) or ()):
            if m != "HEAD" and (m, r.path) not in vues:
                vues.append((m, r.path))
    return vues


def remplir(chemin: str, compte_id: int, prives: bool = False) -> str | None:
    """L'adresse avec un élément de ce compte ; None si la démonstration n'en a pas. `prives` : les adresses « Partagés »
    reçoivent un élément qui ne l'est pas."""
    if "{" not in chemin:
        return chemin
    if chemin in FIXES:
        return FIXES[chemin]
    if "/appareils/{ident}" in chemin:
        miens = appareils.du_compte(compte_id)
        return chemin.replace("{ident}", miens[0]["id"]) if miens else None
    for prefixe, requete in ELEMENTS.items():
        if chemin == prefixe or chemin.startswith(prefixe + "/"):
            with db.connect() as c:
                requete = requete.replace("AND public", "AND NOT public") if prives else requete
                ligne = c.execute(requete + " ORDER BY 1 LIMIT 1", {"k": compte_id}).fetchone()
            for valeur in (ligne or {}).values():
                chemin = re.sub(r"\{[^}]+\}", str(valeur), chemin, count=1)
            return None if "{" in chemin else chemin
    return None


def proprietaire(chemin: str, moi: int, autre: int) -> int:
    """À qui prendre l'élément pour que `moi` puisse l'ouvrir : les pages « Partagés » montrent ceux des autres."""
    return autre if chemin.startswith("/partages/") else moi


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
