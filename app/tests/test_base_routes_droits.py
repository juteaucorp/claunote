"""Toutes les adresses × tous les comptes, sur une vraie base remplie (tests/demo) : qui ouvre quoi, et rien d'autre.

    chaque route ──► sans connexion : renvoyée à la connexion
                 ──► compte sans le droit : refusée, en lecture comme en écriture
                 ──► élément d'un autre compte : introuvable
                 ──► listes et actions en masse : ni montrées, ni modifiées
                 ──► compte qui a le droit : jamais d'erreur 500

Une nouvelle route est vérifiée d'office ; si elle est ouverte à tout compte connecté, l'ajouter à OUVERTES (et se
demander si c'est voulu).
"""
from pathlib import Path

import pytest

from claunote import appareils, comptes, db
from tests.demo import graine, parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

# Réservées à l'admin, écrites ICI et pas lues dans comptes.PAGES : une ligne affaiblie là-bas doit faire échouer le test
ADMIN = ("/comptes", "/demandes", "/securite", "/mise-a-jour", "/analyses", "/scan", "/health", "/claude/reessayer",
         "/etat", "/cursus", "/installation", "/reglages/installation", "/reglages/fonctionnalites", "/actualites/defaut")
# Gérées dans la route elle-même (l'admin n'y a pas plus de droits par l'adresse) : elles répondent sans rien changer
SANS_EFFET = {"/actualites/{article_id}/lu", "/actualites/{article_id}/histoire-lue"}
# Pannes suivies : communes à tous les comptes, chacun choisit de les suivre ou non
COMMUNES = {"/actualites/incident/{incident_id}", "/actualites/incident/{incident_id}/suivre"}
TABLES = {"documents": "id", "revisions": "id", "notes": "id", "articles": "id", "cartes": "id", "campagnes": "id",
          "conversations": "id", "messages": "id", "notes_versions": "id", "supprimes": "id", "souvenirs": "id", "flux": "id",
          "sujets": "id", "pieces_jointes": "id", "cles_acces": "id", "import_fichiers": "kdrive_id"}
# Lues hors d'un compte (connexion, envoi des notifications, corbeille du worker, compteurs), toujours filtrées par le code
HORS_REGLES = {"abonnements_push", "appels_ia", "erreurs", "incidents_suivis", "invitations", "notifications",
               "sens_articles", "totp_admin"}
SECRETS = {"documents": "titre", "revisions": "sujet", "notes": "titre", "campagnes": "titre", "conversations": "titre",
           "articles": "titre", "flux": "titre", "sujets": "nom", "souvenirs": "texte", "supprimes": "titre",
           "pronote_evenements": "titre", "pronote_notes": "commentaire", "import_fichiers": "nom", "cartes": "recto"}
REFUS = {302, 303, 401, 403, 404}
# Ouvertes à tout compte connecté, volontairement (aucun droit demandé par comptes.PAGES)
OUVERTES = {
    "/", "/apercu/quitter", "/appareils/code", "/appareils/{ident}/retirer", "/cles/inscription", "/cles/inscription/options",
    "/cles/{cle_id}/supprimer", "/compte", "/compte/double-auth", "/compte/double-auth/confirmer",
    "/compte/double-auth/retirer", "/compte/export", "/deconnexion", "/evenements", "/generations", "/hors-ligne/paquet.json",
    "/notifications", "/notifications/abonnement", "/notifications/desabonnement", "/notifications/reglages",
    "/notifications/retirer", "/notifications/test", "/notifications/test-verrouille", "/recherche", "/reglages",
    "/reglages/apparence", "/reglages/memoire", "/reglages/memoire/activer", "/reglages/memoire/ajouter",
    "/reglages/memoire/effacer", "/reglages/memoire/{souvenir_id}/epingler", "/reglages/memoire/{souvenir_id}/oublier",
    "/reglages/navigation", "/reglages/profil", "/reglages/telephone", "/supprimes", "/supprimes/{sid}/effacer", "/supprimes/{sid}/restaurer",
    "/verrou", "/verrou/cle", "/verrou/cle/options", "/verrou/code", "/verrou/fermer",
}
# Flux qui ne finit jamais (temps réel) ; PDF longs à fabriquer, déjà testés ailleurs
A_PART = ("/evenements", "/deconnexion", "/static")


@pytest.fixture
def demo(base, monkeypatch, tmp_path):  # noqa: F811
    from claunote import verrou
    monkeypatch.setattr(verrou, "ACTIF", False)
    monkeypatch.setattr(verrou, "CONNEXION", False)
    monkeypatch.setenv("CLAUNOTE_SECRET", "demonstration-seulement")
    monkeypatch.setenv("STOCKAGE", "local")
    monkeypatch.setenv("FICHIERS_DIR", str(tmp_path))
    for nom in ("Inbox", "Etudes"):
        (tmp_path / nom).mkdir()
    return graine.semer(echelle=0.06)


def _adresse(chemin: str, compte_id: int, prives: bool = False) -> str:
    """L'adresse avec un vrai élément de ce compte : une route sans élément de démonstration fait échouer le test."""
    adresse = parcours.remplir(chemin, compte_id, prives)
    assert adresse, f"{chemin} : ajouter un élément à tests/demo (graine.py, parcours.ELEMENTS)"
    return adresse


def _envoyer(c, methode: str, chemin: str, compte_id: int, prives: bool = False):
    return c.request(methode, _adresse(chemin, compte_id, prives), headers={"origin": "http://localhost"},
                     data=parcours.FORMULAIRES.get(chemin) if methode == "POST" else None)


def _publiques() -> set[str]:
    from claunote import main
    return set(main.PUBLIC)


def test_chaque_route_demande_un_droit_ou_est_declaree_ouverte():
    from claunote import main  # noqa: F401
    sans_droit = {c for m, c in parcours.routes() if comptes.droit_requis(c, m) is None and not c.startswith("/static")} - _publiques()
    assert sans_droit == OUVERTES, (f"Nouvelles routes ouvertes à tous : {sorted(sans_droit - OUVERTES)} ; "
                                    f"disparues : {sorted(OUVERTES - sans_droit)}")


def test_droit_de_chaque_route_inchange():
    """tests/demo/droits.txt : le droit voulu pour chaque route, écrit en dur. Une route ajoutée ou un droit changé doit
    s'y voir, donc être relu."""
    voulus = set((Path(__file__).parent / "demo" / "droits.txt").read_text("utf-8").splitlines())
    reels = {f"{comptes.droit_requis(c, m) or '-'} {m} {c}" for m, c in parcours.routes()}
    assert reels == voulus, f"en plus : {sorted(reels - voulus)} ; en moins : {sorted(voulus - reels)}"


def test_pages_admin_reservees_a_l_admin():
    faibles = {f"{m} {c}" for m, c in parcours.routes()
               if any(c == p or c.startswith(p + "/") for p in ADMIN) and comptes.droit_requis(c, m) != "admin"}
    assert not faibles, f"pages d'administration ouvertes à d'autres : {sorted(faibles)}"


def test_sans_connexion_rien_ne_s_ouvre(demo):
    with parcours.client(None) as c:
        for methode, chemin in parcours.routes():
            if chemin in _publiques() or chemin.startswith("/static"):
                continue
            r = _envoyer(c, methode, chemin, demo["admin"])
            assert r.status_code in REFUS | {411, 413}, f"{methode} {chemin} sans connexion : {r.status_code}"
            assert r.status_code != 303 or "/connexion" in r.headers["location"], f"{methode} {chemin} → {r.headers['location']}"


def test_compte_sans_le_droit_refuse_en_lecture_comme_en_ecriture(demo):
    droits = set(db.compte(demo["dominique"])["droits"])
    with parcours.client("dominique") as c:
        essayees = 0
        for methode, chemin in parcours.routes():
            requis = comptes.droit_requis(chemin, methode)
            if chemin in _publiques() or requis is None or requis in droits:
                continue
            r = _envoyer(c, methode, chemin, demo["admin"])
            assert r.status_code in {403, 404}, f"{methode} {chemin} ({requis}) ouvert à dominique : {r.status_code}"
            essayees += 1
        assert essayees > 100


def test_element_d_un_autre_compte_introuvable(demo):
    """Avec le droit de la page, mais l'identifiant exact d'un élément privé de l'admin."""
    with db.connect() as c:
        for table in ("documents", "revisions", "notes", "campagnes"):
            c.execute(f"UPDATE {table} SET public = false WHERE compte_id = %s", (demo["admin"],))  # noqa: S608
    # Les adresses « Partagés » visent un élément privé, comme les autres
    avant, ouvertes, sans_formulaire = _empreintes(demo["admin"]), [], []
    with parcours.client("camille") as c:
        for methode, chemin in parcours.routes():
            if "{" not in chemin or comptes.droit_requis(chemin, methode) == "admin" or chemin in COMMUNES or chemin.startswith(A_PART):
                continue
            r = _envoyer(c, methode, chemin, demo["admin"], prives=True)
            if r.status_code == 422:
                sans_formulaire.append(f"{methode} {chemin}")
            elif r.status_code not in {303, 400, 403, 404, 409} and chemin not in SANS_EFFET:
                ouvertes.append(f"{methode} {chemin} : {r.status_code}")
    apres = _empreintes(demo["admin"])
    assert not [t for t in avant if avant[t] != apres[t]], "éléments de l'admin modifiés par un autre compte"
    assert not ouvertes, ouvertes
    assert not sans_formulaire, f"jamais vérifiées, ajouter un formulaire à parcours.FORMULAIRES : {sans_formulaire}"


def _rendre_prive(compte_id: int):
    with db.connect() as c:
        for table in ("documents", "revisions", "notes", "campagnes"):
            c.execute(f"UPDATE {table} SET public = false WHERE compte_id = %s", (compte_id,))  # noqa: S608


def test_regles_de_ligne_actives_partout(demo):
    """Toute table avec un compte_id a ses règles de ligne, sauf celles lues hors compte, déclarées dans HORS_REGLES."""
    with db.connect() as c:
        sans = {x["t"] for x in c.execute(
            """SELECT cl.relname AS t FROM pg_class cl JOIN pg_attribute a ON a.attrelid = cl.oid AND a.attname = 'compte_id'
               WHERE cl.relkind = 'r' AND cl.relnamespace = 'public'::regnamespace AND NOT cl.relrowsecurity""").fetchall()}
        ouvertes = {f"{x['tablename']} ({x['policyname']})" for x in c.execute(
            """SELECT tablename, policyname, qual, with_check FROM pg_policies WHERE schemaname = 'public'""").fetchall()
            if not any(r in x["qual"] for r in ("compte_id = claunote_compte()", "claunote_partages() AND", "EXISTS"))
            or "compte_id = claunote_compte()" not in (x["with_check"] or "compte_id = claunote_compte()")}
    assert sans == HORS_REGLES
    assert not ouvertes, f"règle qui ne filtre pas par compte : {ouvertes}"


def test_aucune_liste_ne_montre_un_autre_compte(demo):
    """Un mot secret dans tout ce que l'admin a de privé : aucune page de camille ne doit le contenir."""
    _rendre_prive(demo["admin"])
    with db.connect() as c:
        for table, colonne in SECRETS.items():
            n = c.execute(f"UPDATE {table} SET {colonne} = 'zzsecret ' || {colonne} WHERE compte_id = %s", (demo["admin"],)).rowcount  # noqa: S608
            assert n, f"rien à cacher dans {table}"
    with parcours.client("admin") as c:
        assert "zzsecret" in c.get("/bibliotheque").text + c.get("/notes").text   # le mot se verrait
    with parcours.client("camille") as c:
        fuites = [chemin for methode, chemin in parcours.routes()
                  if methode == "GET" and "{" not in chemin and not chemin.startswith(A_PART)
                  and "zzsecret" in c.get(chemin).text]
        fuites += [q for q in ("/recherche?q=VLAN", "/organiser?texte=VLAN", "/actualites?q=VLAN", "/notes?q=VLAN")
                   if "zzsecret" in c.get(q).text]
    assert not fuites, fuites


def test_actions_en_masse_sans_effet_sur_un_autre_compte(demo):
    """Les identifiants de l'admin glissés par camille dans les formulaires à cases."""
    admin = demo["admin"]
    with db.connect() as c:
        c.execute("UPDATE import_fichiers SET decision = 'inutile', groupe = 'g' WHERE compte_id = %s", (admin,))

        def ids(table, cle="id"):
            return [x[cle] for x in c.execute(f"SELECT {cle} FROM {table} WHERE compte_id = %s", (admin,)).fetchall()]  # noqa: S608
        docs, revs, camps, fichiers, cartes = ids("documents"), ids("revisions"), ids("campagnes"), \
            ids("import_fichiers", "kdrive_id"), ids("cartes")
    avant = _empreintes(admin)
    cles = [f"revision:{i}" for i in revs] + [f"campagne:{i}" for i in camps]
    envois = [("/organiser", {"ids": docs[:50], "action": "type", "nouveau_type": "TP"}),
              ("/organiser", {"ids": docs[:50], "action": "supprimer"}), ("/import/decouper", {"groupe": "g"}),
              *(("/import/choix", {"ids": fichiers, "action": a}) for a in ("garder", "supprimer", "analyser")),
              *((f"/archives/{a}", {"cle": cles}) for a in ("archiver", "garder", "restaurer", "supprimer"))]
    with parcours.client("camille") as c:
        for chemin, champs in envois:
            assert c.post(chemin, data=champs, headers={"origin": "http://localhost"}).status_code < 500, chemin
            apres = _empreintes(admin)
            assert not [t for t in avant if avant[t] != apres[t]], f"{chemin} {champs.get('action', '')}"
        r = c.post("/cartes/synchro", json={"revues": [{"carte": i, "note": 1, "le": 1} for i in cartes[:20]]},
                   headers={"origin": "http://localhost"})
        assert r.status_code < 500 and _empreintes(admin)["cartes"] == avant["cartes"]


def _empreintes(compte_id: int) -> dict:
    with db.connect() as c:
        lignes = {t: c.execute(f"SELECT md5(string_agg(t::text, '|' ORDER BY {cle})) AS e FROM {t} t WHERE compte_id = %s",  # noqa: S608
                               (compte_id,)).fetchone()["e"] for t, cle in TABLES.items()}
        lignes["duels"] = c.execute("SELECT md5(string_agg(d::text, '|' ORDER BY id)) AS e FROM duels d WHERE createur_id = %s",
                                    (compte_id,)).fetchone()["e"]
    assert all(lignes.values()), f"rien à protéger dans : {[t for t, e in lignes.items() if not e]}"
    lignes["appareils"] = [a["id"] for a in appareils.du_compte(compte_id)]
    return lignes


@pytest.mark.parametrize("identifiant", ["admin", "camille", "dominique"])
def test_aucune_page_ne_plante(demo, identifiant):
    moi = demo[identifiant]
    autre = demo["camille" if identifiant == "admin" else "admin"]
    plantees = []
    with parcours.client(identifiant) as c:
        for methode, chemin in parcours.routes():
            if methode != "GET" or chemin.startswith(A_PART):
                continue
            requis = comptes.droit_requis(chemin, methode)
            if identifiant == "dominique" and requis not in {None, *db.compte(moi)["droits"]}:
                continue
            adresse = _adresse(chemin, autre if identifiant == "dominique" else parcours.proprietaire(chemin, moi, autre))
            if c.get(adresse).status_code >= 500:
                plantees.append(adresse)
    assert not plantees, plantees


def test_compte_en_tout_voir_ne_montre_que_ses_cles(demo, monkeypatch):
    """« Tout voir » ne mêle pas les clés Face ID des autres à celles de l'admin (page Compte)."""
    from starlette.testclient import TestClient
    from claunote import installation, main
    monkeypatch.setattr(installation, "a_faire", lambda: False)
    with db.connect() as c:
        c.execute("DELETE FROM cles_acces")
        for k in (1, demo["camille"]):
            c.execute("INSERT INTO cles_acces (id, cle_publique, compteur, nom, rp_id, compte_id) "
                      "VALUES (%s, 'x', 0, %s, 'h', %s)", (f"cle{k}", f"iPhone n° {k}", k))
        c.execute("UPDATE comptes SET tout_voir = true WHERE id = 1")
    comptes._cache.clear()
    with TestClient(main.app) as t:
        t.post("/connexion", data={"utilisateur": "admin", "mot_de_passe": graine.MOT_DE_PASSE}, follow_redirects=False)
        page = t.get("/compte").text
    assert "iPhone n° 1" in page and f"iPhone n° {demo['camille']}" not in page
