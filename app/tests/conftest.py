"""Sans base de données : comptes et invitations en mémoire, au départ un seul compte (l'admin d'origine,
comme une installation d'avant les comptes)."""
import datetime as dt
import os

import pytest

from claunote import comptes, db


def _base_par_worker():
    """Tests en parallèle (pytest-xdist, `-n auto`) : chaque worker a SA base jetable, sinon un worker
    effacerait le schéma pendant qu'un autre s'en sert. Le nom vient de CLAUNOTE_TEST_DB + « _gw0 », « _gw1 »…
    Lu ici, avant l'import des modules de test (ils lisent CLAUNOTE_TEST_DB à l'import)."""
    url, worker = os.environ.get("CLAUNOTE_TEST_DB"), os.environ.get("PYTEST_XDIST_WORKER")
    if not url or not worker:
        return
    import psycopg
    from psycopg import sql
    base, _, options = url.partition("?")
    racine, _, nom = base.rpartition("/")
    nom_worker = f"{nom}_{worker}"
    with psycopg.connect(url, autocommit=True) as c:
        # Le rôle sans privilège est commun à toutes les bases : créé une fois, sous verrou (pas de course)
        c.execute("SELECT pg_advisory_lock(424242)")
        c.execute("DO $$ BEGIN CREATE ROLE claunote_compte NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (nom_worker,)).fetchone():
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(nom_worker)))
        c.execute("SELECT pg_advisory_unlock(424242)")
    os.environ["CLAUNOTE_TEST_DB"] = f"{racine}/{nom_worker}" + (f"?{options}" if options else "")


_base_par_worker()


class FauxComptes:
    def __init__(self):
        self.comptes = {1: {"id": 1, "identifiant": "admin", "nom": None, "hash": None, "mdp_defaut": False,
                            "role": "admin", "droits": [], "actif": True, "generation": 0, "tout_voir": False,
                            "expire_le": None, "conditions_version": None, "conditions_le": None, "cree_par": None,
                            "connecte_le": None, "connexion_appareil": None, "vu_le": None, "vu_appareil": None, "supprime_le": None, "cree_le": dt.datetime.now(dt.timezone.utc),
                            "nb_documents": 0, "nb_revisions": 0}}
        self.invitations = {}
        self.depots = {}
        self.matieres_publiques = set()

    def installer(self, monkeypatch):
        m = monkeypatch.setattr
        m(db, "etat_frais", lambda cle: db.etat_valeur(cle))   # même faux état que etat_valeur dans les tests
        m(db, "compte", lambda i: dict(self.comptes[i]) if i in self.comptes else None)
        m(db, "compte_par_identifiant", lambda ident: next(
            (dict(k) for k in self.comptes.values() if k["identifiant"] == ident.strip().lower()), None))
        m(db, "comptes", lambda: [dict(k) for k in self.comptes.values()])
        m(db, "comptes_actualites", lambda: [i for i, k in self.comptes.items() if k.get("actif", True)
                                             and (k["role"] == "admin" or "actualites" in (k.get("droits") or []))])
        m(db, "creer_compte", self.creer_compte)
        m(db, "maj_compte", lambda i, **ch: self.comptes[i].update(ch) if i in self.comptes else None)
        m(db, "renommer_compte", lambda i, ident: self.comptes[i].update(identifiant=ident) or True)
        m(db, "deconnecter_compte", lambda i: self.comptes[i].update(generation=self.comptes[i]["generation"] + 1))
        m(db, "supprimer_compte", lambda i: self.comptes.pop(i, None))
        m(db, "fermer_compte", lambda i: self.comptes[i].update(actif=False, tout_voir=False, supprime_le=dt.datetime.now(dt.timezone.utc),
                                                              generation=self.comptes[i]["generation"] + 1))
        m(db, "nb_admins_actifs", lambda sauf=None: sum(1 for k in self.comptes.values()
                                                        if k["role"] == "admin" and k["actif"] and not k["expire_le"]
                                                        and k["id"] != sauf))
        m(db, "creer_invitation", self.creer_invitation)
        m(db, "invitation", lambda e: next((dict(i) for i in self.invitations.values() if i["empreinte"] == e
                                            and not i["utilise_le"] and i["expire_le"] > dt.datetime.now(dt.timezone.utc)),
                                           None))
        m(db, "utiliser_invitation", self.utiliser_invitation)
        m(db, "invitations_recentes", lambda limite=20: [dict(i) for i in reversed(self.invitations.values())])
        m(db, "annuler_invitation", lambda i: self.invitations[i].update(expire_le=dt.datetime.now(dt.timezone.utc)))
        m(db, "proprietaires", lambda ids: {i: self.depots.get(i, 1) for i in ids})
        m(db, "compte_du_fichier", lambda kdrive_id: self.depots.get(kdrive_id, 1))
        m(db, "noter_depot", lambda kdrive_id, compte_id, nom=None: self.depots.update({kdrive_id: compte_id}))
        m(db, "depots_recents", lambda limite: [])   # « Mes derniers dépôts » : test_base_depots.py
        m(db, "depot_supprime", lambda kdrive_id: None)
        m(db, "abonnements_de", lambda compte_id: db.abonnements())
        m(db, "nb_appareils_par_compte", lambda: {})
        # Public ou privé : le partage ne s'affiche qu'à plusieurs comptes
        m(db, "nb_duels_a_jouer", lambda compte_id: 0)   # pastille Duels (Réviser), testée dans test_duel.py
        m(db, "plusieurs_comptes", lambda: sum(1 for k in self.comptes.values() if k["actif"]) > 1)
        m(db, "matieres_publiques", lambda: set(self.matieres_publiques))
        m(db, "bibliotheque_partagee", lambda: [])
        # Tags des cours (tags.py) : aucun par défaut, testés sur une vraie base dans test_base_tags.py
        m(db, "tags_matiere", lambda niveau, matiere, type_="": [])
        m(db, "tags_du_compte", lambda: [])
        m(db, "nb_sans_tags", lambda niveau, matiere: 0)
        m(db, "partages_revisions", lambda: [])   # Réviser : fiches publiques des autres (à plusieurs comptes)
        m(db, "partages_campagnes", lambda: [])
        m(db, "rendre_matiere", lambda n, mat, pub: (self.matieres_publiques.add if pub
                                                     else self.matieres_publiques.discard)((n, mat)))

    def creer_compte(self, identifiant, hash_, role, droits, nom=None, cree_par=None):
        if any(k["identifiant"] == identifiant for k in self.comptes.values()):
            return None
        i = max(self.comptes) + 1
        self.comptes[i] = {**self.comptes[1], "id": i, "identifiant": identifiant, "hash": hash_, "role": role,
                           "droits": list(droits), "nom": nom, "cree_par": cree_par, "mdp_defaut": False,
                           "tout_voir": False, "generation": 0, "conditions_version": None}
        return i

    def creer_invitation(self, empreinte, genre, expire_le, role="invite", droits=None, note=None, cree_par=None,
                         compte_id=None, appareil=None):
        i = len(self.invitations) + 1
        self.invitations[i] = {"id": i, "empreinte": empreinte, "genre": genre, "expire_le": expire_le, "role": role,
                               "droits": droits or [], "note": note, "cree_par": cree_par, "compte_id": compte_id,
                               "appareil": appareil,
                               "utilise_le": None, "utilise_par": None, "cree_le": dt.datetime.now(dt.timezone.utc),
                               "pour": None, "utilise_par_identifiant": None}
        return i

    def utiliser_invitation(self, i, compte_id):
        inv = self.invitations.get(i)
        if not inv or inv["utilise_le"] or inv["expire_le"] <= dt.datetime.now(dt.timezone.utc):
            return False
        inv.update(utilise_le=dt.datetime.now(dt.timezone.utc), utilise_par=compte_id)
        return True


def avec_style(client, adresse: str) -> str:
    """La page et le style commun qu'elle demande (/static/style-….css, sorti de base.html)."""
    import re
    page = client.get(adresse).text
    return page + client.get(re.search(r'href="(/static/style-[a-z]+\.css\?v=\w+)"', page).group(1)).text


@pytest.fixture(autouse=True)
def faux_comptes(monkeypatch):
    comptes.oublier()
    faux = FauxComptes()
    faux.installer(monkeypatch)
    yield faux
    comptes.oublier()


@pytest.fixture(autouse=True)
def memoires_vides():
    """Verdicts d'actualités gardés en mémoire du worker : vides à chaque test."""
    from claunote import actualites, connexions, main, rendus
    rendus.oublier()   # PDF, Markdown, extraits déjà fabriqués
    main._matieres_cours.clear()   # noms de matières gardés 60 s : ceux du test d'avant changeaient les pages
    actualites._VERDICTS.clear()
    actualites._COURS.clear()   # « Revoir ton cours » gardé 10 min par notion
    connexions._dernier_ecrit.clear()   # dernière activité : écrite au plus toutes les 5 min par compte
    yield


@pytest.fixture(autouse=True)
def forfait_de_l_admin():
    """En production, le forfait est fermé hors d'un bloc qui dit pour qui on travaille (comptes.pour). Les tests
    unitaires appellent l'agent ou le worker directement : comme l'admin. test_forfait_ferme.py vérifie le défaut."""
    from claunote import agent
    jeton = agent._forfait.set(True)
    yield
    agent._forfait.reset(jeton)


@pytest.fixture(autouse=True)
def sans_code_admin(monkeypatch, request):
    """Double authentification à chaque page d'administration (verrou.py) : coupée ici, testée dans test_verrou.py.
    Base en mémoire pour totp_admin."""
    import datetime as _dt
    from claunote import verrou
    monkeypatch.setattr(verrou, "ACTIF", False)
    monkeypatch.setattr(verrou, "CONNEXION", False)   # code à la connexion : testé dans test_double_auth_connexion.py
    verrou.oublier()
    if request.node.fspath.basename.startswith("test_base_"):   # vraie base : vraies requêtes
        yield
        return
    totp: dict[int, dict] = {}

    def preparer(i, secret):
        if totp.get(i, {}).get("actif"):
            return False
        totp[i] = {"compte_id": i, "secret": secret, "actif": False, "dernier_pas": 0, "echecs": 0, "bloque_jusqu": None,
                   "change_le": _dt.datetime.now(_dt.timezone.utc)}
        return True

    def activer(i, pas):
        if i not in totp or totp[i]["actif"]:
            return False
        totp[i].update(actif=True, dernier_pas=pas, echecs=0)
        return True

    def reussite(i, pas):
        if totp[i]["dernier_pas"] >= pas:
            return False
        totp[i].update(dernier_pas=pas, echecs=0, bloque_jusqu=None)
        return True

    def echec(i):
        totp[i]["echecs"] += 1
        return totp[i]["echecs"]
    monkeypatch.setattr(db, "totp_admin", lambda i: dict(totp[i]) if i in totp else None)
    monkeypatch.setattr(db, "totp_preparer", preparer)
    monkeypatch.setattr(db, "totp_activer", activer)
    monkeypatch.setattr(db, "totp_reussite", reussite)
    monkeypatch.setattr(db, "totp_echec", echec)
    monkeypatch.setattr(db, "totp_bloquer", lambda i, fin: totp[i].update(bloque_jusqu=fin))
    monkeypatch.setattr(db, "totp_effacer", lambda i: totp.pop(i, None))
    monkeypatch.setattr(db, "cles_du_compte", lambda i: [])
    monkeypatch.setattr(db, "supprimer_cles_du_compte", lambda i: None)
    verrou.oublier()
    yield
    verrou.oublier()


def patcher_site(monkeypatch, nom: str, valeur):
    """Remplace `nom` dans main.py ET dans chaque page qui l'a importé (claunote/pages/*.py, découpe A2) : une page
    garde sa propre référence après `from claunote.main import nom`."""
    import importlib
    import pkgutil
    from claunote import main, pages
    monkeypatch.setattr(main, nom, valeur)
    for m in pkgutil.iter_modules(pages.__path__):
        module = importlib.import_module(f"claunote.pages.{m.name}")
        if nom in vars(module):
            monkeypatch.setattr(module, nom, valeur)
