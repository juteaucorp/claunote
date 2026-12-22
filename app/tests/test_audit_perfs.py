"""Audit fluidité et performances : régressions (Actualités côté serveur, rafraîchissement invisible et gestes côté page)."""
import re
import threading
import time
from pathlib import Path

from claunote import actualites, db

APP = Path(__file__).resolve().parent.parent / "claunote"
BASE = (APP / "templates" / "base.html").read_text() + (APP / "static" / "site.js").read_text()   # scripts sortis (A6)
GESTES = (APP / "static" / "gestes.js").read_text()
ANIMATIONS = (APP / "static" / "animations.js").read_text()
SW = (APP / "static" / "sw.js").read_text()


# --- « Revoir ton cours » : une recherche plein texte par notion, gardée en mémoire ----------------------

def _compteur(monkeypatch, resultats=None):
    appels = []

    def recherche(q, limite=30):
        appels.append((q, db._compte.get()))
        return (resultats or {}).get(q, [])
    monkeypatch.setattr(db, "recherche", recherche)
    return appels


def test_cours_lies_ne_refait_pas_la_recherche_a_chaque_affichage(monkeypatch):
    appels = _compteur(monkeypatch, {"VLAN": [{"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}]})
    with db.pour_compte(1):
        assert actualites.cours_lies(["VLAN", "DNS", "VLAN", None]) == {"VLAN": {"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}}
        # Rafraîchissement invisible (20 s), page suivante : plus aucune recherche, même pour une notion sans cours
        assert actualites.cours_lies(["VLAN", "DNS"])["VLAN"]["id"] == 5
    assert [q for q, _ in appels] == ["VLAN", "DNS"]


def test_cours_lies_chaque_compte_ses_cours(monkeypatch):
    appels = _compteur(monkeypatch, {"VLAN": [{"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}]})
    with db.pour_compte(1):
        actualites.cours_lies(["VLAN"])
    with db.pour_compte(2):
        actualites.cours_lies(["VLAN"])
    with db.pour_compte(1), db.partages():
        actualites.cours_lies(["VLAN"])
    assert [c for _, c in appels] == [(1, False), (2, False), (1, False)]
    assert len(appels) == 3   # jamais le cours d'un autre compte servi depuis la mémoire


def test_cours_lies_vieux_montre_tout_de_suite_puis_refait_en_arriere_plan(monkeypatch):
    fini = threading.Event()
    vus = []

    def recherche(q, limite=30):
        vus.append(db._compte.get())
        fini.set()
        return [{"id": 9, "titre": "Nouveau cours", "nom": "n.pdf"}]
    monkeypatch.setattr(db, "recherche", recherche)
    cle = (((1, False), False), "VLAN")
    actualites._COURS[cle] = (time.monotonic() - actualites.COURS_FRAIS - 1, {"id": 5, "titre": "Ancien", "nom": "a.pdf"})
    with db.pour_compte(1):
        assert actualites.cours_lies(["VLAN"])["VLAN"]["id"] == 5   # la page n'attend pas
    assert fini.wait(5)
    for _ in range(50):
        if actualites._COURS[cle][1]["id"] == 9:
            break
        time.sleep(0.02)
    assert actualites._COURS[cle][1]["id"] == 9
    assert vus == [(1, False)]   # refait au nom du même compte


def test_cours_lies_panne_de_recherche_sans_casser_la_page(monkeypatch):
    def panne(q, limite=30):
        raise RuntimeError("base coupée")
    monkeypatch.setattr(db, "recherche", panne)
    assert actualites.cours_lies(["VLAN"]) == {}
    assert not actualites._COURS   # rien de faux gardé : réessayé au prochain affichage


# --- Rafraîchissement invisible (base.html) ---------------------------------------------------------------

def test_liste_deroulante_sans_selected_ne_bloque_pas_le_rafraichissement():
    # Les filtres d'Actualités (<select> sans option « selected ») passaient pour « modifiés » : la page ne se
    # mettait jamais à jour toute seule
    assert "c.selectedIndex !== choixParDefaut(c)" in BASE


def test_contenu_remplace_previent_les_gestes():
    i = BASE.index("zone.innerHTML = nouvelle.innerHTML")
    assert 'new CustomEvent("claunote:contenu"' in BASE[i:i + 900]
    assert 'addEventListener("claunote:contenu"' in GESTES
    # Toutes les listes du jour (une par jour), et jamais deux fois le même article
    assert 'querySelectorAll("ul.actus")' in GESTES
    assert ":not(.glissable-x)" in GESTES


def test_tirer_pour_actualiser_cede_au_glisser_de_cote():
    tirer = GESTES[GESTES.index("function tirer()"):]
    assert "Math.abs(e.touches[0].clientX - x0) > Math.abs(dy)" in tirer


def test_squelette_pas_montre_si_le_clic_est_annule():
    # Onglet Actualités touché sur Actualités : geste.js remonte en haut (preventDefault) ; le squelette ne doit pas
    # remplacer les articles pendant 20 s
    assert re.search(r"setTimeout\(\(\) => \{ if \(!e\.defaultPrevented\) partir\(a\); \}, 0\)", ANIMATIONS)


def test_service_worker_oublie_les_anciennes_versions_des_scripts():
    assert "u.pathname === url.pathname && u.search !== url.search" in SW


# --- Audit performances (VM) : le worker et les requêtes de la page sans relire toute la table -------------------

class _FausseConnexion:
    """Note chaque requête ; renvoie des lignes prévues par motif (sans base)."""
    def __init__(self, reponses=None):
        self.sql, self.reponses, self.transactions = [], reponses or {}, 0

    def execute(self, sql, params=None):
        sql = sql.as_string() if hasattr(sql, "as_string") else str(sql)   # requête composée (psycopg.sql) : son texte
        self.sql.append(sql)
        lignes = next((v for k, v in self.reponses.items() if k in sql), [])

        class R:
            rowcount = len(lignes)

            def fetchall(self_):
                return list(lignes)

            def fetchone(self_):
                return lignes[0] if lignes else None
        return R()

    def transaction(self):
        from contextlib import contextmanager

        @contextmanager
        def t():
            self.transactions += 1
            yield
        return t()


def _fausse_base(monkeypatch, reponses=None):
    from contextlib import contextmanager
    c = _FausseConnexion(reponses)

    @contextmanager
    def connect():
        yield c
    monkeypatch.setattr(db, "connect", connect)
    return c


def test_le_worker_ne_compte_pas_les_articles_de_chaque_source():
    """profil_du_fil, relever, trier… n'ont besoin que des noms : les nombres d'articles de chaque sujet et de chaque
    source relisaient toute la table des articles du compte, une quinzaine de fois par tour de 30 s (~9 s de base)."""
    source = (APP / "actualites.py").read_text()
    assert "db.sujets()" not in source and "db.flux_liste()" not in source
    assert source.count("comptes=False") >= 10


def test_miroir_ne_verrouille_plus_chaque_article_deja_copie(monkeypatch):
    c = _fausse_base(monkeypatch, {"WITH admin": [{"n": 3}]})
    assert db.articles_miroir(2, None) == 3
    (sql,) = c.sql[-1:]
    assert "DO UPDATE" not in sql and "ON CONFLICT (compte_id, cle) DO NOTHING" in sql
    assert "IS DISTINCT FROM" in sql and "WHERE s.mid IS NULL" in sql   # seulement le nouveau et le changé


def test_articles_a_annoncer_filtre_le_compte(monkeypatch):
    c = _fausse_base(monkeypatch)
    with db.pour_compte(2):
        db.articles_a_annoncer()
    assert "a.compte_id = 2" in c.sql[-1]


def test_page_d_articles_ids_sans_regle_puis_relus_sous_la_regle(monkeypatch):
    """Les identifiants (et le total) sont choisis en propriétaire avec le filtre du compte ; les lignes montrées
    sont relues sous la règle. Total sans recherche : par date (pages déjà ouvertes), jamais depuis le début de la table."""
    ids = [{"id": i} for i in range(30)]
    c = _fausse_base(monkeypatch, {"SELECT a.id ": ids, "count(*)": [{"n": 500}], "SELECT a.*": []})
    with db.pour_compte(3):
        db.articles("tout")
    assert c.transactions == 1 and c.sql[0] == "SET LOCAL ROLE NONE"
    assert "a.compte_id = 3" in c.sql[1] and "ORDER BY a.publie_le DESC LIMIT" in c.sql[2]
    assert c.sql[-1].lstrip().startswith("SELECT a.*")   # relu hors de la transaction (règle du compte revenue)
    c.sql.clear()
    with db.pour_compte(3):
        db.articles("tout", q="faille")
    total = next(q for q in c.sql if "count(*)" in q)
    assert "ORDER BY" not in total   # recherche : l'index du texte, sans ordre
    c.sql.clear()
    with db.sans_compte():
        db.articles("tout")
    assert "SET LOCAL ROLE NONE" not in c.sql   # travail interne : déjà sans règle


def test_index_de_la_vm_crees_au_demarrage_sans_erreur_au_second():
    for nom in ("articles_compte_cree", "articles_compte_evenement", "articles_compte_notion", "articles_compte_alerte",
                "securite_alertes", "notifications_attente", "notifications_cree"):
        assert f"CREATE INDEX IF NOT EXISTS {nom} " in "\n".join(sql for _, _, sql in db.migrations())


def test_depuis_ta_visite_compte_les_sources_une_fois_par_histoire(monkeypatch):
    c = _fausse_base(monkeypatch, {"count(*) AS nouveaux": [{"nouveaux": 0, "alertes": 0, "histoires": 0, "non_lus": 0}]})
    with db.pour_compte(1):
        db.actualites_depuis(None)
    tops = c.sql[-1]
    # COUVERTURE (sous-requête par article) hors du DISTINCT ON : après le choix de l'article de chaque histoire
    assert tops.index("SELECT DISTINCT ON") > tops.index("count(DISTINCT a2.flux_id)")


def test_connexions_sans_compilation_jit(monkeypatch):
    vus = {}

    class FauxPool:
        def __init__(self, url, **k):
            vus.update(k)
    monkeypatch.setattr(db, "ConnectionPool", FauxPool)
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@localhost/y")
    try:
        with db.connect():
            pass
    except AttributeError:   # le faux pool ne prête pas de connexion : seule sa création compte ici
        pass
    assert "jit=off" in vus["kwargs"]["options"]

