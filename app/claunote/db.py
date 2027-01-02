"""Accès PostgreSQL : documents analysés + petit état partagé site/worker."""
import atexit
import contextvars
import datetime as dt
import functools
import hashlib
import os
import pathlib
import re
import secrets
import threading
import time
import weakref
from collections import deque
from contextlib import contextmanager, nullcontext

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from psycopg import sql
from psycopg.types.json import Jsonb

from claunote import jsonrapide, modele_sens
from claunote.duel import DECOMPTE, EXPIRE_INVITATION, REVELATION

jsonrapide.installer_psycopg()   # colonnes json/jsonb lues et écrites par orjson

# Schéma de la base : fichiers migrations/00NN_quoi.sql, chacun appliqué UNE fois (table schema_migrations), dans
# l'ordre, sous verrou (le site et le worker démarrent ensemble). Puis migrations/entretien.sql à chaque démarrage.
# Voir migrations/README.md : une migration n'enlève jamais rien (retour arrière d'une mise à jour sans danger).
MIGRATIONS = pathlib.Path(__file__).resolve().parent / "migrations"
VERROU_MIGRATIONS = 20261117   # même verrou que l'ancien schéma rejoué : jamais deux mises à jour de la base à la fois
NOM_MIGRATION = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def migrations() -> list[tuple[int, str, str]]:
    """(numéro, nom du fichier, SQL) de toutes les migrations du code, dans l'ordre."""
    liste = []
    for f in sorted(MIGRATIONS.glob("*.sql")):
        m = NOM_MIGRATION.match(f.name)
        if m:
            liste.append((int(m.group(1)), f.name, f.read_text(encoding="utf-8")))
    numeros = [n for n, _, _ in liste]
    if numeros != list(range(1, len(numeros) + 1)):
        raise RuntimeError(f"migrations mal numérotées : {numeros}")
    return liste


def version_code() -> int:
    """Dernière migration connue de ce code."""
    return len(migrations())


CHAMPS = {"nom", "statut", "titre", "niveau", "matiere", "type", "chapitre", "date_doc",
          "mots_cles", "resume", "transcription", "confiance", "erreur", "kdrive_md_id", "origine", "note",
          "variante_kdrive_id", "variante_nom", "essais", "modele", "avis", "relire", "a_ranger",
          "tags", "tags_le", "tags_manuels"}


# Requêtes à morceaux (A3) : jamais de f-string ni de concaténation de texte dans une requête. Le gabarit est écrit
# dans le code ; les morceaux sont des sql.SQL de constantes du code, des sql.Identifier (noms de colonnes ou de tables
# vérifiés contre une liste) ou des sql.Literal. tests/test_requetes_sures.py refuse toute autre forme.
def _q(gabarit: str, **morceaux) -> sql.Composed:
    return sql.SQL(gabarit).format(**morceaux)


def _colonnes(cles, modele: str = "{} = %s", sep: str = ", ") -> sql.Composed:
    """« a = %s, b = %s » (ou un autre modèle) avec des noms de colonnes cités : sql.Identifier, jamais du texte."""
    return sql.SQL(sep).join(sql.SQL(modele).format(sql.Identifier(k)) for k in cles)


def _et(conditions) -> sql.Composed:
    """Conditions (déjà sql.SQL/Composed) jointes par AND."""
    return sql.SQL(" AND ").join(conditions)


_VIDE = sql.SQL("")


_pool: ConnectionPool | None = None
_verrou = threading.Lock()
_rendues: dict[int, float] = {}   # connexion → moment où elle est revenue dans le pool
PREPARER_APRES = 2                # une requête déjà faite 2 fois sur une connexion y est préparée (analysée une seule fois)
VERIFIER_APRES = 30.0             # secondes de repos avant de revérifier une connexion


class _Pile(deque):
    """La dernière connexion rendue est la première reprise : elle a déjà le bon compte et ses requêtes préparées.
    (Le pool les fait tourner : après une pointe, chaque requête d'une page tombait sur une connexion froide.)"""
    popleft = deque.pop


class _Reserve(ConnectionPool):
    """`_pool` est la file interne de psycopg-pool (version fixée dans requirements.txt) ; si elle change de nom,
    on retrouve simplement la rotation d'origine."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, open=False, **kwargs)
        self._pool = _Pile(getattr(self, "_pool", ()))
        self.open()


def _rendue(conn):
    _rendues[id(conn)] = time.monotonic()


def _verifier(conn):
    """Un aller-retour de vérification seulement pour une connexion restée au repos (base redémarrée,
    coupure réseau) : pas avant chacune des dizaines de requêtes d'une page."""
    if time.monotonic() - _rendues.get(id(conn), 0.0) > VERIFIER_APRES:
        ConnectionPool.check_connection(conn)


# Compte pour lequel on travaille : (id, tout voir). None : le worker, le démarrage, les pages sans connexion,
# qui voient tout. Posé par le site à chaque requête connectée et par le worker le temps d'un travail.
_compte: contextvars.ContextVar[tuple[int, bool] | None] = contextvars.ContextVar("compte", default=None)
_partages: contextvars.ContextVar[bool] = contextvars.ContextVar("partages", default=False)
# « Voir en tant que » (apercu.py) : les requêtes faites au nom du compte regardé ne peuvent rien écrire
_lecture_seule: contextvars.ContextVar[bool] = contextvars.ContextVar("lecture_seule", default=False)
_etat_connexion: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()   # connexion → contexte déjà posé


@contextmanager
def pour_compte(compte_id: int | None, tout_voir: bool = False):
    """Le temps du bloc, la base ne montre (et ne laisse écrire) que les données de ce compte."""
    jeton = _compte.set((int(compte_id), bool(tout_voir)) if compte_id is not None else None)
    try:
        yield
    finally:
        _compte.reset(jeton)


def sans_compte():
    """Le temps du bloc, toutes les données (travail interne : connexion, alertes, comptes)."""
    return pour_compte(None)


def compte_actuel() -> int | None:
    ctx = _compte.get()
    return ctx[0] if ctx else None


def contexte_compte() -> tuple:
    """(compte et « Tout voir », partages) : ce dont dépend le résultat des requêtes, pour ranger un cache en mémoire."""
    return _compte.get(), _partages.get()


@contextmanager
def partages():
    """Le temps du bloc, la base montre en plus, en lecture seule, ce que les autres comptes ont rendu public."""
    jeton = _partages.set(True)
    try:
        yield
    finally:
        _partages.reset(jeton)


@contextmanager
def lecture_seule():
    """Le temps du bloc, la base refuse toute écriture faite au nom du compte (pas le travail interne sans compte)."""
    jeton = _lecture_seule.set(True)
    try:
        yield
    finally:
        _lecture_seule.reset(jeton)


def en_lecture_seule() -> bool:
    return _lecture_seule.get() and _compte.get() is not None


# --- Mémoire d'une requête : une page demande plusieurs fois la même chose (« y a-t-il d'autres comptes ? », la liste
# des matières, les contrôles à venir), depuis le menu, la page et ses morceaux. Le temps d'UNE requête GET du site, la
# réponse est gardée ; elle meurt avec la requête, n'est jamais partagée entre deux requêtes ni entre deux comptes (la
# clé porte le contexte complet : compte, « Tout voir », partages), et la moindre écriture la vide. Hors d'une requête GET
# (worker, action), elle n'existe pas : tout est lu en base.
_memoire: contextvars.ContextVar[dict | None] = contextvars.ContextVar("memoire_requete", default=None)
MEMOIRE_MAX = 5.0   # secondes : une requête qui dure (téléchargement…) relit la base


@contextmanager
def memoire_requete():
    jeton = _memoire.set({"": time.monotonic()})
    try:
        yield
    finally:
        _memoire.reset(jeton)


def _memoire_vive() -> dict | None:
    m = _memoire.get()
    return m if m is not None and time.monotonic() - m[""] < MEMOIRE_MAX else None


def _cle_memoire(nom: str, args: tuple, kwargs: dict) -> tuple:
    return nom, args, tuple(sorted(kwargs.items())), contexte_compte()


def _copie(v):
    """Copie rendue à chaque appel : une page qui complète ses lignes ne change pas celles de la suivante."""
    if isinstance(v, list):
        return [dict(x) if isinstance(x, dict) else x for x in v]
    return dict(v) if isinstance(v, dict) else v


def une_fois(f):
    """Lecture faite une seule fois par requête du site (voir memoire_requete)."""
    @functools.wraps(f)
    def lue(*args, **kwargs):
        m = _memoire_vive()
        if m is None:
            return f(*args, **kwargs)
        cle = _cle_memoire(f.__name__, args, kwargs)
        try:
            hash(cle)
        except TypeError:   # une liste parmi les arguments : lue sans mémoire
            return f(*args, **kwargs)
        if cle not in m:
            v = f(*args, **kwargs)
            m[cle] = v
        else:
            v = m[cle]
        return _copie(v)
    return lue


def _poser(nom: str, valeur, *args, **kwargs):
    """Réponse déjà connue (lue avec d'autres, voir precharger_pastilles) : la fonction `nom` ne relira pas la base."""
    m = _memoire_vive()
    if m is not None:
        m[_cle_memoire(nom, args, kwargs)] = valeur


_ECRITURE = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE)\b", re.I)


def _lecture_simple(requete) -> bool:
    """Requête qui ne change rien dans la base, d'après ses premiers mots ; dans le doute, non."""
    texte = requete if isinstance(requete, str) else requete.as_string() if isinstance(requete, sql.Composable) else ""
    debut = texte.lstrip()[:7].upper()
    return debut.startswith(("SELECT", "SET ", "RESET", "SHOW")) or (debut.startswith("WITH") and not _ECRITURE.search(texte))


class Curseur(psycopg.Cursor):
    """Curseur de tout le site : une écriture vide la mémoire de la requête en cours."""
    def execute(self, query, params=None, **options):
        m = _memoire.get()
        if m is None or len(m) == 1 or _lecture_simple(query):
            return super().execute(query, params, **options)
        try:
            return super().execute(query, params, **options)
        finally:
            _vider_memoire(m)

    def executemany(self, query, params_seq, **options):
        try:
            return super().executemany(query, params_seq, **options)
        finally:
            _vider_memoire(_memoire.get())


def _vider_memoire(m: dict | None):
    for cle in [k for k in m or () if k]:
        m.pop(cle, None)


def _appliquer_compte(conn):
    voulu = _compte.get()
    if voulu is not None:
        voulu = (*voulu, _partages.get(), _lecture_seule.get())
    if _etat_connexion.get(conn, ()) == voulu:
        return
    if voulu is None:
        conn.execute("RESET ROLE; RESET claunote.compte; RESET claunote.tout; RESET claunote.partages; "
                     "RESET default_transaction_read_only")
    else:
        # Entiers uniquement (jamais de texte venu d'une requête) : pas d'injection possible
        conn.execute(_q("SET ROLE claunote_compte; SET claunote.compte = {compte}; "
                        "SET claunote.tout = {tout}; SET claunote.partages = {partages}; "
                        "SET default_transaction_read_only = {lecture}",
                        compte=sql.Literal(str(int(voulu[0]))), tout=sql.Literal("1" if voulu[1] else "0"),
                        partages=sql.Literal("1" if voulu[2] else "0"), lecture=sql.SQL("on" if voulu[3] else "off")))
    _etat_connexion[conn] = voulu


@contextmanager
def connect():
    """Connexion prise dans un pool : en ouvrir une coûte ~10 ms (authentification), et une page en fait plusieurs."""
    global _pool
    if _pool is None:
        with _verrou:
            if _pool is None:
                # jit=off : la compilation LLVM de PostgreSQL (activée par défaut dans l'image pgvector) se déclenche sur
                # les requêtes estimées chères (comptes des sources, recherches) et coûte 50 à 300 ms à chacune pour
                # des requêtes qui en durent quelques-unes : jamais rentable pour un site, encore moins sur 4 vCPU
                _pool = _Reserve(os.environ["DATABASE_URL"], min_size=1, max_size=12,
                                 kwargs={"row_factory": dict_row, "autocommit": True, "options": "-c jit=off",
                                         "cursor_factory": Curseur, "prepare_threshold": PREPARER_APRES},
                                 check=_verifier, reset=_rendue)
    with _pool.connection() as c:
        _appliquer_compte(c)
        yield c


def fermer():
    """À la sortie : sans ça, le pool attend 5 s par connexion ouverte (arrêt du worker ralenti)."""
    if _pool is not None:
        _pool.close()


atexit.register(fermer)


def init() -> list[str]:
    """Met la base à jour : migrations pas encore appliquées (une transaction chacune), puis l'entretien.
    Rend les noms des migrations appliquées. Une base plus récente que le code (retour arrière d'une mise à jour) :
    rien n'est défait, c'est noté (etat « schema_en_avance ») ; les migrations n'enlèvent jamais rien."""
    connues = migrations()
    appliquees = []
    with sans_compte(), connect() as c:
        with c.transaction():
            c.execute("SELECT pg_advisory_xact_lock(%s)", (VERROU_MIGRATIONS,))
            c.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                             version     INT PRIMARY KEY,
                             nom         TEXT NOT NULL,
                             empreinte   TEXT NOT NULL,             -- sha256 du fichier appliqué
                             applique_le TIMESTAMPTZ NOT NULL DEFAULT now())""")
            faites = {r["version"] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
        for numero, nom, texte in connues:
            if numero in faites:
                continue
            with c.transaction():
                c.execute("SELECT pg_advisory_xact_lock(%s)", (VERROU_MIGRATIONS,))
                if c.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (numero,)).fetchone():
                    continue   # l'autre service vient de l'appliquer
                for _ in range(2 if numero == 1 else 1):   # le socle : deux passages (voir 0001_socle.sql)
                    c.execute(texte)
                c.execute("INSERT INTO schema_migrations (version, nom, empreinte) VALUES (%s, %s, %s)",
                          (numero, nom, hashlib.sha256(texte.encode()).hexdigest()))
            appliquees.append(nom)
        with c.transaction():
            c.execute("SELECT pg_advisory_xact_lock(%s)", (VERROU_MIGRATIONS,))
            c.execute((MIGRATIONS / "entretien.sql").read_text(encoding="utf-8"))
            base = c.execute("SELECT coalesce(max(version), 0) AS v FROM schema_migrations").fetchone()["v"]
            en_avance = str(base) if base > len(connues) else None
            c.execute("INSERT INTO etat (cle, valeur) VALUES ('schema_en_avance', %s) "
                      "ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur", (en_avance,))
    return appliquees


def version_base() -> int:
    with sans_compte(), connect() as c:
        try:
            return c.execute("SELECT coalesce(max(version), 0) AS v FROM schema_migrations").fetchone()["v"]
        except psycopg.errors.UndefinedTable:
            return 0


def creer(kdrive_id: int, nom: str) -> int:
    with connect() as c:
        return c.execute(
            "INSERT INTO documents (kdrive_id, nom) VALUES (%s, %s) "
            "ON CONFLICT (kdrive_id) DO UPDATE SET nom = EXCLUDED.nom RETURNING id",
            (kdrive_id, nom)).fetchone()["id"]


# Écriture seulement si le document attend toujours ce travail : pendant l'appel à l'IA, l'élève l'a peut-être classé
ATTEND = {"relire": sql.SQL(" AND relire"), "reclasser": sql.SQL(" AND statut = 'reclasser'"), None: sql.SQL("")}


def maj(doc_id: int, si: str | None = None, **champs) -> bool:
    """`si` (ATTEND) : n'écrit que si le document attend toujours ce travail. Faux si rien n'a été écrit."""
    inconnus = set(champs) - CHAMPS
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    cols = _colonnes(champs)
    with connect() as c:
        return c.execute(_q("UPDATE documents SET {cols}, maj_le = now() WHERE id = %s{si}", cols=cols, si=ATTEND[si]),
                         (*champs.values(), doc_id)).rowcount > 0


def document(doc_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE id = %s", (doc_id,)).fetchone()


def bibliotheque():
    """Nombre de documents classés par niveau / matière / type."""
    with connect() as c:
        return c.execute(
            "SELECT niveau, matiere, type, count(*) AS n FROM documents WHERE statut = 'classe' "
            "GROUP BY niveau, matiere, type ORDER BY matiere, type").fetchall()


def liste(niveau: str, matiere: str, type_: str = "", tag: str = ""):
    """Cours classés d'une matière : d'un type (vide : tous), et d'un tag s'il est donné."""
    with connect() as c:
        return c.execute(
            "SELECT id, titre, nom, chapitre, date_doc, type, tags FROM documents "
            "WHERE statut = 'classe' AND niveau = %(niveau)s AND matiere = %(matiere)s "
            "AND (%(type)s = '' OR type = %(type)s) AND (%(tag)s = '' OR tags @> ARRAY[%(tag)s]) "
            "ORDER BY date_doc DESC NULLS LAST, cree_le DESC",
            {"niveau": niveau, "matiere": matiere, "type": type_ or "", "tag": tag or ""}).fetchall()


# --- Tags des cours (tags.py) --------------------------------------------------

def tags_matiere(niveau: str | None, matiere: str, type_: str = "") -> list[dict]:
    """Tags d'une matière (cours classés du compte, ou visibles avec partages()), les plus utilisés d'abord."""
    with connect() as c:
        return c.execute(
            """SELECT t AS tag, count(*) AS n FROM documents, unnest(tags) AS t
               WHERE statut = 'classe' AND niveau IS NOT DISTINCT FROM %(niveau)s AND matiere = %(matiere)s
                 AND (%(type)s = '' OR type = %(type)s)
               GROUP BY t ORDER BY n DESC, lower(t)""",
            {"niveau": niveau, "matiere": matiere, "type": type_ or ""}).fetchall()


def tags_du_compte() -> list[str]:
    """Tous les tags du compte, pour les reconnaître dans une question posée sans matière."""
    with connect() as c:
        return [r["t"] for r in c.execute(
            _q("SELECT DISTINCT t FROM documents, unnest(tags) AS t WHERE statut = 'classe' AND {compte}",
               compte=_du_compte("documents"))
        ).fetchall()]


def poser_tags(doc_id: int, tags: list[str], manuel: bool = True) -> bool:
    """Tags d'un cours. À la main : l'IA ne les remplacera plus. Faux si le cours n'est pas à ce compte."""
    with connect() as c:
        r = c.execute("UPDATE documents SET tags = %s, tags_le = now(), tags_manuels = %s, maj_le = now() "
                      "WHERE id = %s AND (claunote_compte() IS NULL OR compte_id = claunote_compte()) RETURNING id",
                      (tags, manuel, doc_id)).fetchone()
        return r is not None


def renommer_tag(niveau: str | None, matiere: str, ancien: str, nouveau: str | None) -> int:
    """Renomme (ou fusionne avec un tag existant, ou retire si `nouveau` est vide) un tag dans toute une matière,
    ses cours à lui seulement. Renvoie le nombre de cours touchés."""
    with connect() as c:
        rows = c.execute(
            """SELECT id, tags FROM documents
               WHERE statut = 'classe' AND niveau IS NOT DISTINCT FROM %s AND matiere = %s AND tags @> ARRAY[%s]
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere, ancien)).fetchall()
        for r in rows:
            garde, vus = [], set()
            for t in r["tags"]:
                t = (nouveau or None) if t == ancien else t
                if t and t.lower() not in vus:
                    vus.add(t.lower())
                    garde.append(t)
            c.execute("UPDATE documents SET tags = %s, maj_le = now() WHERE id = %s", (garde, r["id"]))
        return len(rows)


def reproposer_tags(niveau: str | None, matiere: str) -> int:
    """« Reproposer par l'IA » : les cours de la matière dont les tags n'ont pas été choisis à la main repassent
    dans la file du worker (leurs tags actuels restent affichés d'ici là)."""
    with connect() as c:
        return c.execute(
            """UPDATE documents SET tags_le = NULL WHERE statut = 'classe' AND NOT tags_manuels
                 AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere)).rowcount


def nb_sans_tags(niveau: str | None, matiere: str) -> int:
    with connect() as c:
        return c.execute(
            """SELECT count(*) AS n FROM documents WHERE statut = 'classe' AND tags_le IS NULL
                 AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())""",
            (niveau, matiere)).fetchone()["n"]


def matieres_a_etiqueter(limite: int = 20) -> list[dict]:
    """Travail interne (worker) : (compte, année, matière) qui ont des cours classés jamais passés par l'IA."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT compte_id, niveau, matiere, count(*) AS n FROM documents
               WHERE statut = 'classe' AND tags_le IS NULL AND matiere IS NOT NULL
               GROUP BY compte_id, niveau, matiere ORDER BY min(maj_le) LIMIT %s""", (limite,)).fetchall()


def cours_a_etiqueter(niveau: str | None, matiere: str, limite: int) -> list[dict]:
    """Cours du compte en cours encore sans passage de l'IA, sans leur transcription (l'IA lit titre et résumé)."""
    with connect() as c:
        return c.execute(
            """SELECT id, nom, titre, chapitre, type, mots_cles, resume FROM documents
               WHERE statut = 'classe' AND tags_le IS NULL AND niveau IS NOT DISTINCT FROM %s AND matiere = %s
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte())
               ORDER BY id LIMIT %s""", (niveau, matiere, limite)).fetchall()


def tags_proposes(tags: dict[int, list[str]], ids: list[int]):
    """Réponse de l'IA : chaque cours du lot est marqué passé (même sans tag trouvé : pas redemandé en boucle) ;
    un cours dont les tags ont été choisis à la main entre-temps les garde."""
    with connect() as c:
        for i in ids:
            if i in tags:
                c.execute("UPDATE documents SET tags = %s, tags_le = now() WHERE id = %s AND NOT tags_manuels",
                          (tags[i], i))
            else:
                c.execute("UPDATE documents SET tags_le = now() WHERE id = %s", (i,))


def _documents_trouves(c, q: str) -> list[int] | None:
    """Documents dont le texte contient la recherche, tous comptes confondus, trouvés par l'index (sans la règle) ;
    None pour le travail interne (déjà sans règle). La requête qui suit, sous la règle du compte, ne garde que ce
    qu'il peut lire (ses cours et les partages) : sous la règle, la base relisait le texte de chaque cours."""
    if _compte.get() is None:
        return None
    with _ids_sans_rls(c):
        ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE recherche @@ websearch_to_tsquery('french', %s) "
                                          "LIMIT %s", (q, DOCUMENTS_TROUVES_MAX + 1)).fetchall()]
    # Mot présent presque partout : lire la table sous la règle reste le plus court (rien n'est limité, tout est montré)
    return None if len(ids) > DOCUMENTS_TROUVES_MAX else ids


DOCUMENTS_TROUVES_MAX = 500   # au-delà, la recherche passe par la lecture de la table (index inutile)


def recherche(q: str, limite: int = 30, decalage: int = 0):
    with connect() as c:
        ids = _documents_trouves(c, q)
        return c.execute(
            _q("""SELECT id, titre, nom, niveau, matiere, type, statut, compte_id, tags,
                      ts_headline('french', coalesce(transcription, ''), requete,
                                  'MaxFragments=2, MaxWords=25, MinWords=8') AS extrait
               FROM documents, websearch_to_tsquery('french', %s) AS requete
               WHERE recherche @@ requete{ids}
               ORDER BY ts_rank(recherche, requete) DESC, id DESC LIMIT %s OFFSET %s""", ids=sql.SQL(" AND id = ANY(%s)" if ids is not None else "")),
            (q, *([ids] if ids is not None else []), limite, decalage)).fetchall()


def recherche_total(q: str) -> int:
    """Combien de documents contiennent tous les mots (la page n'en montre qu'une partie à la fois)."""
    with connect() as c:
        ids = _documents_trouves(c, q)
        return c.execute(_q("SELECT count(*) AS n FROM documents WHERE recherche @@ websearch_to_tsquery('french', %s){ids}",
                            ids=sql.SQL(" AND id = ANY(%s)" if ids is not None else "")),
                         (q, *([ids] if ids is not None else []))).fetchone()["n"]


# Ce qui attend le compte connecté lui-même : même avec « Tout voir », l'admin ne range pas les dépôts des autres
A_MOI = "(claunote_compte() IS NULL OR compte_id = claunote_compte())"


def a_verifier(limite: int = 50):
    """Les plus anciens d'abord, par pages : sans la transcription (la page ne l'affiche pas, et elle peut
    peser plusieurs Mo pour des centaines de documents). `total` : combien il y en a en tout."""
    with connect() as c:
        return c.execute(
            _q("""SELECT id, nom, titre, statut, niveau, matiere, type, confiance, note, erreur, modele, origine, cree_le,
                      kdrive_id, count(*) OVER (PARTITION BY statut = 'erreur') AS total
               FROM documents WHERE statut IN ('a_verifier', 'erreur') AND {A_MOI} ORDER BY cree_le LIMIT %s""", A_MOI=sql.SQL(A_MOI)),
            (limite,)).fetchall()


def a_verifier_ailleurs() -> list[dict]:
    """« Tout voir » : combien attendent chez chaque autre compte (c'est à eux de les ranger)."""
    with connect() as c:
        return c.execute(
            """SELECT d.compte_id, coalesce(nullif(k.nom, ''), k.identifiant) AS qui, count(*) AS n
               FROM documents d JOIN comptes k ON k.id = d.compte_id
               WHERE d.statut IN ('a_verifier', 'erreur') AND d.compte_id IS DISTINCT FROM claunote_compte()
               GROUP BY d.compte_id, qui ORDER BY n DESC""").fetchall()


@une_fois
def nb_documents() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE statut = 'classe'").fetchone()["n"]


@une_fois
def nb_a_verifier() -> int:
    with connect() as c:
        return c.execute(_q("SELECT count(*) AS n FROM documents WHERE statut IN ('a_verifier', 'erreur') "
                            "AND {A_MOI}", A_MOI=sql.SQL(A_MOI))).fetchone()["n"]


# --- Organiser (actions de masse) ---------------------------------------------

STATUTS = {"classe": "Classé", "a_verifier": "À vérifier", "hors_cours": "Hors cours", "reclasser": "Reclassement IA",
           "erreur": "Erreur", "nouveau": "En analyse"}
CHAMPS_MASSE = {"statut", "niveau", "matiere", "type"}
SANS_ANNEE = "-"


def _filtres(du=None, au=None, niveau: str = "", matiere: str = "", type_: str = "", statut: str = "",
             texte: str = "") -> tuple[sql.Composable, list]:
    """Clause WHERE des filtres de la page Organiser ; `du`/`au` portent sur la date d'ajout."""
    conditions, params = [], []
    for condition, valeur in (("cree_le >= %s", du), ("cree_le <= %s", au), ("matiere = %s", matiere or None),
                              ("type = %s", type_ or None), ("statut = %s", statut or None)):
        if valeur is not None:
            conditions.append(sql.SQL(condition))
            params.append(valeur)
    if niveau == SANS_ANNEE:
        conditions.append(sql.SQL("niveau IS NULL"))
    elif niveau:
        conditions.append(sql.SQL("niveau = %s"))
        params.append(niveau)
    if texte.strip():
        conditions.append(sql.SQL("(nom ILIKE %s OR titre ILIKE %s OR origine ILIKE %s)"))
        params += [f"%{texte.strip()}%"] * 3
    return (_et(conditions) if conditions else sql.SQL("true")), params


def organiser(filtres: dict, limite: int = 25, decalage: int = 0) -> tuple[list, int]:
    """Une page de documents filtrés, et le nombre total de résultats."""
    where, params = _filtres(**filtres)
    with connect() as c:
        total = c.execute(_q("SELECT count(*) AS n FROM documents WHERE {where}", where=where), params).fetchone()["n"]
        docs = c.execute(
            _q("""SELECT id, nom, titre, statut, niveau, matiere, type, origine, cree_le, a_ranger, erreur
                FROM documents WHERE {where} ORDER BY cree_le DESC, id DESC LIMIT %s OFFSET %s""", where=where),
            (*params, limite, decalage)).fetchall()
    return docs, total


def ids_filtres(filtres: dict) -> list[int]:
    """Tous les documents d'un filtre (« appliquer à tous les résultats »)."""
    where, params = _filtres(**filtres)
    with connect() as c:
        return [r["id"] for r in c.execute(_q("SELECT id FROM documents WHERE {where}", where=where), params).fetchall()]


def maj_masse(ids: list[int], **champs) -> int:
    """Change plusieurs documents d'un coup ; le worker les déplace ensuite dans kDrive."""
    inconnus = set(champs) - CHAMPS_MASSE
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    if not ids or not champs:
        return 0
    cols = _colonnes(champs)
    with connect() as c:
        # Un classement choisi à la main est sûr. Un document en analyse n'est pas touché ;
        # un document en erreur peut être classé à la main, mais pas par l'IA (pas de transcription).
        exclus = ["nouveau", "erreur"] if champs.get("statut") == "reclasser" else ["nouveau"]
        return c.execute(
            _q("""UPDATE documents SET {cols}, a_ranger = true, maj_le = now(),
                  confiance = CASE WHEN %s THEN 1.0 ELSE confiance END, note = NULL,
                  relire = relire AND NOT %s
                WHERE id = ANY(%s) AND NOT (statut = ANY(%s))""", cols=cols),
            (*champs.values(), champs.get("statut") != "reclasser", champs.get("statut") != "reclasser", ids,
             exclus)).rowcount


def completer_classement(ids: list[int]) -> int:
    """Après un changement de masse : un document complet devient classé, sinon à vérifier."""
    with connect() as c:
        return c.execute(
            """UPDATE documents SET statut = CASE WHEN niveau IS NOT NULL AND matiere IS NOT NULL
                                                   AND type IS NOT NULL THEN 'classe' ELSE 'a_verifier' END,
                                    erreur = NULL
               WHERE id = ANY(%s) AND statut IN ('classe', 'a_verifier', 'erreur')""", (ids,)).rowcount


def reessayer_erreurs() -> int:
    """Remet les documents en erreur du compte dans la file d'analyse (pas ceux des autres, même avec « Tout voir »)."""
    with connect() as c:
        return c.execute(_q("UPDATE documents SET statut = 'nouveau', erreur = NULL WHERE statut = 'erreur' "
                            "AND {A_MOI}", A_MOI=sql.SQL(A_MOI))).rowcount


def supprimer(doc_id: int):
    with connect() as c:
        c.execute("DELETE FROM documents WHERE id = %s", (doc_id,))


def mettre_a_la_corbeille(kdrive_ids: list[int]):
    """Fichiers kDrive à supprimer : le worker s'en charge, et réessaie tant que kDrive est en panne."""
    with connect() as c:
        for i in kdrive_ids:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (i,))


def corbeille(limite: int = 50) -> list[int]:
    with connect() as c:
        # le > now() : retenu par « Récemment supprimés » (supprimes.py) tant qu'on peut encore le restaurer
        return [r["kdrive_id"] for r in c.execute("SELECT kdrive_id FROM kdrive_corbeille WHERE le <= now() "
                                                  "ORDER BY le LIMIT %s",
                                                  (limite,)).fetchall()]


def corbeille_faite(kdrive_id: int):
    with connect() as c:
        c.execute("DELETE FROM kdrive_corbeille WHERE kdrive_id = %s", (kdrive_id,))


def a_reclasser(limite: int):
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE statut = 'reclasser' ORDER BY essais, maj_le LIMIT %s",
                         (limite,)).fetchall()


def a_ranger():
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE a_ranger AND statut <> 'reclasser' ORDER BY id").fetchall()


def marquer_a_ranger(ids: list[int], valeur: bool = True):
    with connect() as c:
        c.execute("UPDATE documents SET a_ranger = %s WHERE id = ANY(%s)", (valeur, ids))


def hors_cours(limite: int | None = 100):
    with connect() as c:
        return c.execute("SELECT id, nom, titre, resume, date_doc, cree_le, origine, count(*) OVER () AS total "
                         "FROM documents WHERE statut = 'hors_cours' "
                         "ORDER BY date_doc DESC NULLS LAST, cree_le DESC LIMIT %s", (limite,)).fetchall()


def nb_hors_cours() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE statut = 'hors_cours'").fetchone()["n"]


@une_fois
def matieres() -> list[str]:
    with connect() as c:
        rows = c.execute("SELECT DISTINCT matiere FROM documents WHERE matiere IS NOT NULL ORDER BY 1").fetchall()
        return [r["matiere"] for r in rows]


def matieres_par_annee() -> list[dict]:
    """Documents par année et matière (tous statuts sauf hors cours), pour repérer les doublons."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM documents WHERE niveau IS NOT NULL "
                         "AND matiere IS NOT NULL AND statut <> 'hors_cours' GROUP BY niveau, matiere "
                         "ORDER BY niveau, matiere").fetchall()


def matieres_distinctes() -> dict[str, set[frozenset]]:
    """{année: paires de noms de matières laissées telles quelles}."""
    with connect() as c:
        rows = c.execute("SELECT niveau, a, b FROM matieres_distinctes").fetchall()
    d: dict[str, set[frozenset]] = {}
    for r in rows:
        d.setdefault(r["niveau"], set()).add(frozenset((r["a"], r["b"])))
    return d


def garder_distinctes(niveau: str, noms: list[str]) -> int:
    """Ces matières de cette année restent séparées : plus de proposition de fusion entre elles."""
    noms = sorted(set(noms))
    paires = [(a, b) for i, a in enumerate(noms) for b in noms[i + 1:]]
    with connect() as c, c.transaction():
        for a, b in paires:
            c.execute("INSERT INTO matieres_distinctes (niveau, a, b) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (niveau, a, b))
    return len(paires)


def oublier_distinctes() -> int:
    with connect() as c:
        return c.execute(_q("DELETE FROM matieres_distinctes WHERE {A_MOI}", A_MOI=sql.SQL(A_MOI))).rowcount


def titres_par_matiere(par_matiere: int = 4) -> dict[tuple, list[str]]:
    """Quelques titres de cours par (année, matière), pour que l'IA comprenne ce que recouvre chaque nom."""
    with connect() as c:
        rows = c.execute(
            """SELECT niveau, matiere, titre FROM (
                 SELECT niveau, matiere, coalesce(titre, nom) AS titre,
                        row_number() OVER (PARTITION BY niveau, matiere ORDER BY cree_le DESC) AS rang
                 FROM documents WHERE niveau IS NOT NULL AND matiere IS NOT NULL AND statut <> 'hors_cours') t
               WHERE rang <= %s""", (par_matiere,)).fetchall()
    titres: dict[tuple, list[str]] = {}
    for r in rows:
        titres.setdefault((r["niveau"], r["matiere"]), []).append(r["titre"])
    return titres


def fusionner_matieres(niveau: str, anciennes: list[str], nouvelle: str) -> int:
    """Une seule matière pour une année : cours, notes, révisions, conversations et souvenirs de l'IA renommés ; le
    worker déplace les fichiers. Seulement ses données : même en « Tout voir », l'admin ne range pas chez les autres."""
    anciennes = [m for m in anciennes if m != nouvelle]
    if not anciennes:
        return 0
    with connect() as c, c.transaction():
        moi = sql.SQL(A_MOI)
        n = c.execute(_q("""UPDATE documents SET matiere = %s, maj_le = now(), a_ranger = (statut = 'classe' OR a_ranger)
                            WHERE niveau = %s AND matiere = ANY(%s) AND statut <> 'nouveau' AND {moi}""", moi=moi),
                      (nouvelle, niveau, anciennes)).rowcount
        # kdrive_copie_le vidé : la copie .md change de dossier, sans faire passer la note pour modifiée
        c.execute(_q("UPDATE notes SET matiere = %s, kdrive_copie_le = NULL "
                     "WHERE niveau = %s AND matiere = ANY(%s) AND {moi}", moi=moi), (nouvelle, niveau, anciennes))
        c.execute(_q("UPDATE revisions SET matiere = %s WHERE niveau = %s AND matiere = ANY(%s) AND {moi}", moi=moi),
                  (nouvelle, niveau, anciennes))
        c.execute(_q("UPDATE conversations SET matiere = %s WHERE niveau = %s AND matiere = ANY(%s) AND {moi}", moi=moi),
                  (nouvelle, niveau, anciennes))
        # Les souvenirs n'ont pas d'année : renommés seulement si aucune autre année ne garde l'ancien nom. La moyenne
        # des quiz (clé tirée du nom de la matière) est retirée : le prochain quiz la recalcule sous le nouveau nom.
        plus_utilise = sql.SQL("s.matiere = ANY(%s) AND (claunote_compte() IS NULL OR s.compte_id = claunote_compte()) "
                               "AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.compte_id = s.compte_id "
                               "AND d.matiere = s.matiere AND d.statut <> 'nouveau')")
        c.execute(_q("DELETE FROM souvenirs s WHERE starts_with(s.cle, 'quiz-matiere:') AND NOT s.epingle AND {plus_utilise}",
                     plus_utilise=plus_utilise), (anciennes,))
        c.execute(_q("UPDATE souvenirs s SET matiere = %s WHERE {plus_utilise}", plus_utilise=plus_utilise),
                  (nouvelle, anciennes))
        _poser_regles(c, niveau, anciennes, nouvelle)
        # Une matière publique le reste sous son nouveau nom
        c.execute(_q("""INSERT INTO matieres_publiques (compte_id, niveau, matiere)
                        SELECT DISTINCT compte_id, niveau, %s FROM matieres_publiques
                        WHERE niveau = %s AND matiere = ANY(%s) AND {moi} ON CONFLICT DO NOTHING""", moi=moi),
                  (nouvelle, niveau, anciennes))
        c.execute(_q("DELETE FROM matieres_publiques WHERE niveau = %s AND matiere = ANY(%s) AND {moi}", moi=moi),
                  (niveau, anciennes))
    return n


def _poser_regles(c, niveau: str, anciennes: list[str], nouvelle: str):
    """Les prochains documents nommés comme une ancienne matière iront dans la nouvelle (et les règles
    qui menaient à une ancienne mènent maintenant à la nouvelle)."""
    moi = sql.SQL(A_MOI)
    c.execute(_q("UPDATE matieres_regles SET cible = %s, le = now() WHERE niveau = %s AND cible = ANY(%s) AND {moi}", moi=moi),
              (nouvelle, niveau, anciennes))
    for a in anciennes:
        c.execute("""INSERT INTO matieres_regles (niveau, source, cible) VALUES (%s, %s, %s)
                     ON CONFLICT (compte_id, niveau, source) DO UPDATE SET cible = EXCLUDED.cible, le = now()""",
                  (niveau, a, nouvelle))
    c.execute(_q("DELETE FROM matieres_regles WHERE niveau = %s AND source = %s AND {moi}", moi=moi), (niveau, nouvelle))


def matieres_regles() -> dict[tuple, str]:
    """{(année, nom donné par l'IA): matière où le ranger}."""
    with connect() as c:
        return {(r["niveau"], r["source"]): r["cible"]
                for r in c.execute("SELECT niveau, source, cible FROM matieres_regles").fetchall()}


def supprimer_regle(niveau: str, source: str) -> int:
    with connect() as c:
        return c.execute(_q("DELETE FROM matieres_regles WHERE niveau = %s AND source = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)),
                         (niveau, source)).rowcount


# --- Formations et référentiels (formations.py) --------------------------------------

def formations() -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM formations ORDER BY niveau").fetchall()


def formations_actuelles() -> list[str]:
    """Pour les actualités : la formation de l'année la plus avancée de chaque compte visible (le sien, pour le
    fil d'un compte ; tous pour le travail interne), l'intitulé officiel s'il est connu ; les admins d'abord."""
    from claunote import cursus
    ordre = cursus.codes()   # années du cursus défini par l'admin, dans l'ordre
    with connect() as c:
        lignes = c.execute("""SELECT f.compte_id, f.niveau, f.nom, f.referentiel->>'formation' AS officiel,
                                     coalesce(k.role = 'admin', false) AS admin
                              FROM formations f LEFT JOIN comptes k ON k.id = f.compte_id""").fetchall()
    meilleures = {}
    for f in lignes:
        rang = ordre.index(f["niveau"]) if f["niveau"] in ordre else -1
        if f["compte_id"] not in meilleures or rang > meilleures[f["compte_id"]][0]:
            meilleures[f["compte_id"]] = (rang, f)
    tri = sorted(meilleures.values(), key=lambda x: (not x[1]["admin"], x[1]["compte_id"]))
    return list(dict.fromkeys((f["officiel"] or f["nom"]).strip() for _, f in tri if (f["officiel"] or f["nom"]).strip()))


def niveaux_utilises() -> dict[str, int]:
    """Années (niveau) déjà portées par des données, tous comptes confondus : {code: nombre de lignes}.
    Page Cursus : une année utilisée ne peut être ni retirée ni recodée (ses cours la perdraient)."""
    with connect() as c, _proprietaire(c):
        lignes = c.execute("""SELECT niveau, sum(n)::int AS n FROM (
                                  SELECT niveau, count(*) AS n FROM documents GROUP BY niveau
                                  UNION ALL SELECT niveau, count(*) FROM formations GROUP BY niveau
                                  UNION ALL SELECT niveau, count(*) FROM notes GROUP BY niveau
                                  UNION ALL SELECT niveau, count(*) FROM revisions GROUP BY niveau
                                  UNION ALL SELECT niveau, count(*) FROM matieres_regles GROUP BY niveau
                                  UNION ALL SELECT niveau, count(*) FROM matieres_publiques GROUP BY niveau
                              ) t WHERE niveau IS NOT NULL AND niveau <> '' GROUP BY niveau""").fetchall()
    return {r["niveau"]: r["n"] for r in lignes}


def formation_du_compte(compte_id: int) -> dict | None:
    """Formation de l'année la plus avancée d'un compte (profil.py) : {niveau, nom} ou None."""
    from claunote import cursus
    ordre = cursus.codes()   # années du cursus défini par l'admin, dans l'ordre
    with connect() as c:
        lignes = c.execute("SELECT niveau, nom, referentiel->>'formation' AS officiel FROM formations "
                           "WHERE compte_id = %s", (compte_id,)).fetchall()
    lignes = [f for f in lignes if (f["officiel"] or f["nom"] or "").strip()]
    if not lignes:
        return None
    f = max(lignes, key=lambda f: ordre.index(f["niveau"]) if f["niveau"] in ordre else -1)
    return {"niveau": f["niveau"], "nom": (f["nom"] or f["officiel"]).strip()}


def definir_formation(niveau: str, nom: str):
    """Nouvelle formation (ou nouveau nom) : référentiel à (re)chercher par le worker. Nom vide : oubliée."""
    with connect() as c:
        if not nom:
            c.execute(_q("DELETE FROM formations WHERE niveau = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)), (niveau,))
            return
        c.execute("""INSERT INTO formations (niveau, nom) VALUES (%s, %s)
                     ON CONFLICT (compte_id, niveau) DO UPDATE SET nom = EXCLUDED.nom, statut = 'a_chercher',
                         erreur = NULL, maj_le = now()""", (niveau, nom))


def formations_a_chercher(limite: int = 3) -> list[dict]:
    """Référentiels demandés (ou interrompus depuis plus de 30 min), tous comptes."""
    with connect() as c:
        return c.execute("""SELECT * FROM formations WHERE statut = 'a_chercher'
                              OR (statut = 'en_cours' AND maj_le < now() - interval '30 minutes')
                            ORDER BY maj_le LIMIT %s""", (limite,)).fetchall()


def maj_formation(compte_id: int, niveau: str, **champs):
    champs = {k: v for k, v in champs.items() if k in ("statut", "referentiel", "erreur", "modele")}
    if "referentiel" in champs and champs["referentiel"] is not None:
        champs["referentiel"] = Jsonb(champs["referentiel"])
    sets = _colonnes(champs)
    with connect() as c:
        c.execute(_q("UPDATE formations SET {sets}, maj_le = now() WHERE compte_id = %s AND niveau = %s", sets=sets),
                  (*champs.values(), compte_id, niveau))


CHIFFRE = "chiffre:"   # devant une valeur de `etat` chiffrée avec la clé du volume secrets


def secret_session() -> str:
    """Clé de signature des cookies, créée une fois et gardée en base (survit aux redémarrages), chiffrée avec la clé
    du volume secrets comme les jetons : lire la base ne suffit pas à fabriquer une session. Une clé encore en clair
    est chiffrée sur place, même valeur : personne n'est déconnecté. Sans volume secrets : en clair, comme avant."""
    from claunote import reglages   # import tardif : reglages se sert de db
    with connect() as c, _proprietaire(c):
        c.execute("INSERT INTO etat VALUES ('secret_session', %s) ON CONFLICT (cle) DO NOTHING",
                  (secrets.token_hex(32),))
        garde = c.execute("SELECT valeur FROM etat WHERE cle = 'secret_session'").fetchone()["valeur"]
        chiffree = garde.startswith(CHIFFRE)
        if not reglages.CLE.parent.is_dir():   # pas de volume : n'y crée rien, la clé serait perdue au redémarrage
            return secrets.token_hex(32) if chiffree else garde
        cle = reglages.dechiffrer(garde.removeprefix(CHIFFRE)) if chiffree else garde
        if chiffree and cle:
            return cle
        if not cle:   # base restaurée avec une autre clé : le texte chiffré ne sert jamais de clé à sa place
            print("clé des sessions illisible (volume secrets changé ?) : chacun devra se reconnecter", flush=True)
            cle = secrets.token_hex(32)
        try:
            c.execute("UPDATE etat SET valeur = %s WHERE cle = 'secret_session' AND valeur = %s",
                      (CHIFFRE + reglages.chiffrer(cle), garde))
        except reglages.CleIndisponible as e:
            print(f"clé des sessions pas chiffrée : {e}", flush=True)
        return cle


def etat_initialiser(cle: str, valeur: str) -> str:
    """Pose la valeur si la clé est libre et renvoie celle gardée (le site et le worker démarrent ensemble)."""
    with connect() as c, _proprietaire(c):
        c.execute("INSERT INTO etat VALUES (%s, %s) ON CONFLICT (cle) DO NOTHING", (cle, valeur))
        return c.execute("SELECT valeur FROM etat WHERE cle = %s", (cle,)).fetchone()["valeur"]


# Canal LISTEN/NOTIFY du fil prioritaire du worker (worker.fil_prioritaire) : une demande faite sur le site le réveille
# dans la seconde, au lieu d'attendre la fin du tour en cours (analyses de l'inbox, parfois longues).
CANAL_TRAVAUX = "claunote_travaux"


def demander_scan(prioritaire: bool = False):
    """Réveille le worker. prioritaire : quelqu'un attend le résultat devant l'écran (fiche, quiz, oral, programme,
    référentiel, demande accordée) : le fil prioritaire la prend tout de suite, même pendant un long tour d'analyses."""
    with connect() as c, _proprietaire(c):
        if prioritaire:
            c.execute("SELECT pg_notify(%s, 'prioritaire')", (CANAL_TRAVAUX,))
        else:
            c.execute("INSERT INTO etat VALUES ('scan', 'oui') ON CONFLICT (cle) DO UPDATE SET valeur = 'oui'")


def scan_demande() -> bool:
    """Vrai si le site a demandé un scan ; consomme la demande."""
    with connect() as c, _proprietaire(c):
        return c.execute("DELETE FROM etat WHERE cle = 'scan' RETURNING cle").fetchone() is not None


# --- Révisions -------------------------------------------------------------

def documents(ids: list[int]):
    """Documents dans l'ordre des ids donnés."""
    with connect() as c:
        rows = c.execute("SELECT * FROM documents WHERE id = ANY(%s)", (ids,)).fetchall()
    par_id = {r["id"]: r for r in rows}
    return [par_id[i] for i in ids if i in par_id]


def choisir_documents(niveau: str, matiere: str, q: str = "", limite: int | None = None) -> list[int]:
    """Cours classés d'une matière, tous par défaut ; si `q` est donné, ceux qui en parlent, les plus pertinents d'abord.

    Pas de limite : au-delà de ce que l'IA lit d'un coup, les cours sont condensés par groupes (revision.generer).
    Un sujet qui nomme un tag de la matière (« VPN », « Droit ») prend d'abord tous les cours de ce tag, puis ceux
    dont le texte en parle.
    """
    from claunote import tags as tags_mod
    vises = tags_mod.dans_texte(q, [t["tag"] for t in tags_matiere(niveau, matiere)]) if q.strip() else []
    with connect() as c:
        if q.strip():
            du_tag = [r["id"] for r in c.execute(
                """SELECT id FROM documents WHERE statut = 'classe' AND niveau = %s AND matiere = %s AND tags && %s
                   ORDER BY cardinality(ARRAY(SELECT unnest(tags) INTERSECT SELECT unnest(%s::text[]))) DESC,
                            date_doc DESC NULLS LAST LIMIT %s""",
                (niveau, matiere, vises, vises, limite)).fetchall()] if vises else []
            rows = c.execute(
                """SELECT id FROM documents, websearch_to_tsquery('french', %s) AS requete
                   WHERE statut = 'classe' AND niveau = %s AND matiere = %s AND recherche @@ requete
                   ORDER BY ts_rank(recherche, requete) DESC LIMIT %s""",
                (q, niveau, matiere, limite)).fetchall()
            ids = du_tag + [r["id"] for r in rows if r["id"] not in du_tag]
            return ids[:limite] if limite else ids
        else:
            rows = c.execute(
                """SELECT id FROM documents WHERE statut = 'classe' AND niveau = %s AND matiere = %s
                   ORDER BY date_doc DESC NULLS LAST LIMIT %s""", (niveau, matiere, limite)).fetchall()
        return [r["id"] for r in rows]


@une_fois
def niveaux_matieres():
    """Couples (niveau, matière) qui ont des documents classés."""
    with connect() as c:
        return c.execute("SELECT DISTINCT niveau, matiere FROM documents WHERE statut = 'classe' "
                         "ORDER BY niveau, matiere").fetchall()


def creer_revision(genre: str, sujet: str, doc_ids: list[int], date_eval=None, consigne: str = "",
                   campagne_id: int | None = None, strict: bool = False, note_ids: list[int] | None = None,
                   notes_exclues: list[int] | None = None, niveau: str | None = None, matiere: str | None = None) -> int:
    """La matière de la révision est celle de son premier cours (filtre de l'historique).
    Un sujet trop long (une demande collée en entier) donne un titre court ; le texte entier va à l'IA."""
    from claunote.revision import titre_court  # import ici : revision charge l'agent
    court = titre_court(sujet)
    if court != sujet and sujet not in consigne:
        consigne = f"Sujet demandé par l'élève : « {sujet} »" + (f"\n\n{consigne}" if consigne else "")
    sujet = court
    with connect() as c:
        return c.execute(
            """INSERT INTO revisions (genre, sujet, doc_ids, date_eval, consigne, campagne_id, strict, niveau, matiere,
                                    note_ids, notes_exclues)
               SELECT %s, %s, %s, %s, %s, %s, %s, coalesce(d.niveau, %s), coalesce(d.matiere, %s), %s, %s
               FROM (SELECT 1) AS x LEFT JOIN documents d ON d.id = %s RETURNING id""",
            (genre, sujet, doc_ids, date_eval, consigne, campagne_id, strict, niveau, matiere, list(note_ids or []),
             list(notes_exclues or []), doc_ids[0] if doc_ids else None)
        ).fetchone()["id"]


def revision(rev_id: int):
    with connect() as c:
        return c.execute("SELECT r.*, k.titre AS campagne_titre FROM revisions r "
                         "LEFT JOIN campagnes k ON k.id = r.campagne_id WHERE r.id = %s", (rev_id,)).fetchone()


def historique(genre: str = "", matiere: str = "", q: str = "", limite: int = 20, decalage: int = 0):
    """Révisions déjà générées, filtrées ; renvoie (lignes, total)."""
    where = sql.SQL("WHERE r.archive_le IS NULL "
                    "AND (%(genre)s = '' OR r.genre = %(genre)s) AND (%(matiere)s = '' OR r.matiere = %(matiere)s) "
                    "AND (%(q)s = '' OR r.sujet ILIKE '%%' || %(q)s || '%%' OR k.titre ILIKE '%%' || %(q)s || '%%')")
    p = {"genre": genre, "matiere": matiere, "q": q.strip(), "limite": limite, "decalage": decalage}
    with connect() as c:
        lignes = c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.statut, r.date_eval, r.cree_le, r.niveau, r.matiere, r.fait_le,
                       r.score, r.campagne_id, k.titre AS campagne_titre, count(*) OVER () AS total_
                FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id {where}
                ORDER BY r.cree_le DESC, r.id DESC LIMIT %(limite)s OFFSET %(decalage)s""", where=where), p).fetchall()
        if lignes:   # compté dans la même lecture
            return [{k: v for k, v in l.items() if k != "total_"} for l in lignes], lignes[0]["total_"]
        if not decalage:
            return [], 0
        total = c.execute(_q("SELECT count(*) AS n FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id "
                             "{where}", where=where), p).fetchone()["n"]
    return lignes, total


@une_fois
def _revisions_comptees() -> list[dict]:
    """Ses révisions comptées par matière et par genre : la page Réviser en tire ses filtres et ses compteurs."""
    with connect() as c:
        return c.execute("SELECT matiere, genre, count(*) FILTER (WHERE archive_le IS NULL) AS n, "
                         "count(*) FILTER (WHERE archive_le IS NULL AND statut = 'en_attente') AS attente "
                         "FROM revisions GROUP BY matiere, genre ORDER BY matiere, genre").fetchall()


def compte_revisions() -> dict:
    """Nombre de révisions par genre, et combien sont en préparation."""
    genres: dict[str, int] = {}
    lignes = [r for r in _revisions_comptees() if r["n"]]
    for r in lignes:
        genres[r["genre"]] = genres.get(r["genre"], 0) + r["n"]
    return {"genres": genres, "attente": sum(r["attente"] for r in lignes), "total": sum(genres.values())}


def matieres_revisions() -> list[str]:
    """Les matières de ses révisions (archivées comprises), dans l'ordre de la base."""
    return list(dict.fromkeys(r["matiere"] for r in _revisions_comptees() if r["matiere"] is not None))


def supports_prets(matiere: str, genres: tuple[str, ...]) -> list[dict]:
    """Ses supports lisibles de cette matière (ni en préparation, ni archivés), avec le nombre de flashcards."""
    with connect() as c:
        return c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.niveau, r.cree_le, r.score, r.fait_le,
                         (SELECT count(*) FROM cartes k WHERE k.revision_id = r.id AND k.origine = 'carte') AS nb_cartes
                    FROM revisions r WHERE r.statut = 'pret' AND r.archive_le IS NULL AND r.genre = ANY(%s) AND r.matiere = %s
                     AND {A_MOI} ORDER BY r.cree_le DESC, r.id DESC""", A_MOI=sql.SQL(A_MOI)), (list(genres), matiere)).fetchall()


def nb_cours_matiere(niveau: str, matiere: str) -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE statut = 'classe' AND niveau = %s AND matiere = %s",
                         (niveau, matiere)).fetchone()["n"]


def revisions_en_attente():
    """Révisions à générer ; dans une campagne, dans l'ordre où elles ont été demandées."""
    with connect() as c:
        return c.execute("SELECT * FROM revisions WHERE statut = 'en_attente' ORDER BY essais, cree_le, id").fetchall()


# Logo animé (base.html) : les créations IA demandées par le compte, en cours ou tout juste finies.
# Clés : « r12 » (fiche, quiz, plan, cartes, modification…), « c3 » (programme de campagne), « f:BTS1 » (référentiel).
# Une demande qui attend l'accord de l'admin (validation « attente ») ou refusée n'est pas « en cours ».
_GENERATIONS = """
    SELECT 'r' || id AS cle, statut, validation, genre, sujet, retouche IS NOT NULL AS retouche,
           erreur IS NOT NULL AS ratee FROM revisions
     WHERE compte_id = %(compte)s AND (statut = 'en_attente' OR 'r' || id = ANY(%(suivies)s))
    UNION ALL
    SELECT 'c' || id, statut, validation, 'campagne', titre, false, false FROM campagnes
     WHERE compte_id = %(compte)s AND (statut = 'en_attente' OR 'c' || id = ANY(%(suivies)s))
    UNION ALL
    SELECT 'f:' || niveau, CASE WHEN statut IN ('a_chercher', 'en_cours') THEN 'en_attente' ELSE statut END, NULL,
           'formation', niveau, false, false
      FROM formations
     WHERE compte_id = %(compte)s AND (statut IN ('a_chercher', 'en_cours') OR 'f:' || niveau = ANY(%(suivies)s))"""

# Ce que dit l'info-bulle du logo qui tourne : « Création de la fiche « VLAN »… »
_QUOI = {"fiche": "de la fiche", "quiz": "du quiz", "cartes": "des flashcards", "examen": "de l'épreuve blanche",
         "plan": "du plan de révision", "oral": "de l'oral blanc", "copie": "de la copie corrigée"}


def libelle_generation(genre: str, sujet: str, retouche: bool = False) -> str:
    sujet = " ".join(str(sujet or "").split())
    if len(sujet) > 60:
        sujet = sujet[:57].rstrip() + "…"
    nom = f" « {sujet} »" if sujet else ""
    if genre == "campagne":
        return f"Programme de la campagne{nom}"
    if genre == "formation":
        return f"Recherche du programme officiel ({sujet})" if sujet else "Recherche du programme officiel"
    quoi = _QUOI.get(genre, "du support")
    return f"{'Modification' if retouche else 'Création'} {quoi}{nom}"


@une_fois
def generations(compte_id: int, suivies: list[str] | tuple = ()) -> dict:
    """{"actives": clés en cours, "finies": parmi `suivies`, celles maintenant prêtes, "quoi": {clé: libellé}}.
    Filtre explicite par compte : l'admin en « Tout voir » ne voit tourner que ses propres demandes."""
    suivies = [str(c)[:80] for c in suivies][:50]
    with connect() as c:
        lignes = c.execute(_GENERATIONS, {"compte": compte_id, "suivies": suivies}).fetchall()
    return _generations(lignes, suivies)


def _generations(lignes: list[dict], suivies: list[str]) -> dict:
    actives = sorted(l["cle"] for l in lignes
                     if l["statut"] == "en_attente" and l["validation"] not in ("attente", "refusee"))
    # « Refaire » ou modification ratée : le support redevient prêt, avec l'erreur. Rien à fêter
    finies = sorted(l["cle"] for l in lignes if l["statut"] == "pret" and not l["ratee"] and l["cle"] in suivies)
    garder = set(actives) | set(finies)
    quoi = {l["cle"]: libelle_generation(l["genre"], l["sujet"], l["retouche"]) for l in lignes if l["cle"] in garder}
    return {"actives": actives, "finies": finies, "quoi": quoi}


def maj_revision(rev_id: int, statut: str, contenu=None, reperes=None, erreur=None, kdrive_id=None, web=None,
                 controle=None):
    """Prête : nouveau contenu, donc plus de score, de « Fait » ni de réponses d'oral de l'ancien (les notes des
    passages restent). En erreur : un support refait garde sa version d'avant, prête et lisible, avec l'erreur ;
    rien ne bouge si la demande a été annulée entre-temps, ou remplacée par une modification."""
    with connect() as c:
        if statut == "erreur":
            c.execute("UPDATE revisions SET statut = CASE WHEN contenu IS NULL THEN 'erreur' ELSE 'pret' END, "
                      "erreur = %s WHERE id = %s AND statut = 'en_attente' AND (retouche IS NULL OR contenu IS NULL)",
                      (erreur, rev_id))
            return
        c.execute("UPDATE revisions SET statut = %s, contenu = %s, reperes = %s, erreur = %s, kdrive_id = %s, "
                  "sources_web = %s, controle = %s, score = NULL, fait_le = NULL, "
                  "oral = CASE WHEN genre = 'oral' AND oral IS NOT NULL THEN "
                  "jsonb_build_object('passages', coalesce(oral->'passages', '[]')) ELSE oral END WHERE id = %s",
                  (statut, contenu, Jsonb(reperes or {}), erreur, kdrive_id, Jsonb(web or []),
                   Jsonb(controle) if controle else None, rev_id))


def supports_de_la_matiere(matiere: str | None, sauf: int | None, genres=("fiche", "examen", "plan"),
                           limite: int = 200):
    """Supports prêts de la matière (tous si elle est inconnue), les plus récents d'abord : repères d'une nouvelle fiche."""
    with connect() as c:
        return c.execute(
            """SELECT id, genre, sujet, left(contenu, 20000) AS contenu, cree_le, niveau, matiere, compte_id FROM revisions
               WHERE statut = 'pret' AND genre = ANY(%(g)s) AND id <> %(sauf)s AND contenu IS NOT NULL
                 AND (%(m)s::text IS NULL OR matiere = %(m)s)
               ORDER BY cree_le DESC LIMIT %(n)s""",
            {"g": list(genres), "sauf": sauf or 0, "m": matiere or None, "n": limite}).fetchall()


def renommer_revision(rev_id: int, sujet: str):
    with connect() as c:
        c.execute("UPDATE revisions SET sujet = %s WHERE id = %s", (sujet, rev_id))


def relancer_revision(rev_id: int):
    """Remise en file, ses essais repartent de zéro ; l'ancienne version n'est remplacée qu'à l'arrivée de la nouvelle."""
    with connect() as c:
        c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, retouche = NULL, "
                  "validation = NULL, essais = 0 WHERE id = %s", (rev_id,))


def annuler_relance(rev_id: int) -> bool:
    """« Refaire » annulé : la version d'avant redevient prête. Faux s'il n'y en a pas (première création)."""
    with connect() as c:
        return c.execute("UPDATE revisions SET statut = 'pret', retouche = NULL, validation = NULL WHERE id = %s "
                         "AND statut = 'en_attente' AND contenu IS NOT NULL", (rev_id,)).rowcount == 1


def demander_retouche(rev_id: int, demande: str) -> bool:
    """Met en file une modification d'un support prêt ; le contenu actuel reste affiché d'ici là."""
    with connect() as c:
        # Une modification est une nouvelle demande : sans forfait Claude, l'admin la valide de nouveau
        return c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, retouche = %s, validation = NULL "
                         "WHERE id = %s AND statut IN ('pret', 'erreur') AND contenu IS NOT NULL",
                         (demande, rev_id)).rowcount == 1


def finir_retouche(rev_id: int, contenu: str | None = None, web=None, erreur: str | None = None,
                   demande: str | None = None) -> bool:
    """Modification faite (nouveau contenu, gardée dans l'historique) ou ratée (l'ancien contenu reste, avec l'erreur).
    `demande` : celle que le worker a traitée ; annulée ou remplacée entre-temps, rien n'est écrit (renvoie faux)."""
    with connect() as c:
        if contenu is None:
            return c.execute("UPDATE revisions SET statut = 'pret', retouche = NULL, erreur = %s WHERE id = %s "
                             "AND (%s::text IS NULL OR (statut = 'en_attente' AND retouche = %s))",
                             (erreur, rev_id, demande, demande)).rowcount == 1
        return c.execute("UPDATE revisions SET statut = 'pret', contenu = %s, sources_web = %s, erreur = NULL, "
                         "kdrive_id = NULL, retouches = retouches || jsonb_build_array(jsonb_build_object("
                         "'demande', retouche, 'le', now())), retouche = NULL WHERE id = %s "
                         "AND (%s::text IS NULL OR (statut = 'en_attente' AND retouche = %s))",
                         (contenu, Jsonb(web or []), rev_id, demande, demande)).rowcount == 1


def marquer_fait(rev_id: int, fait: bool = True, score: dict | None = None):
    with connect() as c:
        c.execute("UPDATE revisions SET fait_le = CASE WHEN %s THEN now() END, "
                  "score = coalesce(%s, score) WHERE id = %s", (fait, Jsonb(score) if score else None, rev_id))


def supprimer_revision(rev_id: int):
    with connect() as c:
        c.execute("DELETE FROM revisions WHERE id = %s", (rev_id,))


def ajouter_pieces(fichiers: list[tuple[str, bytes]], revision_id: int | None = None,
                   campagne_id: int | None = None):
    with connect() as c:
        for nom, contenu in fichiers:
            c.execute("INSERT INTO pieces_jointes (revision_id, campagne_id, nom, contenu, taille) "
                      "VALUES (%s, %s, %s, %s, %s)", (revision_id, campagne_id, nom, contenu, len(contenu)))


def pieces_jointes(revision_id: int | None = None, campagne_id: int | None = None, contenu: bool = False):
    """Pièces d'une révision (et de sa campagne) ou d'une campagne ; `contenu` ajoute les octets (None pour une
    pièce rangée sur kDrive : kdrive_seul.avec_contenu les relit)."""
    colonnes = sql.SQL("id, nom, taille, revision_id, campagne_id, kdrive_id" + (", contenu" if contenu else ""))
    with connect() as c:
        return c.execute(_q("SELECT {colonnes} FROM pieces_jointes WHERE revision_id = %s OR campagne_id = %s "
                            "ORDER BY id", colonnes=colonnes), (revision_id, campagne_id)).fetchall()


def piece_jointe(piece_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM pieces_jointes WHERE id = %s", (piece_id,)).fetchone()


class Condenses:
    """Mémoire des groupes de cours condensés, partagée par les supports d'une même campagne."""

    def get(self, cle: str) -> str | None:
        with connect() as c:
            ligne = c.execute("SELECT texte FROM condenses WHERE cle = %s", (cle,)).fetchone()
        return ligne["texte"] if ligne else None

    def set(self, cle: str, texte: str):
        with connect() as c:
            c.execute("INSERT INTO condenses (cle, texte) VALUES (%s, %s) ON CONFLICT (cle) DO UPDATE "
                      "SET texte = excluded.texte, cree_le = now()", (cle, texte))


def documents_matiere(niveau: str, matiere: str):
    """Cours classés d'une matière, pour les choisir un par un."""
    with connect() as c:
        return c.execute("SELECT id, nom, titre, type, chapitre, date_doc, tags FROM documents "
                         "WHERE statut = 'classe' AND niveau = %s AND matiere = %s "
                         "ORDER BY date_doc DESC NULLS LAST, id DESC", (niveau, matiere)).fetchall()


def niveaux_matieres_comptes():
    """Couples (niveau, matière) avec leur nombre de cours classés."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM documents WHERE statut = 'classe' "
                         "AND niveau IS NOT NULL AND matiere IS NOT NULL GROUP BY niveau, matiere "
                         "ORDER BY niveau, matiere").fetchall()


# --- Campagnes (plusieurs révisions d'un coup, avec un programme jour par jour) --

def creer_campagne(titre: str, consigne: str, debut, fin, epreuves: list[dict] | None = None) -> int:
    with connect() as c:
        return c.execute("INSERT INTO campagnes (titre, consigne, debut, fin, epreuves) VALUES (%s, %s, %s, %s, %s) "
                         "RETURNING id", (titre, consigne, debut, fin, Jsonb(epreuves or []))).fetchone()["id"]


def campagne(campagne_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE id = %s", (campagne_id,)).fetchone()


def campagnes(limite: int | None = 20):
    """Campagnes récentes avec l'avancement de leurs révisions (limite=None : toutes)."""
    with connect() as c:
        return c.execute(
            """SELECT k.*, count(r.id) AS nb, count(r.id) FILTER (WHERE r.statut = 'pret') AS pretes,
                      count(r.id) FILTER (WHERE r.fait_le IS NOT NULL) AS faites
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NULL GROUP BY k.id ORDER BY k.fin >= current_date DESC, k.debut DESC, k.id DESC LIMIT %s""",
            (limite,)).fetchall()


def campagne_du_jour(jour):
    """Campagne en cours (ou qui commence bientôt) dont le programme est prêt."""
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE statut = 'pret' AND archive_le IS NULL AND fin >= %s AND debut <= %s + 7 "
                         "ORDER BY debut, id LIMIT 1", (jour, jour)).fetchone()


def revisions_campagne(campagne_id: int):
    with connect() as c:
        return c.execute("SELECT id, genre, sujet, statut, niveau, matiere, fait_le, score, erreur, doc_ids "
                         "FROM revisions WHERE campagne_id = %s ORDER BY matiere, id", (campagne_id,)).fetchall()


COMPTE_INACTIF = "Compte supprimé, désactivé ou expiré : création arrêtée (relance-la si le compte revient)."


def arreter_travaux_comptes_inactifs() -> int:
    """Fiches, quiz, programmes de campagne, référentiels et reclassements encore en file d'un compte supprimé,
    désactivé ou expiré : en erreur, au lieu de partir sur le forfait Claude de l'admin (un support qu'il refaisait
    garde sa version d'avant, lisible). Relancer remet en file
    (le worker les arrête de nouveau tant que le compte n'est pas réactivé)."""
    inactifs = sql.SQL("SELECT id FROM comptes WHERE NOT actif OR (expire_le IS NOT NULL AND expire_le <= now())")
    with sans_compte(), connect() as c:
        n = c.execute(_q("UPDATE revisions SET statut = 'pret', retouche = NULL, erreur = %s WHERE statut = 'en_attente' "
                         "AND contenu IS NOT NULL AND compte_id IN ({inactifs})", inactifs=inactifs), (COMPTE_INACTIF,)).rowcount
        for table, statuts in (("revisions", "('en_attente')"), ("campagnes", "('en_attente')"),
                               ("formations", "('a_chercher', 'en_cours')")):
            n += c.execute(_q("UPDATE {table} SET statut = 'erreur', erreur = %s "
                              "WHERE statut IN {statuts} AND compte_id IN ({inactifs})", table=sql.Identifier(table), statuts=sql.SQL(statuts), inactifs=inactifs), (COMPTE_INACTIF,)).rowcount
        n += c.execute(_q("UPDATE documents SET statut = 'erreur', erreur = %s "
                          "WHERE statut = 'reclasser' AND compte_id IN ({inactifs})", inactifs=inactifs), (COMPTE_INACTIF,)).rowcount
        return n


def campagnes_en_attente():
    with connect() as c:
        return c.execute("SELECT * FROM campagnes WHERE statut = 'en_attente' ORDER BY essais, cree_le").fetchall()


def maj_campagne(campagne_id: int, statut: str, programme=None, erreur=None):
    """Un nouveau programme part sans coche : elles désignent une tâche par son numéro, donc celles de l'ancien."""
    with connect() as c:
        c.execute("UPDATE campagnes SET statut = %s, programme = %s, erreur = %s, faits = '{}' WHERE id = %s",
                  (statut, Jsonb(programme) if programme is not None else None, erreur, campagne_id))


def relancer_campagne(campagne_id: int):
    """« Relancer ce qui a échoué » : le programme déjà prêt et les supports réussis ne bougent pas."""
    with connect() as c:
        c.execute("UPDATE campagnes SET statut = 'en_attente', erreur = NULL, "
                  "validation = NULL, essais = 0 WHERE id = %s AND statut <> 'pret'", (campagne_id,))
        c.execute("UPDATE revisions SET statut = 'en_attente', erreur = NULL, validation = NULL, essais = 0 "
                  "WHERE campagne_id = %s AND statut = 'erreur'", (campagne_id,))


def basculer_tache(campagne_id: int, cle: str, fait: bool | None = None) -> bool:
    """Coche (`fait` vrai), décoche (faux) ou inverse (None) une tâche ; renvoie vrai si elle est maintenant faite."""
    with connect() as c:
        r = c.execute(
            """UPDATE campagnes SET faits = CASE WHEN coalesce(%(fait)s::boolean, NOT %(cle)s = ANY(faits))
                                                 THEN array_append(array_remove(faits, %(cle)s), %(cle)s)
                                                 ELSE array_remove(faits, %(cle)s) END
               WHERE id = %(id)s RETURNING %(cle)s = ANY(faits) AS fait""",
            {"cle": cle, "id": campagne_id, "fait": fait}).fetchone()
        return bool(r and r["fait"])


# --- Flashcards -------------------------------------------------------------

# Carte à revoir : son échéance FSRS est passée (ou dans moins de 20 min, comme Anki), sinon sa date SM-2.
# Seulement les siennes : en « Tout voir », l'admin ne révise pas à la place d'un élève
A_REVOIR = ("COALESCE(k.echeance, k.prochaine::timestamp AT TIME ZONE 'Europe/Paris') "
            "<= now() + interval '20 minutes' AND (claunote_compte() IS NULL OR k.compte_id = claunote_compte())")
# Point de fiche jamais testé : il ne revient pas tout seul (seuls les points déjà vus sont « à revoir »)
SUIVIE = "(k.origine = 'carte' OR k.vue_le IS NOT NULL)"
# Paquet archivé : ses cartes ne reviennent plus (ni dans « à revoir », ni dans les rappels)
ACTIVE = "k.revision_id IN (SELECT id FROM revisions WHERE archive_le IS NULL) AND " + SUIVIE

def _repere_du_cours(reperes: dict, doc_id: int) -> str:
    """Le repère [Dn] de ce cours dans le paquet ; ajouté à `reperes` s'il n'y est pas encore."""
    for r, i in reperes.items():
        if int(i) == doc_id:
            return r
    n = 1 + max((int(r[1:]) for r in reperes if r[:1] == "D" and r[1:].isdigit()), default=0)
    reperes[f"D{n}"] = doc_id
    return f"D{n}"


def creer_cartes(rev_id: int, cartes: list[dict], reperes: dict | None = None) -> dict:
    """Cartes rendues par l'IA, à la place des anciennes ; celles écrites ou corrigées à la main restent.

    Rend `reperes` (ceux de la nouvelle version), complété par les cours des cartes gardées : leur [D2] d'avant peut
    désigner un autre cours maintenant."""
    reperes = dict(reperes or {})
    with connect() as c, c.transaction():
        gardees = c.execute("SELECT k.id, k.recto, k.point, k.source, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id "
                            "WHERE k.revision_id = %s AND k.a_la_main ORDER BY k.id", (rev_id,)).fetchall()
        for k in gardees:
            vise = (k["reperes"] or {}).get(k["source"])
            source = _repere_du_cours(reperes, int(vise)) if vise is not None else k["source"] if k["source"] == "IA" else ""
            c.execute("UPDATE cartes SET source = %s WHERE id = %s", (source, k["id"]))
        c.execute("DELETE FROM cartes WHERE revision_id = %s AND NOT a_la_main", (rev_id,))
        deja = {x for k in gardees for x in (k["recto"], k["point"])}   # corrigée : ni l'une, ni son texte d'origine en double
        for k in cartes:
            if k["recto"] not in deja:
                c.execute("INSERT INTO cartes (revision_id, recto, verso, source) VALUES (%s, %s, %s, %s)",
                          (rev_id, k["recto"], k["verso"], k.get("source") or ""))
    return reperes


# --- Flashcards à la main ---

def _recopier_cartes(c, rev_id: int):
    c.execute("""UPDATE revisions r SET contenu = (
                     SELECT coalesce(jsonb_agg(jsonb_build_object('recto', k.recto, 'verso', k.verso, 'source', k.source)
                                               ORDER BY k.id), '[]')::text
                     FROM cartes k WHERE k.revision_id = r.id AND k.origine = 'carte'),
                     kdrive_id = NULL, pdf_essais = 0
                 WHERE r.id = %s AND r.genre = 'cartes' AND r.contenu IS NOT NULL""", (rev_id,))


def recopier_cartes(rev_id: int):
    """Le contenu du paquet suit ses cartes : la recherche, la copie hors ligne et le PDF kDrive le lisent là."""
    with connect() as c:
        _recopier_cartes(c, rev_id)


class PaquetFerme(Exception):
    """Ce paquet n'accepte pas de carte maintenant (archivé, en préparation, pas à soi…)."""


def ajouter_carte(recto: str, verso: str, niveau: str | None = None, matiere: str | None = None,
                  doc_id: int | None = None, paquet: int | None = None) -> dict:
    """Une carte écrite à la main, dans `paquet`, sinon dans celui de la matière (créé à la première carte).

    `doc_id` : cours lié, déjà vérifié lisible par ce compte. La même carte (recto et verso) déjà dans le paquet n'est
    pas ajoutée deux fois : elle est rendue avec « deja » (double clic, renvoi après une coupure du réseau)."""
    with connect() as c, c.transaction():
        # Deux envois au même moment : l'un après l'autre, sinon deux paquets « Mes cartes » ou deux fois la carte
        c.execute("SELECT pg_advisory_xact_lock(hashtext('cartes_a_la_main'), coalesce(claunote_compte(), 1))")
        if paquet:
            r = c.execute("SELECT id, sujet, reperes FROM revisions WHERE id = %s AND genre = 'cartes' AND statut = 'pret' "
                          "AND archive_le IS NULL AND compte_id = coalesce(claunote_compte(), 1) FOR UPDATE", (paquet,)).fetchone()
            if r is None:
                raise PaquetFerme(paquet)
        else:
            r = c.execute("SELECT id, sujet, reperes FROM revisions WHERE a_la_main AND genre = 'cartes' AND archive_le IS NULL "
                          "AND statut = 'pret' AND campagne_id IS NULL AND compte_id = coalesce(claunote_compte(), 1) "
                          "AND niveau IS NOT DISTINCT FROM %s AND matiere IS NOT DISTINCT FROM %s ORDER BY id LIMIT 1 FOR UPDATE",
                          (niveau, matiere)).fetchone()
            if r is None:
                r = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, niveau, matiere, statut, contenu, a_la_main) "
                              "VALUES ('cartes', %s, '{}', %s, %s, 'pret', '[]', true) RETURNING id, sujet, reperes",
                              (f"Mes cartes · {matiere}" if matiere else "Mes cartes", niveau, matiere)).fetchone()
        deja = c.execute("SELECT * FROM cartes WHERE revision_id = %s AND origine = 'carte' AND recto = %s AND verso = %s "
                         "ORDER BY id LIMIT 1", (r["id"], recto, verso)).fetchone()
        if deja:
            return {**deja, "sujet": r["sujet"], "deja": True}
        source = ""
        if doc_id:
            reperes = dict(r["reperes"] or {})
            source = _repere_du_cours(reperes, doc_id)
            c.execute("UPDATE revisions SET reperes = %s, doc_ids = CASE WHEN %s = ANY(doc_ids) THEN doc_ids "
                      "ELSE array_append(doc_ids, %s) END WHERE id = %s", (Jsonb(reperes), doc_id, doc_id, r["id"]))
        k = c.execute("INSERT INTO cartes (revision_id, recto, verso, source, a_la_main) VALUES (%s, %s, %s, %s, true) RETURNING *",
                      (r["id"], recto, verso, source)).fetchone()
        _recopier_cartes(c, r["id"])
        return {**k, "sujet": r["sujet"], "deja": False}


def corriger_carte(carte_id: int, recto: str, verso: str) -> bool:
    """Nouveau texte d'une de SES cartes ; sa progression (FSRS) ne bouge pas."""
    with connect() as c, c.transaction():
        k = c.execute("UPDATE cartes SET point = coalesce(point, recto), recto = %s, "
                      "verso = %s, a_la_main = true WHERE id = %s AND compte_id = coalesce(claunote_compte(), 1) "
                      "RETURNING revision_id", (recto, verso, carte_id)).fetchone()
        if k:
            _recopier_cartes(c, k["revision_id"])
        return k is not None


def retirer_point(carte_id: int):
    """Point de fiche supprimé : il ne revient pas au prochain « Me tester » (synchroniser_points)."""
    with connect() as c:
        c.execute("UPDATE revisions r SET points_retires = array_append(r.points_retires, coalesce(k.point, k.recto)) "
                  "FROM cartes k WHERE k.id = %s AND k.origine = 'fiche' AND r.id = k.revision_id "
                  "AND NOT coalesce(k.point, k.recto) = ANY(r.points_retires)", (carte_id,))


def paquets():
    """Paquets de cartes (une révision « cartes » prête = un paquet), avec les cartes à revoir."""
    with connect() as c:
        return c.execute(
            _q("""SELECT r.id, r.sujet, r.cree_le, r.genre, count(k.id) AS total,
                      count(k.id) FILTER (WHERE {A_REVOIR}) AS a_revoir,
                      count(k.id) FILTER (WHERE k.vue_le IS NULL) AS nouvelles
               FROM revisions r JOIN cartes k ON k.revision_id = r.id AND {SUIVIE}
               WHERE r.archive_le IS NULL GROUP BY r.id ORDER BY a_revoir DESC, r.cree_le DESC""", A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall()


def cartes(rev_id: int | None = None):
    with connect() as c:
        return c.execute(
            """SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE (%s::int IS NULL AND r.archive_le IS NULL AND k.origine = 'carte') OR k.revision_id = %s
               ORDER BY r.id, k.id""",
            (rev_id, rev_id)).fetchall()


# Nouvelles flashcards commencées aujourd'hui (les points de fiche testés exprès ne comptent pas)
NOUVELLES_DU_JOUR = """SELECT count(DISTINCT v.carte_id) AS n FROM revues_cartes v
    JOIN cartes k ON k.id = v.carte_id AND k.origine = 'carte'
    WHERE v.le >= date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
      AND NOT EXISTS (SELECT 1 FROM revues_cartes w WHERE w.carte_id = v.carte_id AND w.le < date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
                     )"""


def _nouvelles_restantes(c, nouvelles_max: int | None) -> int | None:
    """Nouvelles cartes encore permises aujourd'hui (Mon profil) ; None : sans limite."""
    if not nouvelles_max:
        return None
    return max(0, nouvelles_max - c.execute(NOUVELLES_DU_JOUR).fetchone()["n"])


def prochaine_carte(rev_id: int | None = None, nouvelles_max: int | None = None):
    """Carte la plus en retard (les nouvelles après celles déjà vues, au plus `nouvelles_max` par jour)."""
    with connect() as c:
        reste = _nouvelles_restantes(c, nouvelles_max)
        nouvelles = sql.SQL("" if reste is None or reste > 0 else " AND k.vue_le IS NOT NULL")
        return c.execute(
            _q("""SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE {A_REVOIR} AND ((%s::int IS NULL AND {ACTIVE}) OR k.revision_id = %s){nouvelles}
               ORDER BY COALESCE(k.echeance, k.prochaine::timestamptz) > now(), k.vue_le IS NULL,
                        COALESCE(k.echeance, k.prochaine::timestamptz), k.vue_le NULLS FIRST, k.id
               LIMIT 1""", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE), nouvelles=nouvelles),
            (rev_id, rev_id)).fetchone()


def cartes_a_revoir(limite: int, rev_id: int | None = None, nouvelles_max: int | None = None) -> list[dict]:
    """Les `limite` prochaines cartes, dans l'ordre de prochaine_carte (session de 10 minutes) : au plus
    `nouvelles_max` nouvelles par jour ; avec `rev_id`, celles de ce paquet ou de cette fiche seulement."""
    with connect() as c:
        reste = _nouvelles_restantes(c, nouvelles_max)
        return c.execute(
            _q("""SELECT id, vue_le FROM (
                    SELECT k.id, k.vue_le, COALESCE(k.echeance, k.prochaine::timestamptz) AS le,
                           row_number() OVER (PARTITION BY k.vue_le IS NULL ORDER BY COALESCE(k.echeance, k.prochaine::timestamptz), k.id) AS rang
                      FROM cartes k WHERE {A_REVOIR} AND ((%(r)s::int IS NULL AND {ACTIVE}) OR k.revision_id = %(r)s)) x
                   WHERE vue_le IS NOT NULL OR %(n)s::int IS NULL OR rang <= %(n)s
                   ORDER BY le > now(), vue_le IS NULL, le, vue_le NULLS FIRST, id LIMIT %(l)s""",
               A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE)), {"r": rev_id, "n": reste, "l": limite}).fetchall()


def cartes_encore_dues(ids: list[int]) -> set[int]:
    """Parmi ces cartes, celles qui sont toujours à revoir : ni supprimées, ni archivées, ni revues ailleurs depuis."""
    with connect() as c:
        return {r["id"] for r in c.execute(
            _q("SELECT k.id FROM cartes k JOIN revisions r ON r.id = k.revision_id "
               "WHERE k.id = ANY(%s) AND r.archive_le IS NULL AND {A_REVOIR}", A_REVOIR=sql.SQL(A_REVOIR)), (ids,)).fetchall()}


def carte_en_session(carte_id: int):
    """Une carte avec le sujet et les repères de son paquet, comme prochaine_carte."""
    with connect() as c:
        return c.execute("SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id "
                         "WHERE k.id = %s", (carte_id,)).fetchone()


def prochaine_echeance():
    """Quand la prochaine carte suivie reviendra ; None s'il n'y en a pas."""
    with connect() as c:
        return c.execute(_q("SELECT min(COALESCE(k.echeance, k.prochaine::timestamp AT TIME ZONE 'Europe/Paris')) AS le "
                            "FROM cartes k WHERE {ACTIVE} AND k.vue_le IS NOT NULL", ACTIVE=sql.SQL(ACTIVE))).fetchone()["le"]


def supports_a_essayer() -> dict:
    """{"quiz", "fiche"} : son dernier quiz jamais fait et sa dernière fiche jamais testée (ou None)."""
    with connect() as c:
        return {
            "quiz": c.execute("SELECT id, sujet FROM revisions WHERE genre = 'quiz' AND statut = 'pret' AND fait_le IS NULL "
                              "AND score IS NULL AND archive_le IS NULL ORDER BY cree_le DESC, id DESC LIMIT 1").fetchone(),
            "fiche": c.execute("SELECT id, sujet FROM revisions r WHERE genre = 'fiche' AND statut = 'pret' AND archive_le IS NULL "
                               "AND NOT EXISTS (SELECT 1 FROM cartes k WHERE k.revision_id = r.id AND k.vue_le IS NOT NULL) "
                               "ORDER BY cree_le DESC, id DESC LIMIT 1").fetchone()}


def carte(carte_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM cartes WHERE id = %s", (carte_id,)).fetchone()


def maj_carte(carte_id: int, note: int, m: dict, quand: dt.datetime | None = None, lue: dict | None = None) -> bool:
    """Enregistre la réponse (revues_cartes) et le nouvel état FSRS calculé par revision.repetition.

    `quand` : instant de la réponse donnée hors ligne (hors_ligne.py), sinon maintenant. `lue` : la carte d'où vient
    ce calcul ; notée entre-temps (double toucher), cette réponse-ci est ignorée (renvoie faux)."""
    with connect() as c, c.transaction():
        if not c.execute(
                "UPDATE cartes SET fsrs = %s, echeance = %s, prochaine = %s, intervalle = %s, repetitions = %s, "
                "vue_le = COALESCE(%s, now()) WHERE id = %s AND (%s OR vue_le IS NOT DISTINCT FROM %s)",
                (Jsonb(m["fsrs"]), m["echeance"], m["prochaine"], m["intervalle"], m["repetitions"], quand, carte_id,
                 lue is None, (lue or {}).get("vue_le"))).rowcount:
            return False
        c.execute("INSERT INTO revues_cartes (carte_id, note, retenue, stabilite, difficulte, le) "
                  "VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now()))",
                  (carte_id, note, m["retenue"], m["stabilite"], m["difficulte"], quand))
    return True


# --- Hors ligne (hors_ligne.py) : ce que l'iPhone garde pour le lire sans réseau ----------------------------

def revisions_hors_ligne():
    """Révisions prêtes du compte (pas archivées), avec une empreinte qui change quand leur page change."""
    with connect() as c:
        return c.execute(
            """SELECT id, genre, sujet, md5(concat_ws('|', statut, md5(coalesce(contenu, '')), sujet, public::text,
                                                    jsonb_array_length(retouches), retouche, archive_le::text,
                                                    -- une copie corrigée montre aussi ses flashcards, corrigeables à part
                                                    CASE WHEN genre = 'copie' THEN (SELECT md5(string_agg(k.recto || k.verso, '|' ORDER BY k.id))
                                                      FROM cartes k WHERE k.revision_id = revisions.id AND k.a_la_main) END)) AS v
               FROM revisions WHERE statut = 'pret' AND archive_le IS NULL AND compte_id = claunote_compte()
               ORDER BY cree_le DESC, id DESC""").fetchall()


def campagnes_hors_ligne():
    with connect() as c:
        return c.execute(
            """SELECT k.id, k.titre, md5(concat_ws('|', k.statut, md5(coalesce(k.programme::text, '')), k.faits::text,
                      k.titre, (SELECT string_agg(r.id || r.statut || coalesce(r.fait_le::text, ''), ',' ORDER BY r.id)
                                FROM revisions r WHERE r.campagne_id = k.id))) AS v
               FROM campagnes k WHERE k.archive_le IS NULL AND k.compte_id = claunote_compte()
               ORDER BY k.debut DESC, k.id DESC""").fetchall()


def notes_hors_ligne():
    """Notes du compte (les siennes, pas archivées)."""
    with connect() as c:
        return c.execute(_q("SELECT id, titre, matiere, maj_le::text AS v FROM notes WHERE archive_le IS NULL "
                            "AND {_A_L_AUTEUR} ORDER BY maj_le DESC", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR))).fetchall()


def cartes_hors_ligne():
    """Toutes les cartes des paquets actifs, pour réviser sans réseau (l'état FSRS reste calculé par le serveur)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT k.*, r.sujet, r.reperes FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE {ACTIVE} AND r.compte_id = claunote_compte()
               ORDER BY COALESCE(k.echeance, k.prochaine::timestamptz), k.vue_le NULLS LAST, k.id""", ACTIVE=sql.SQL(ACTIVE))
        ).fetchall()


def nouvelles_vues_aujourdhui() -> int:
    with connect() as c:
        return c.execute(NOUVELLES_DU_JOUR).fetchone()["n"]


@une_fois
def nb_cartes_a_revoir(rev_id: int | None = None, nouvelles_max: int | None = None) -> int:
    with connect() as c:
        r = c.execute(_q("SELECT count(*) FILTER (WHERE k.vue_le IS NOT NULL) AS vues, "
                         "count(*) FILTER (WHERE k.vue_le IS NULL) AS nouvelles FROM cartes k WHERE {A_REVOIR} "
                         "AND ((%s::int IS NULL AND {ACTIVE}) OR k.revision_id = %s)", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE)), (rev_id, rev_id)).fetchone()
        reste = _nouvelles_restantes(c, nouvelles_max)
    return r["vues"] + (r["nouvelles"] if reste is None else min(r["nouvelles"], reste))


def a_revoir_detail(nouvelles_max: int | None = None) -> dict:
    """{"cartes": flashcards à revoir (limite des nouvelles comprise), "points": points de fiches à revoir}.

    Les points de fiche viennent tous de fiches déjà testées : ce sont ceux que l'élève oublie (rappel du jour)."""
    with connect() as c:
        r = c.execute(_q("""SELECT count(*) FILTER (WHERE k.origine = 'fiche') AS points,
                                 count(*) FILTER (WHERE k.origine <> 'fiche' AND k.vue_le IS NOT NULL) AS vues,
                                 count(*) FILTER (WHERE k.origine <> 'fiche' AND k.vue_le IS NULL) AS nouvelles
                            FROM cartes k WHERE {A_REVOIR} AND {ACTIVE}""", A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE))).fetchone()
        reste = _nouvelles_restantes(c, nouvelles_max)
    return {"cartes": r["vues"] + (r["nouvelles"] if reste is None else min(r["nouvelles"], reste)),
            "points": r["points"]}


def synchroniser_points(rev_id: int, points: list[dict]) -> int:
    """Points d'une fiche (points.extraire) dans `cartes` : nouveaux ajoutés, disparus retirés, ceux qui restent
    (même recto) gardent leur progression FSRS. Corrigé à la main : il garde son texte ; supprimé : il ne revient pas.
    Renvoie le nombre de points à tester."""
    with connect() as c, c.transaction():
        retires = c.execute("SELECT points_retires FROM revisions WHERE id = %s", (rev_id,)).fetchone()
        retires = set(retires["points_retires"]) if retires else set()
        lignes = c.execute("SELECT id, coalesce(point, recto) AS recto, a_la_main FROM cartes WHERE revision_id = %s "
                           "AND origine = 'fiche'", (rev_id,)).fetchall()
        avant, corriges = {k["recto"]: k["id"] for k in lignes}, {k["id"] for k in lignes if k["a_la_main"]}
        points = [p for p in points if p["recto"] in avant or p["recto"] not in retires]   # remis par « Annuler » : il compte
        gardes = set()
        for p in points:
            if p["recto"] in avant:
                gardes.add(avant[p["recto"]])
                if avant[p["recto"]] in corriges:
                    c.execute("UPDATE cartes SET source = %s WHERE id = %s", (p.get("source") or "", avant[p["recto"]]))
                    continue
                c.execute("UPDATE cartes SET verso = %s, source = %s WHERE id = %s",
                          (p["verso"], p.get("source") or "", avant[p["recto"]]))
            else:
                c.execute("INSERT INTO cartes (revision_id, recto, verso, source, origine) VALUES (%s, %s, %s, %s, 'fiche')",
                          (rev_id, p["recto"], p["verso"], p.get("source") or ""))
        partis = [i for i in avant.values() if i not in gardes]
        if partis:
            c.execute("DELETE FROM cartes WHERE id = ANY(%s)", (partis,))
    return len(points)


def points_fiche(rev_id: int) -> dict:
    """{"total", "vus", "a_revoir"} des points d'une fiche (bouton « Me tester » de la page de la fiche)."""
    with connect() as c:
        return c.execute(_q("""SELECT count(*) AS total, count(*) FILTER (WHERE k.vue_le IS NOT NULL) AS vus,
                                    count(*) FILTER (WHERE k.vue_le IS NOT NULL AND {A_REVOIR}) AS a_revoir
                               FROM cartes k WHERE k.revision_id = %s AND k.origine = 'fiche'""", A_REVOIR=sql.SQL(A_REVOIR)), (rev_id,)).fetchone()


# --- Oral blanc --------------------------------------------------------------

def maj_oral(rev_id: int, oral: dict | None):
    with connect() as c:
        c.execute("UPDATE revisions SET oral = %s WHERE id = %s AND genre = 'oral'",
                  (Jsonb(oral) if oral is not None else None, rev_id))


def oral_reponse(rev_id: int, i: int, reponse: dict) -> bool:
    """Une réponse de l'oral en cours ; faux si l'oral est déjà rendu (le jury note ou a noté)."""
    with connect() as c:
        return c.execute(
            """UPDATE revisions SET oral = jsonb_set(coalesce(oral, '{}'), '{reponses}',
                      coalesce(oral->'reponses', '{}') || jsonb_build_object(%s::text, %s::jsonb))
               WHERE id = %s AND genre = 'oral' AND coalesce(oral->>'statut', '') NOT IN ('a_corriger', 'corrige')
               RETURNING id""", (str(i), Jsonb(reponse), rev_id)).fetchone() is not None


def oraux_a_corriger():
    """Oraux blancs rendus par l'élève, que le jury (l'IA) doit noter. Le worker voit tous les comptes."""
    with connect() as c:
        return c.execute("SELECT * FROM revisions WHERE genre = 'oral' AND statut = 'pret' "
                         "AND oral->>'statut' = 'a_corriger' ORDER BY id").fetchall()


def a_revoir_par_matiere() -> dict:
    """Par matière : flashcards à revoir (et le paquet qui en a le plus), dernière fiche prête.

    Sert à proposer de réviser la veille d'un cours de cette matière (emploi_du_temps.avant_les_cours)."""
    matiere = sql.SQL("COALESCE(NULLIF(r.matiere, ''), NULLIF(split_part(r.sujet, ' : ', 1), r.sujet))")
    res: dict = {}
    with connect() as c:
        for x in c.execute(_q("""SELECT {matiere} AS matiere, r.id, count(*) AS n FROM cartes k
                                JOIN revisions r ON r.id = k.revision_id
                               WHERE {A_REVOIR} AND {SUIVIE} AND r.archive_le IS NULL AND r.statut = 'pret'
                               GROUP BY 1, 2 ORDER BY 3 DESC""", matiere=matiere, A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall():
            if not x["matiere"]:
                continue
            m = res.setdefault(x["matiere"], {"cartes": 0, "paquet": x["id"], "fiche": None})
            m["cartes"] += x["n"]
        for x in c.execute(_q("""SELECT DISTINCT ON (1) {matiere} AS matiere, r.id, r.sujet, r.ouverte_le
                                 FROM revisions r WHERE r.genre = 'fiche' AND r.statut = 'pret'
                                  AND r.archive_le IS NULL AND r.campagne_id IS NULL
                                ORDER BY 1, r.cree_le DESC""", matiere=matiere)).fetchall():
            if x["matiere"]:
                res.setdefault(x["matiere"], {"cartes": 0, "paquet": None, "fiche": None})["fiche"] = dict(x)
    return res


# --- Archivage (archivage.py décide quoi proposer) -----------------------------

def noter_ouverture(rev_id: int):
    if en_lecture_seule():
        return   # l'admin qui regarde comme ce compte n'« ouvre » pas sa fiche à sa place
    with connect() as c:
        c.execute("UPDATE revisions SET ouverte_le = now() WHERE id = %s", (rev_id,))


def candidats_archivage():
    """Révisions et campagnes pas archivées, avec ce qu'il faut pour juger si elles servent encore.

    Une révision d'une campagne pas archivée n'est pas candidate seule : elle part avec sa campagne."""
    with connect() as c:
        revisions = c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.matiere, r.statut, r.date_eval, r.cree_le, r.ouverte_le, r.fait_le,
                      r.garder_jusqu_au,
                      count(k.id) AS nb_cartes, count(k.id) FILTER (WHERE {A_REVOIR}) AS cartes_dues,
                      max(k.vue_le) AS derniere_revue,
                      EXISTS (SELECT 1 FROM pronote_evenements e WHERE e.revision_id = r.id AND e.le >= now())
                        AS evaluation_a_venir
               FROM revisions r LEFT JOIN cartes k ON k.revision_id = r.id AND {SUIVIE}
               WHERE r.archive_le IS NULL AND r.statut <> 'en_attente'
                 AND (r.campagne_id IS NULL OR EXISTS (SELECT 1 FROM campagnes x WHERE x.id = r.campagne_id
                                                       AND x.archive_le IS NOT NULL))
               GROUP BY r.id ORDER BY r.cree_le""", A_REVOIR=sql.SQL(A_REVOIR), SUIVIE=sql.SQL(SUIVIE))).fetchall()
        campagnes = c.execute(
            """SELECT k.id, k.titre, k.debut, k.fin, k.statut, k.garder_jusqu_au, k.cree_le, count(r.id) AS nb,
                      count(r.id) FILTER (WHERE r.fait_le IS NOT NULL) AS faites
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NULL AND k.statut <> 'en_attente' GROUP BY k.id ORDER BY k.fin""").fetchall()
    return revisions, campagnes


def archiver(revisions: list[int] = (), campagnes: list[int] = ()) -> int:
    """Archive (une campagne emporte ses supports) ; renvoie le nombre d'éléments archivés."""
    with connect() as c, c.transaction():
        n = c.execute("UPDATE campagnes SET archive_le = now() WHERE id = ANY(%s) AND archive_le IS NULL",
                      (list(campagnes),)).rowcount
        c.execute("UPDATE revisions SET archive_le = now() WHERE campagne_id = ANY(%s) AND archive_le IS NULL",
                  (list(campagnes),))
        n += c.execute("UPDATE revisions SET archive_le = now() WHERE id = ANY(%s) AND archive_le IS NULL",
                       (list(revisions),)).rowcount
    return n


def restaurer(revisions: list[int] = (), campagnes: list[int] = (), garder_jours: int = 60):
    """Sort des archives (une campagne avec ses supports), sans reproposer avant `garder_jours`."""
    with connect() as c, c.transaction():
        c.execute("UPDATE campagnes SET archive_le = NULL, garder_jusqu_au = now() + make_interval(days => %s) "
                  "WHERE id = ANY(%s)", (garder_jours, list(campagnes)))
        c.execute("UPDATE revisions SET archive_le = NULL, garder_jusqu_au = now() + make_interval(days => %s) "
                  "WHERE id = ANY(%s) OR campagne_id = ANY(%s)", (garder_jours, list(revisions), list(campagnes)))


def garder(revisions: list[int] = (), campagnes: list[int] = (), jours: int = 60):
    """« Garder » sur une proposition d'archivage : plus reproposé avant `jours`."""
    with connect() as c:
        c.execute("UPDATE revisions SET garder_jusqu_au = now() + make_interval(days => %s) WHERE id = ANY(%s)",
                  (jours, list(revisions)))
        c.execute("UPDATE campagnes SET garder_jusqu_au = now() + make_interval(days => %s) WHERE id = ANY(%s)",
                  (jours, list(campagnes)))


def archives():
    """Ce qui est archivé : campagnes (avec leur nombre de supports) et révisions hors campagne archivée."""
    with connect() as c:
        campagnes = c.execute(
            """SELECT k.id, k.titre, k.debut, k.fin, k.archive_le, count(r.id) AS nb
               FROM campagnes k LEFT JOIN revisions r ON r.campagne_id = k.id
               WHERE k.archive_le IS NOT NULL GROUP BY k.id ORDER BY k.archive_le DESC, k.id DESC""").fetchall()
        revisions = c.execute(
            """SELECT r.id, r.genre, r.sujet, r.matiere, r.niveau, r.cree_le, r.archive_le, r.score, r.fait_le,
                      (SELECT count(*) FROM cartes k WHERE k.revision_id = r.id) AS nb_cartes
               FROM revisions r
               WHERE r.archive_le IS NOT NULL AND (r.campagne_id IS NULL OR NOT EXISTS (
                     SELECT 1 FROM campagnes x WHERE x.id = r.campagne_id AND x.archive_le IS NOT NULL))
               ORDER BY r.archive_le DESC, r.id DESC""").fetchall()
    return campagnes, revisions


def supprimer_archives(revisions: list[int] = (), campagnes: list[int] = ()) -> int:
    """Suppression définitive, seulement de ce qui est déjà archivé (rien d'actif par erreur)."""
    with connect() as c, c.transaction():
        n = c.execute("DELETE FROM revisions WHERE archive_le IS NOT NULL AND (id = ANY(%s) OR campagne_id = ANY(%s))",
                      (list(revisions), list(campagnes))).rowcount
        n += c.execute("DELETE FROM campagnes WHERE archive_le IS NOT NULL AND id = ANY(%s)",
                       (list(campagnes),)).rowcount
    return n


# --- Clés d'accès (Face ID) ---------------------------------------------------

def cles_acces():
    with connect() as c:
        return c.execute("SELECT id, nom, rp_id, cree_le, utilisee_le FROM cles_acces ORDER BY cree_le").fetchall()


def cle_acces(cle_id: str):
    """En propriétaire : se connecter à un autre compte que celui déjà ouvert dans ce navigateur trouve bien sa clé."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM cles_acces WHERE id = %s", (cle_id,)).fetchone()


def ajouter_cle(cle: dict, nom: str):
    with connect() as c:
        c.execute("INSERT INTO cles_acces (id, cle_publique, compteur, nom, rp_id) VALUES (%s, %s, %s, %s, %s) "
                  "ON CONFLICT (id) DO NOTHING", (cle["id"], cle["cle_publique"], cle["compteur"], nom, cle["rp_id"]))


def cle_utilisee(cle_id: str, compteur: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE cles_acces SET compteur = %s, utilisee_le = now() WHERE id = %s", (compteur, cle_id))


def supprimer_cle(cle_id: str, compte_id: int):
    """Seulement une clé de ce compte, même pour un admin en « Tout voir »."""
    with connect() as c:
        c.execute("DELETE FROM cles_acces WHERE id = %s AND compte_id = %s", (cle_id, compte_id))


def supprimer_cles_du_compte(compte_id: int):
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM cles_acces WHERE compte_id = %s", (compte_id,))


def cles_du_compte(compte_id: int):
    """Clés Face ID d'un compte précis (en propriétaire : « Tout voir » ne doit pas y mêler celles des autres)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM cles_acces WHERE compte_id = %s ORDER BY cree_le", (compte_id,)).fetchall()


# --- Double authentification des admins (verrou.py) ------------------------------

def totp_admin(compte_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM totp_admin WHERE compte_id = %s", (compte_id,)).fetchone()


def totp_preparer(compte_id: int, secret: str) -> bool:
    """Nouveau secret à scanner ; refusé (False) si la double authentification est déjà active."""
    with sans_compte(), connect() as c:
        r = c.execute("INSERT INTO totp_admin (compte_id, secret) VALUES (%s, %s) ON CONFLICT (compte_id) DO UPDATE "
                      "SET secret = EXCLUDED.secret, change_le = now(), echecs = 0 WHERE NOT totp_admin.actif "
                      "RETURNING compte_id", (compte_id, secret)).fetchone()
        return bool(r)


def totp_activer(compte_id: int, pas: int) -> bool:
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET actif = true, dernier_pas = %s, echecs = 0, bloque_jusqu = NULL, "
                      "change_le = now() WHERE compte_id = %s AND NOT actif RETURNING compte_id",
                      (pas, compte_id)).fetchone()
        return bool(r)


def totp_reussite(compte_id: int, pas: int) -> bool:
    """Code accepté une seule fois : False si ce pas (ou un plus récent) a déjà servi."""
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET dernier_pas = %s, echecs = 0, bloque_jusqu = NULL "
                      "WHERE compte_id = %s AND dernier_pas < %s RETURNING compte_id", (pas, compte_id, pas)).fetchone()
        return bool(r)


def totp_echec(compte_id: int) -> int:
    """+1 erreur ; renvoie le nombre d'erreurs d'affilée."""
    with sans_compte(), connect() as c:
        r = c.execute("UPDATE totp_admin SET echecs = echecs + 1 WHERE compte_id = %s RETURNING echecs",
                      (compte_id,)).fetchone()
        return r["echecs"] if r else 0


def totp_bloquer(compte_id: int, bloque_jusqu):
    with sans_compte(), connect() as c:
        c.execute("UPDATE totp_admin SET bloque_jusqu = %s WHERE compte_id = %s", (bloque_jusqu, compte_id))


def totp_effacer(compte_id: int):
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM totp_admin WHERE compte_id = %s", (compte_id,))


# --- Progression ------------------------------------------------------------

def progression_donnees(jours: int = 30) -> dict:
    """Matière première de la page Progression (calculs dans progression.py)."""
    with connect() as c:
        jour = sql.SQL("(le AT TIME ZONE 'Europe/Paris')::date")
        return {
            "revues": c.execute(
                _q("""SELECT {jour} AS jour, count(*) AS reponses, count(*) FILTER (WHERE note > 0) AS reussies
                    FROM revues_cartes WHERE le > now() - make_interval(days => %s) GROUP BY 1""", jour=jour), (jours,)).fetchall(),
            "revisions": c.execute(
                """SELECT (fait_le AT TIME ZONE 'Europe/Paris')::date AS jour, count(*) AS n FROM revisions
                   WHERE fait_le > now() - make_interval(days => %s) GROUP BY 1""", (jours,)).fetchall(),
            # Jours où l'élève a travaillé (cartes ou révision faite), pour la série en cours
            "jours_actifs": [r["jour"] for r in c.execute(
                _q("""SELECT DISTINCT {jour} AS jour FROM revues_cartes WHERE le > now() - interval '400 days'
                    UNION SELECT (fait_le AT TIME ZONE 'Europe/Paris')::date FROM revisions
                    WHERE fait_le > now() - interval '400 days' ORDER BY 1 DESC""", jour=jour)).fetchall()],
            "cartes": c.execute(
                _q("""SELECT k.id, k.fsrs, k.repetitions, k.facilite, k.intervalle, k.prochaine, k.vue_le,
                          r.niveau, r.matiere, r.sujet
                   FROM cartes k JOIN revisions r ON r.id = k.revision_id WHERE {SUIVIE}""", SUIVIE=sql.SQL(SUIVIE))).fetchall(),
            "reussite": c.execute(
                """SELECT r.matiere, count(*) AS reponses, count(*) FILTER (WHERE v.note > 0) AS reussies
                   FROM revues_cartes v JOIN cartes k ON k.id = v.carte_id JOIN revisions r ON r.id = k.revision_id
                   WHERE v.le > now() - make_interval(days => %s) GROUP BY r.matiere""", (jours,)).fetchall(),
            "quiz": c.execute(
                """SELECT matiere, count(*) AS n, sum((score->>'bonnes')::int) AS bonnes, sum((score->>'total')::int) AS total
                   FROM revisions WHERE score IS NOT NULL AND (score->>'total')::int > 0 GROUP BY matiere""").fetchall(),
            "faites": c.execute(
                """SELECT matiere, count(*) AS n FROM revisions WHERE fait_le IS NOT NULL GROUP BY matiere""").fetchall(),
            "notes": c.execute(
                """SELECT matiere, le, valeur, sur, moyenne_classe, coefficient FROM pronote_notes
                   ORDER BY le NULLS FIRST""").fetchall(),
        }


# --- Pronote ----------------------------------------------------------------

ETAT_CACHE = 2.0   # secondes : une page lit 5 à 10 clés ; une seule requête pour toutes
_etat: dict = {"le": float("-inf"), "valeurs": {}, "version": 0}
_etat_verrou = threading.Lock()


def _etat_perime():
    """Après une écriture de ce processus : le cache est jeté, et une relecture déjà partie ne sera pas gardée."""
    with _etat_verrou:
        _etat["version"] += 1
        _etat["le"] = float("-inf")


def etat_valeur(cle: str):
    if time.monotonic() - _etat["le"] > ETAT_CACHE:
        version = _etat["version"]
        with connect() as c, _proprietaire(c):
            valeurs = {r["cle"]: r["valeur"] for r in c.execute("SELECT cle, valeur FROM etat").fetchall()}
        # Une écriture a eu lieu pendant la lecture (autre requête en parallèle) : ces valeurs sont peut-être
        # d'avant elle. Les garder 2 s faisait revenir l'ancien réglage (style Vigie enregistré, page en Claunote).
        with _etat_verrou:
            if _etat["version"] == version:
                _etat["valeurs"], _etat["le"] = valeurs, time.monotonic()
                return valeurs.get(cle)
        return etat_frais(cle)
    return _etat["valeurs"].get(cle)


def etat_frais(cle: str):
    """Valeur lue en base à l'instant (pas le cache de 2 s) : avant de la modifier et de la réécrire."""
    with connect() as c, _proprietaire(c):
        r = c.execute("SELECT valeur FROM etat WHERE cle = %s", (cle,)).fetchone()
    return r["valeur"] if r else None


def demandes_analyses() -> dict[str, str]:
    """Pause et arrêt des analyses demandés depuis le site, lus à l'instant (worker : toutes les 3 s)."""
    with connect() as c, _proprietaire(c):
        return {r["cle"]: r["valeur"] for r in c.execute(
            "SELECT cle, valeur FROM etat WHERE cle IN ('analyses_pause', 'analyses_arreter')").fetchall()}


def etat_consommer(cle: str) -> bool:
    """Vrai si la clé était posée ; la retire (demande ponctuelle du site au worker)."""
    _etat_perime()
    try:
        with connect() as c, _proprietaire(c):
            return c.execute("DELETE FROM etat WHERE cle = %s RETURNING cle", (cle,)).fetchone() is not None
    finally:
        _etat_perime()


def carte_notions(voisins: int = 4) -> tuple[list[dict], list[dict]]:
    """Carte des notions (notions.py) : (cours, liens). Chaque cours = la moyenne des vecteurs de ses passages ;
    pour chacun, ses `voisins` cours les plus proches par le sens. Ses cours seulement. Sans pgvector : rien."""
    m = {"m": modele_sens.SIGNATURE}
    centres = _q("""SELECT d.id, avg(p.vecteur) AS v FROM documents d JOIN passages p ON p.document_id = d.id
                  WHERE {cours} GROUP BY d.id""", cours=_cours_carte())
    with connect() as c:
        try:
            noeuds = c.execute(_q("""SELECT d.id, d.niveau, d.matiere, coalesce(nullif(d.titre, ''), d.nom) AS titre,
                                          d.chapitre, d.mots_cles, d.type
                                   FROM documents d WHERE d.id IN (SELECT x.id FROM ({centres}) x) ORDER BY d.id""", centres=centres), m).fetchall()
            liens = c.execute(_q("""WITH c AS MATERIALIZED ({centres})
                                  SELECT a.id AS de, b.id AS vers, 1 - (a.v <=> b.v) AS sim FROM c a
                                  CROSS JOIN LATERAL (SELECT id, v FROM c b WHERE b.id <> a.id
                                                      ORDER BY a.v <=> b.v LIMIT %(n)s) b""", centres=centres), {**m, "n": voisins}).fetchall()
        except psycopg.Error:   # pas de pgvector (recherche par les mots seulement)
            return [], []
    return noeuds, liens


def _cours_carte(avec_matiere: bool = True) -> sql.Composed:
    return _q("d.statut = 'classe' AND p.sens_par = %(m)s{matiere} AND {compte}",
              matiere=sql.SQL(" AND d.matiere IS NOT NULL" if avec_matiere else ""), compte=_du_compte("d"))


def signature_carte_notions() -> str:
    """Change dès qu'un passage de ses cours est vectorisé ou retiré, ou qu'un cours change de titre, d'année, de matière
    ou de mots-clés, ou que le modèle du sens change : la carte en cache est alors refaite."""
    with connect() as c:
        try:
            r = c.execute(_q("""SELECT count(*) AS n, coalesce(max(p.id), 0) AS m,
                                    md5(string_agg(DISTINCT to_jsonb(ARRAY[d.id::text, d.titre, d.nom, d.niveau, d.matiere,
                                                                           d.mots_cles::text])::text, '')) AS empreinte
                             FROM passages p
                             JOIN documents d ON d.id = p.document_id
                             WHERE {cours}""", cours=_cours_carte(False)), {"m": modele_sens.SIGNATURE}).fetchone()
        except psycopg.Error:
            return ""
    return f"{r['n']}:{r['m']}-{r['empreinte'] or ''}-{hashlib.sha256(modele_sens.SIGNATURE.encode()).hexdigest()[:8]}"


def cle_du_compte(nom: str, compte_id: int | None = None) -> str:
    """Clé d'état propre à un compte (Pronote, emploi du temps…) : celle d'avant pour l'admin d'origine (compte 1,
    ou le worker sans compte), « nom:<id> » pour les autres."""
    i = int(compte_id or compte_actuel() or 1)
    return nom if i == 1 else f"{nom}:{i}"


def etat_ecrire(cle: str, valeur: str | None):
    # Relue fraîche juste après une écriture de ce processus : cache jeté avant ET après (une relecture partie
    # avant la validation lirait encore l'ancienne valeur)
    _etat_perime()
    try:
        with connect() as c, _proprietaire(c):
            if valeur is None:
                c.execute("DELETE FROM etat WHERE cle = %s", (cle,))
            else:
                c.execute("INSERT INTO etat VALUES (%s, %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                          (cle, valeur))
    finally:
        _etat_perime()


def etat_modifier(cle: str, f):
    """Remplace la valeur par f(valeur actuelle ou None), sous verrou : deux réponses envoyées en même temps (double
    toucher, deux appareils) ne s'effacent pas. Renvoie la valeur gardée ; f rend None ou la même valeur : rien ne change."""
    _etat_perime()
    try:
        with connect() as c, _proprietaire(c), c.transaction():
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended('etat:' || %s, 0))", (cle,))
            r = c.execute("SELECT valeur FROM etat WHERE cle = %s", (cle,)).fetchone()
            avant = r["valeur"] if r else None
            apres = f(avant)
            if apres is None or apres == avant:
                return avant
            c.execute("INSERT INTO etat VALUES (%s, %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                      (cle, apres))
            return apres
    finally:
        _etat_perime()


def enregistrer_pronote(evenements: list[dict], debut, sources: list[str], notes: list[dict] | None,
                        periode: str | None):
    """Remplace la fenêtre synchronisée : un contrôle annulé côté Pronote disparaît aussi ici.

    `sources` : préfixes d'id (« cours: », « devoir: ») bien reçus ; les autres ne sont pas touchés.
    """
    with connect() as c, c.transaction():
        ids = [e["id"] for e in evenements]
        for e in evenements:
            # Même contrôle déjà connu sous un autre id (ancien id Pronote, ou devoir dont le texte a
            # changé) : on le renomme, il garde sa fiche et n'est ni re-préparé ni ré-annoncé.
            c.execute("""UPDATE pronote_evenements SET id = %(id)s WHERE id = (
                           SELECT id FROM pronote_evenements
                            WHERE id LIKE split_part(%(id)s, ':', 1) || ':%%' AND matiere = %(matiere)s
                              AND le = %(le)s AND NOT (id = ANY(%(ids)s))
                            ORDER BY revision_id IS NULL, vu_le DESC LIMIT 1)
                         AND NOT EXISTS (SELECT 1 FROM pronote_evenements WHERE id = %(id)s)""",
                      {**e, "ids": ids})
        for prefixe in sources:
            c.execute("DELETE FROM pronote_evenements WHERE le >= %s AND id LIKE %s AND NOT (id = ANY(%s))",
                      (debut, prefixe + "%", ids))
        for e in evenements:
            c.execute(
                """INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le, fait)
                   VALUES (%(id)s, %(genre)s, %(matiere)s, %(titre)s, %(description)s, %(le)s, %(fait)s)
                   ON CONFLICT (compte_id, id) DO UPDATE SET genre = EXCLUDED.genre, matiere = EXCLUDED.matiere,
                     titre = EXCLUDED.titre, description = EXCLUDED.description, le = EXCLUDED.le,
                     fait = EXCLUDED.fait, vu_le = now()""", e)
        if notes is not None:
            _remplacer_notes(c, notes, periode)


def _remplacer_notes(c, notes: list[dict], periode: str | None):
    """Les notes d'une période remplacent celles d'avant (les ids Pronote changent à chaque connexion)."""
    c.execute("DELETE FROM pronote_notes WHERE periode IS NOT DISTINCT FROM %s", (periode,))
    for n in notes:
        # « Ramenée sur 20 » voyage avec le barème : c'est lui qu'elle concerne (simulateur.py). Absente = pas encore su
        sur = n["sur"] if n.get("ramenee") is None or not isinstance(n["sur"], dict) else {**n["sur"], "ramenee": bool(n["ramenee"])}
        c.execute(
            """INSERT INTO pronote_notes (id, matiere, le, valeur, sur, moyenne_classe, coefficient,
                 commentaire, periode, note_min, note_max, bonus, facultative)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, id) DO UPDATE SET valeur = EXCLUDED.valeur, sur = EXCLUDED.sur,
                 moyenne_classe = EXCLUDED.moyenne_classe, commentaire = EXCLUDED.commentaire,
                 periode = EXCLUDED.periode, note_min = EXCLUDED.note_min, note_max = EXCLUDED.note_max,
                 bonus = EXCLUDED.bonus, facultative = EXCLUDED.facultative""",
            (n["id"], n["matiere"], n["date"], Jsonb(n["valeur"]), Jsonb(sur),
             Jsonb(n["moyenne_classe"]), n["coefficient"], n["commentaire"], periode,
             Jsonb(n.get("min")), Jsonb(n.get("max")), bool(n.get("bonus")), bool(n.get("facultative"))))


def enregistrer_periodes(periodes: list[dict]):
    """Liste des périodes de notes du compte (noms, dates, ordre de Pronote), sans toucher à celles déjà lues.

    Nouvelle année scolaire : le même nom revient avec d'autres dates (plus de 6 mois d'écart, un semestre décalé ne
    suffit pas) → ses moyennes et ses notes d'avant ne valent plus rien, la période redevient « jamais lue ». Celles
    que Pronote ne donne plus et qui étaient finies avant cette année (trimestres du lycée, puis semestres du BTS)
    restent en base avec ordre = -1, cachées."""
    if not periodes:
        return
    with connect() as c, c.transaction():
        for p in periodes:
            if c.execute("""UPDATE pronote_periodes SET lu_le = NULL, moyenne = NULL, moyenne_classe = NULL, moyennes = '[]'
                             WHERE nom = %s AND abs(extract(epoch FROM debut - %s::timestamptz)) > 180 * 86400
                             RETURNING nom""", (p["nom"], p.get("debut"))).fetchone():
                c.execute("DELETE FROM pronote_notes WHERE periode = %s", (p["nom"],))
        c.execute("""UPDATE pronote_periodes SET ordre = -1 WHERE NOT (nom = ANY(%s))
                       AND fin < (SELECT min(d) FROM unnest(%s::timestamptz[]) d) + interval '30 days'""",
                  ([p["nom"] for p in periodes], [p.get("debut") for p in periodes]))
        for i, p in enumerate(periodes):
            c.execute("""INSERT INTO pronote_periodes (nom, ordre, debut, fin) VALUES (%s, %s, %s, %s)
                         ON CONFLICT (compte_id, nom) DO UPDATE SET ordre = EXCLUDED.ordre, debut = EXCLUDED.debut,
                           fin = EXCLUDED.fin""", (p["nom"], i, p.get("debut"), p.get("fin")))


def enregistrer_periode_notes(bloc: dict):
    """Une période lue sur Pronote : ses notes et ses moyennes officielles (élève, classe, par matière)."""
    with connect() as c, c.transaction():
        c.execute("""INSERT INTO pronote_periodes (nom, debut, fin, moyenne, moyenne_classe, moyennes, lu_le)
                     VALUES (%s, %s, %s, %s, %s, %s, now())
                     ON CONFLICT (compte_id, nom) DO UPDATE SET debut = coalesce(EXCLUDED.debut, pronote_periodes.debut),
                       fin = coalesce(EXCLUDED.fin, pronote_periodes.fin), moyenne = EXCLUDED.moyenne,
                       moyenne_classe = EXCLUDED.moyenne_classe, moyennes = EXCLUDED.moyennes, lu_le = now()""",
                  (bloc["periode"], bloc.get("debut"), bloc.get("fin"), Jsonb(bloc.get("moyenne")),
                   Jsonb(bloc.get("moyenne_classe")), Jsonb(bloc.get("moyennes") or [])))
        _remplacer_notes(c, bloc.get("notes") or [], bloc["periode"])


def periodes_notes() -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM pronote_periodes WHERE ordre >= 0 ORDER BY ordre, debut NULLS LAST").fetchall()


def resultats_donnees() -> dict:
    """Tout ce qu'il faut à la page Résultats (resultats.py) : périodes et notes du compte, sans celles d'une année
    finie (ordre = -1, voir enregistrer_periodes)."""
    with connect() as c:
        return {
            "periodes": c.execute("SELECT * FROM pronote_periodes WHERE ordre >= 0 ORDER BY ordre, debut NULLS LAST").fetchall(),
            "notes": c.execute(
                """SELECT matiere, le, valeur, sur, moyenne_classe, note_min, note_max, coefficient, commentaire,
                          periode, bonus, facultative FROM pronote_notes n
                    WHERE NOT EXISTS (SELECT 1 FROM pronote_periodes p
                                      WHERE p.nom = n.periode AND p.compte_id = n.compte_id AND p.ordre < 0)
                    ORDER BY le NULLS FIRST, id""").fetchall(),
        }


def _fondre(lignes: list[dict]) -> list[dict]:
    """Un contrôle saisi à la main et annoncé aussi par Pronote : une seule ligne (saisie.py)."""
    from claunote import saisie   # saisie importe ce module
    return saisie.fondre(lignes, matieres)


def _evenements_lus(genre: str | None, jours: int) -> list[dict]:
    """Lignes d'evenements_a_venir. Dans une même page, « les contrôles des 7 jours » (pastille) sont pris dans une
    lecture plus large déjà faite (Scolarité, Réviser), au lieu d'être relus."""
    m = _memoire_vive()
    deja = m.setdefault(_cle_memoire("_evenements_lus", (), {}), []) if m is not None else []
    for g, j, le, lignes in deja:
        if g in (None, genre) and jours <= j:
            fin = le + dt.timedelta(days=jours)
            return [dict(e) for e in lignes if (genre is None or e["genre"] == genre) and e["le"] < fin]
    with connect() as c:
        lignes = c.execute(
            """SELECT e.*, r.statut AS revision_statut, r.genre AS revision_genre, now() AS lu_a FROM pronote_evenements e
               LEFT JOIN revisions r ON r.id = e.revision_id
               WHERE (claunote_compte() IS NULL OR e.compte_id = claunote_compte()) AND e.le >= date_trunc('day', now() AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'Europe/Paris'
                 AND e.le < now() + make_interval(days => %s) AND (%s::text IS NULL OR e.genre = %s)
               ORDER BY e.le, e.matiere, e.id""", (jours, genre, genre)).fetchall()
    le = next((e["lu_a"] for e in lignes), dt.datetime.now(dt.timezone.utc))
    for e in lignes:
        del e["lu_a"]
    deja.append((genre, jours, le, lignes))
    return [dict(e) for e in lignes]


def evenements_a_venir(genre: str | None = None, jours: int = 60, *, meme_passes: bool = False, a_faire: bool = False):
    """Évaluations/devoirs pas encore passés (meme_passes : tous ceux d'aujourd'hui, pour raconter la journée), de
    Pronote et saisis à la main. `a_faire` : sans les saisies marquées « fait ».

    Encore « à venir » : l'heure n'est pas passée ; sans heure (minuit à Paris : devoir à rendre, évaluation datée du
    jour seulement), jusqu'au soir. Un contrôle de 08h10 ne compte plus à 19h (pastille de Scolarité). Décidé après la
    fusion : c'est Pronote qui donne l'heure d'un contrôle saisi sans heure. Les siens seulement, même en « Tout voir »."""
    from claunote import saisie
    lignes = _evenements_lus(genre, jours)
    maintenant = dt.datetime.now(dt.timezone.utc)
    return [e for e in _fondre(lignes) if (meme_passes or not saisie.passee(e, maintenant))
            and not (a_faire and saisie.finie(e))]


def evenement(ev_id: str):
    """Son évaluation. Deux élèves de la même classe ont le même id (tiré du contenu) : avec « Tout voir », l'admin
    tombait sur celle d'un autre et la liait à sa propre révision. Une saisie arrive avec ce que Pronote en dit."""
    with connect() as c:
        e = c.execute(_q("SELECT * FROM pronote_evenements WHERE id = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)), (ev_id,)).fetchone()
        if e is None or not ev_id.startswith("main:"):
            return e
        voisins = c.execute(_q("""SELECT * FROM pronote_evenements WHERE genre = %s AND id NOT LIKE 'main:%%' AND {A_MOI}
                                   AND le >= %s AND le < %s ORDER BY le""", A_MOI=sql.SQL(A_MOI)),
                            (e["genre"], e["le"], e["le"] + dt.timedelta(days=1))).fetchall()
    return next(x for x in _fondre([e, *voisins]) if x["id"] == ev_id)


def saisie(ev_id: str):
    """Un contrôle ou un devoir saisi à la main par le compte, tel qu'écrit (sans ce que Pronote y ajoute)."""
    with connect() as c:
        return c.execute(_q("SELECT * FROM pronote_evenements WHERE id = %s AND id LIKE 'main:%%' AND {A_MOI}",
                            A_MOI=sql.SQL(A_MOI)), (ev_id,)).fetchone()


def creer_saisie(ev_id: str, champs: dict) -> bool:
    """Faux si cet id existe déjà (formulaire envoyé deux fois)."""
    with connect() as c:
        return c.execute("""INSERT INTO pronote_evenements (id, genre, matiere, titre, description, le)
                            VALUES (%(id)s, %(genre)s, %(matiere)s, %(titre)s, %(description)s, %(le)s)
                            ON CONFLICT (compte_id, id) DO NOTHING""", {**champs, "id": ev_id}).rowcount == 1


def maj_saisie(ev_id: str, **champs) -> bool:
    if not champs or not set(champs) <= {"genre", "matiere", "titre", "description", "le", "fait", "revision_id"}:
        raise ValueError(f"colonnes inattendues : {sorted(champs)}")
    with connect() as c:
        return c.execute(_q("UPDATE pronote_evenements SET {champs} WHERE id = %s AND id LIKE 'main:%%' AND {A_MOI}",
                            champs=_colonnes(champs), A_MOI=sql.SQL(A_MOI)), (*champs.values(), ev_id)).rowcount == 1


def partager_fiche(ev_id: str):
    """Saisie et contrôle de Pronote montrés sur une seule ligne : la fiche est notée des deux côtés. Sinon elle se perdait
    (et la préparation automatique en refaisait une) quand Pronote retire le sien ou que la saisie est supprimée."""
    e = evenement(ev_id)
    if e and e.get("revision_id") and e.get("pronote"):
        with connect() as c:
            c.execute(_q("UPDATE pronote_evenements SET revision_id = %s WHERE id = ANY(%s) AND revision_id IS NULL AND {A_MOI}",
                         A_MOI=sql.SQL(A_MOI)), (e["revision_id"], [e["id"], *(p["id"] for p in e["pronote"])]))


def matieres_pronote() -> list[str]:
    """Noms de matières connus par Scolarité (Pronote et saisies), pour les proposer."""
    with connect() as c:
        return [r["matiere"] for r in c.execute(
            "SELECT matiere FROM pronote_evenements UNION SELECT matiere FROM pronote_notes ORDER BY 1").fetchall()]


def lier_revision(ev_id: str, rev_id: int):
    with connect() as c:
        c.execute(_q("UPDATE pronote_evenements SET revision_id = %s WHERE id = %s AND {A_MOI}", A_MOI=sql.SQL(A_MOI)), (rev_id, ev_id))


def notes_recentes(limite: int = 20):
    with connect() as c:
        return c.execute("SELECT * FROM pronote_notes ORDER BY le DESC NULLS LAST LIMIT %s", (limite,)).fetchall()


def nb_evaluations_proches(jours: int = 7) -> int:
    return len(evenements_a_venir("evaluation", jours, a_faire=True))


ESSAIS_DOCUMENT = 3


def cles_documents_pronote() -> list[str]:
    """Documents à ne plus demander : récupérés, liens, ou en échec après 3 essais."""
    with connect() as c:
        return [r["cle"] for r in c.execute(
            "SELECT cle FROM pronote_documents WHERE statut <> 'erreur' OR tentatives >= %s",
            (ESSAIS_DOCUMENT,)).fetchall()]


def enregistrer_document_pronote(d: dict, statut: str, kdrive_id=None, erreur=None):
    with connect() as c:
        c.execute(
            """INSERT INTO pronote_documents (cle, source, matiere, le, titre, categorie, nom, url, statut,
                 erreur, kdrive_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, cle) DO UPDATE SET statut = EXCLUDED.statut, erreur = EXCLUDED.erreur,
                 kdrive_id = EXCLUDED.kdrive_id, url = EXCLUDED.url, tentatives = pronote_documents.tentatives + 1,
                 vu_le = now()""",
            (d["cle"], d["source"], d["matiere"], d.get("date"), d.get("titre") or "", d.get("categorie") or "",
             d["nom"], d.get("url"), statut, erreur, kdrive_id))


def documents_pronote(limite: int = 30):
    """Derniers documents des profs, avec le document Claunote une fois analysé."""
    with connect() as c:
        return c.execute(
            """SELECT p.*, d.id AS doc_id, d.statut AS doc_statut, d.titre AS doc_titre
               FROM pronote_documents p LEFT JOIN documents d ON d.kdrive_id = p.kdrive_id
               ORDER BY p.le DESC NULLS LAST, p.nom LIMIT %s""", (limite,)).fetchall()


# --- Notifications push -----------------------------------------------------

def enregistrer_abonnement(endpoint: str, p256dh: str, auth: str, appareil: str = ""):
    with connect() as c, _proprietaire(c):
        c.execute("""INSERT INTO abonnements_push (endpoint, p256dh, auth, appareil) VALUES (%s, %s, %s, %s)
                     ON CONFLICT (endpoint) DO UPDATE SET p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth,
                       appareil = EXCLUDED.appareil, vu_le = now(), compte_id = EXCLUDED.compte_id""",
                  (endpoint, p256dh, auth, appareil))


def retirer_abonnement(endpoint: str):
    with connect() as c, _proprietaire(c):
        # Au nom d'un compte : seulement ses propres appareils (le worker, lui, oublie ceux qui ont expiré)
        c.execute("DELETE FROM abonnements_push WHERE endpoint = %s "
                  "AND (claunote_compte() IS NULL OR compte_id IS NOT DISTINCT FROM claunote_compte())", (endpoint,))


def abonnements():
    """Appareils abonnés du compte de la requête (tous pour le worker et le travail interne)."""
    compte = compte_actuel()
    with connect() as c, _proprietaire(c):
        if compte is None:
            return c.execute("SELECT * FROM abonnements_push ORDER BY cree_le").fetchall()
        return c.execute("SELECT * FROM abonnements_push WHERE compte_id = %s ORDER BY cree_le", (compte,)).fetchall()


def abonnements_de(compte_id: int | None):
    """Appareils qui reçoivent une notification de ce compte ; None : ceux des admins (alertes de sécurité)."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT a.* FROM abonnements_push a LEFT JOIN comptes k ON k.id = a.compte_id
               WHERE CASE WHEN %(c)s::int IS NULL THEN coalesce(k.role, 'admin') = 'admin' AND coalesce(k.actif, true)
                          ELSE a.compte_id = %(c)s END
               ORDER BY a.cree_le""", {"c": compte_id}).fetchall()


def nb_appareils_par_compte() -> dict[int, int]:
    """Nombre d'appareils abonnés aux notifications, par compte (page Comptes de l'admin)."""
    with sans_compte(), connect() as c:
        return {r["compte_id"]: r["n"] for r in c.execute(
            "SELECT compte_id, count(*) AS n FROM abonnements_push WHERE compte_id IS NOT NULL GROUP BY compte_id")}


def notifier(cle: str, titre: str, corps: str = "", url: str = "/", statut: str = "attente", dans: int = 0) -> bool:
    """Met une notification dans la file ; faux si cette clé a déjà servi.

    Garde-fou anti-doublon : le même titre avec le même texte déjà parti (ou en file) depuis moins
    de 20 h est noté « ignore » au lieu d'être renvoyé, quelle que soit sa clé.
    """
    with connect() as c, _proprietaire(c):
        return c.execute(
            """INSERT INTO notifications (cle, titre, corps, url, cree_le, statut)
               SELECT %(cle)s, %(titre)s, %(corps)s, %(url)s, now() + make_interval(secs => %(dans)s),
                      CASE WHEN %(statut)s = 'attente' AND EXISTS (
                             SELECT 1 FROM notifications WHERE titre = %(titre)s AND corps = %(corps)s
                              AND compte_id IS NOT DISTINCT FROM claunote_compte()
                              AND statut IN ('attente', 'envoi', 'envoye')
                              AND cree_le > now() - interval '20 hours')
                           THEN 'ignore' ELSE %(statut)s END
               ON CONFLICT (cle) DO NOTHING RETURNING id""",
            {"cle": cle, "titre": titre, "corps": corps, "url": url, "statut": statut, "dans": dans}).fetchone() is not None


def notification_directe(cle: str, titre: str, corps: str, url: str) -> int | None:
    """Notification envoyée tout de suite par le site (alerte de sécurité), sans passer par la file du worker."""
    with connect() as c, _proprietaire(c):
        r = c.execute("INSERT INTO notifications (cle, titre, corps, url, statut, compte_id) "
                      "VALUES (%s, %s, %s, %s, 'envoi', NULL) "   # NULL : pour les admins
                      "ON CONFLICT (cle) DO NOTHING RETURNING id", (cle, titre, corps, url)).fetchone()
        return r["id"] if r else None


def notification_connue(cle: str) -> bool:
    with connect() as c, _proprietaire(c):
        return c.execute("SELECT 1 FROM notifications WHERE cle = %s", (cle,)).fetchone() is not None


def reserver_notifications(seulement: tuple[str, ...] | None = None):
    """Prend la file d'un coup (statut « envoi ») : un second worker, ou un tour suivant, ne peut
    pas renvoyer les mêmes. Après un arrêt en plein envoi : reprendre_notifications.

    `seulement` : préfixes de clé à prendre (en cours ou au travail, seules les urgentes partent)."""
    with connect() as c, _proprietaire(c):
        # 20 h : une notification de la veille au soir peut attendre le silence puis une journée de travail
        c.execute("UPDATE notifications SET statut = 'ignore', erreur = 'trop ancienne' "
                  "WHERE statut = 'attente' AND cree_le <= now() - interval '20 hours'")
        filtre, params = _VIDE, ()
        if seulement is not None:
            # Préfixes terminés par « : » (« jour: ») : comparés au début de la clé
            filtre, params = sql.SQL(" AND split_part(cle, ':', 1) || ':' = ANY(%s)"), (list(seulement),)
        # cree_le dans le futur : notification programmée (test « écran verrouillé »), pas encore à envoyer
        return sorted(c.execute(_q("UPDATE notifications SET statut = 'envoi' WHERE statut = 'attente' AND cree_le <= now()"
                                   "{filtre} RETURNING *", filtre=filtre), params).fetchall(), key=lambda n: n["id"])


def reprendre_notifications() -> int:
    """Au démarrage du worker : celles réservées par un worker arrêté en plein envoi repartent (avant, toute la file
    prise d'un coup était perdue). Au pire, celle qui partait à cet instant arrive deux fois. Pas les alertes de
    sécurité : le site les envoie lui-même (notification_directe)."""
    with connect() as c, _proprietaire(c):
        return c.execute("UPDATE notifications SET statut = 'attente' WHERE statut = 'envoi' "
                         "AND cree_le > now() - interval '20 hours' AND NOT starts_with(cle, 'securite:')").rowcount


def oublier_notifications(prefixe: str, raison: str) -> int:
    """Retire de la file (« ignore ») les notifications pas encore parties dont la clé commence par `prefixe`."""
    with connect() as c, _proprietaire(c):
        return c.execute("UPDATE notifications SET statut = 'ignore', erreur = %s "
                         "WHERE statut = 'attente' AND starts_with(cle, %s)", (raison, prefixe)).rowcount


def remettre_en_attente(ids: list[int]):
    """Notifications réservées mais pas envoyées (heures de silence de leur compte) : de nouveau dans la file."""
    if ids:
        with connect() as c, _proprietaire(c):
            c.execute("UPDATE notifications SET statut = 'attente' WHERE id = ANY(%s) AND statut = 'envoi'", (ids,))


def maj_notification(notif_id: int, statut: str, erreur: str | None = None):
    with connect() as c, _proprietaire(c):
        c.execute("UPDATE notifications SET statut = %s, erreur = %s, envoye_le = now() WHERE id = %s",
                  (statut, erreur, notif_id))


def notifications_recentes(limite: int = 10):
    with connect() as c, _proprietaire(c):
        return c.execute(
            """SELECT * FROM notifications WHERE statut <> 'ignore'
                 AND (claunote_compte() IS NULL OR compte_id = claunote_compte()
                      OR (compte_id IS NULL AND EXISTS (SELECT 1 FROM comptes WHERE id = claunote_compte()
                                                        AND role = 'admin')))
               ORDER BY id DESC LIMIT %s""", (limite,)).fetchall()


def nouveaux_cours_sans_revision(jours: int = 7, minimum: int = 3):
    """Matière où des cours récents sont arrivés cette semaine sans aucune révision faite dessus.

    « Récents » : datés du dernier mois ou venus de Pronote, pour ignorer l'import des vieux cahiers.
    """
    with connect() as c:
        return c.execute(
            """SELECT d.niveau, d.matiere, count(*) AS n FROM documents d
               WHERE d.statut = 'classe' AND d.cree_le > now() - make_interval(days => %s)
                 AND (d.date_doc >= current_date - 30 OR d.origine ILIKE '%%pronote%%')
                 AND NOT EXISTS (SELECT 1 FROM revisions r WHERE d.id = ANY(r.doc_ids))
               GROUP BY d.niveau, d.matiere HAVING count(*) >= %s
               ORDER BY n DESC LIMIT 1""", (jours, minimum)).fetchone()


def evenements_entre(debut, fin):
    """Évaluations et devoirs (Pronote et saisis à la main) entre deux dates incluses, pour le programme d'une campagne."""
    from claunote import saisie as saisies
    with connect() as c:   # jours de Paris : un devoir du 12 est rangé à minuit, soit le 11 à 23 h en UTC
        lignes = c.execute(_q("""SELECT id, compte_id, genre, matiere, titre, description, le, fait, revision_id
                                FROM pronote_evenements
                               WHERE le >= %s::date::timestamp AT TIME ZONE 'Europe/Paris'
                                 AND le < (%s::date + 1)::timestamp AT TIME ZONE 'Europe/Paris' AND {A_MOI} ORDER BY le""", A_MOI=sql.SQL(A_MOI)),
                           (debut, fin)).fetchall()
    return [e for e in _fondre(lignes) if not saisies.finie(e)]


# --- Import de dossiers entiers ------------------------------------------------

def import_connus(ids: list[int]) -> dict[int, str]:
    """Décision du tri pour chaque fichier déjà vu."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, decision FROM import_fichiers WHERE kdrive_id = ANY(%s)", (ids,)).fetchall()
    return {r["kdrive_id"]: r["decision"] for r in rows}


def import_enregistrer(lot: str, fichiers, compte_id: int | None = None):
    """Enregistre le tri d'un lot (importation.Fichier), pour le compte qui a déposé les fichiers : celui donné,
    sinon celui du travail en cours, sinon celui noté au dépôt de chaque fichier (l'admin d'origine par défaut)."""
    fichiers = list(fichiers)
    compte_id = compte_id or compte_actuel()
    proprios = {} if compte_id else proprietaires([f.id for f in fichiers])
    with connect() as c, c.cursor() as cur:
        cur.executemany(
            """INSERT INTO import_fichiers (kdrive_id, lot, chemin, nom, taille, categorie, decision, raison,
                                            principal, groupe, ordre, sur, dossier, compte_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (kdrive_id) DO NOTHING""",
            [(f.id, lot, f.chemin, f.nom, f.taille, f.categorie, f.decision, f.raison, f.principal, f.groupe,
              f.ordre, f.sur, f.dossier, compte_id or proprios.get(f.id, 1)) for f in fichiers])


def import_lot(lot: str):
    with connect() as c:
        return c.execute("SELECT * FROM import_lots WHERE lot = %s", (lot,)).fetchone()


def import_lot_maj(lot: str, resume: str | None, compris: dict, compte_id: int | None = None):
    with connect() as c:
        c.execute("""INSERT INTO import_lots (compte_id, lot, resume, compris)
                     VALUES (coalesce(%s, claunote_compte(), 1), %s, %s, %s)
                     ON CONFLICT (compte_id, lot) DO UPDATE SET resume = coalesce(EXCLUDED.resume, import_lots.resume),
                       compris = import_lots.compris || EXCLUDED.compris, maj_le = now()""",
                  (compte_id, lot, resume, Jsonb(compris)))


def import_marquer(ids: list[int], decision: str, **champs):
    sets = _colonnes([k for k in champs if k in {"groupe", "ordre", "sur", "principal"}], ", {} = %s", "")
    with connect() as c:
        return c.execute(_q("UPDATE import_fichiers SET decision = %s{sets} WHERE kdrive_id = ANY(%s)", sets=sets),
                         (decision, *[v for k, v in champs.items() if k in {"groupe", "ordre", "sur", "principal"}],
                          ids)).rowcount


def import_oublier(ids: list[int]):
    with connect() as c:
        c.execute("DELETE FROM import_fichiers WHERE kdrive_id = ANY(%s)", (ids,))


def import_fichiers(decision: str, ids: list[int] | None = None):
    with connect() as c:
        if ids is None:
            return c.execute("SELECT * FROM import_fichiers WHERE decision = %s ORDER BY lot, groupe, ordre, chemin",
                             (decision,)).fetchall()
        return c.execute("SELECT * FROM import_fichiers WHERE decision = %s AND kdrive_id = ANY(%s) "
                         "ORDER BY groupe, ordre", (decision, ids)).fetchall()


def import_a_executer():
    """Choix faits sur le site, que le worker applique dans kDrive."""
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE decision IN ('supprimer', 'garder') "
                         "ORDER BY kdrive_id").fetchall()


def import_groupe(groupe: str):
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE groupe = %s AND decision = 'page' ORDER BY ordre",
                         (groupe,)).fetchall()


def import_groupes(sur: bool) -> list[str]:
    with connect() as c:
        rows = c.execute("SELECT DISTINCT groupe FROM import_fichiers WHERE decision = 'page' AND sur = %s "
                         "ORDER BY groupe", (sur,)).fetchall()
    return [r["groupe"] for r in rows]


def import_groupes_a_fusionner() -> list[dict]:
    """Groupes de scans sûrs, avec le compte qui les a déposés (deux comptes peuvent avoir le même nom de groupe)."""
    with connect() as c:
        return c.execute("SELECT DISTINCT compte_id, groupe FROM import_fichiers WHERE decision = 'page' AND sur "
                         "ORDER BY groupe, compte_id").fetchall()


def variantes_de(kdrive_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM import_fichiers WHERE decision = 'variante' AND principal = %s "
                         "ORDER BY kdrive_id", (kdrive_id,)).fetchall()


def import_basculer(ancien: int, nouveau: int):
    """L'analyse du fichier principal a échoué : son autre format est analysé à sa place."""
    with connect() as c:
        c.execute("UPDATE import_fichiers SET decision = 'analyser', principal = NULL, raison = %s "
                  "WHERE kdrive_id = %s", ("l'autre format n'a pas pu être lu", nouveau))
        c.execute("UPDATE import_fichiers SET principal = %s WHERE decision = 'variante' AND principal = %s",
                  (nouveau, ancien))
        c.execute("UPDATE import_fichiers SET decision = 'variante', principal = %s WHERE kdrive_id = %s",
                  (nouveau, ancien))


@une_fois
def nb_import_a_confirmer() -> int:
    """Fichiers inutiles proposés à la suppression, scans au découpage incertain, documents peut-être personnels."""
    with connect() as c:
        return c.execute(
            _q("""SELECT (SELECT count(*) FROM import_fichiers WHERE decision = 'inutile' AND {A_MOI})
                    + (SELECT count(DISTINCT groupe) FROM import_fichiers WHERE decision = 'page' AND NOT sur AND {A_MOI})
                    + (SELECT count(*) FROM sensibles WHERE decision = 'doute' AND {A_MOI}) AS n""", A_MOI=sql.SQL(A_MOI))
        ).fetchone()["n"]


def import_bilan():
    """Par lot : combien de fichiers dans chaque état (page Import)."""
    with connect() as c:
        rows = c.execute(
            """SELECT f.lot, max(f.cree_le) AS le, count(*) AS total,
                      count(*) FILTER (WHERE f.decision IN ('analyser', 'fait', 'suspendu') AND f.categorie = 'document'
                                         AND f.principal IS NULL) AS documents,
                      count(*) FILTER (WHERE f.decision IN ('analyser', 'suspendu')) AS en_attente,
                      count(*) FILTER (WHERE f.decision = 'variante' OR (f.decision = 'fait' AND f.principal IS NOT NULL
                                                                         AND f.categorie = 'document')) AS variantes,
                      count(*) FILTER (WHERE f.decision = 'fusionne') AS pages_fusionnees,
                      count(DISTINCT f.groupe) FILTER (WHERE f.decision = 'fusionne') AS fusions,
                      count(*) FILTER (WHERE f.decision = 'inutile') AS inutiles,
                      count(*) FILTER (WHERE f.categorie <> 'document' AND f.decision IN ('supprimer', 'garder', 'fait'))
                        AS inutiles_traites,
                      l.resume, l.compris
               FROM import_fichiers f LEFT JOIN import_lots l ON l.lot = f.lot AND l.compte_id = f.compte_id
               GROUP BY f.compte_id, f.lot, l.resume, l.compris ORDER BY max(f.cree_le) DESC LIMIT 12""").fetchall()
    return rows


def import_dossiers(lot: str) -> dict[str, int]:
    """Dossiers d'un lot qui contiennent des documents gardés, avec leur nombre de documents."""
    with connect() as c:
        rows = c.execute(
            """SELECT regexp_replace(chemin, '/?[^/]*$', '') AS dossier, count(*) AS n FROM import_fichiers
               WHERE lot = %s AND categorie = 'document' AND decision IN ('analyser', 'fait', 'page')
                 AND principal IS NULL
               GROUP BY 1 ORDER BY 1""", (lot,)).fetchall()
    return {r["dossier"]: r["n"] for r in rows}


# --- Fiabilité : file d'attente, reprises, journal des appels à Claude ---------------

def statuts_kdrive(ids: list[int]) -> dict[int, dict]:
    """{kdrive_id: {statut, essais}} des fichiers déjà connus (une requête pour toute l'inbox)."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, statut, essais, relire, compte_id FROM documents WHERE kdrive_id = ANY(%s)",
                         (ids,)).fetchall()
    return {r["kdrive_id"]: r for r in rows}


def documents_orphelins(dans_inbox: list[int], limite: int = 10):
    """Documents restés « nouveau » alors que leur fichier n'est plus dans l'inbox.

    Ça arrivait quand le worker s'arrêtait entre le déplacement du scan et l'enregistrement
    de l'analyse : le fichier est rangé quelque part dans kDrive, il faut le relire.
    """
    with connect() as c:
        return c.execute(
            """SELECT * FROM documents WHERE statut = 'nouveau' AND NOT (kdrive_id = ANY(%s))
                 AND maj_le < now() - interval '30 minutes' ORDER BY id LIMIT %s""",
            (dans_inbox, limite)).fetchall()


def compter_essai(table: str, ligne_id: int) -> int:
    """Une panne de Claude de plus sur ce document ou cette révision ; renvoie le total."""
    if table not in ("documents", "revisions", "campagnes"):
        raise ValueError(table)
    with connect() as c:
        ligne = c.execute(_q("UPDATE {table} SET essais = essais + 1 WHERE id = %s RETURNING essais", table=sql.Identifier(table)),
                          (ligne_id,)).fetchone()
        return ligne["essais"] if ligne else 0   # supprimé entre-temps : plus rien à compter


def revisions_sans_pdf(limite: int = 5):
    """Révisions prêtes dont la copie PDF dans kDrive a échoué (kDrive en panne à ce moment-là)."""
    with connect() as c:
        return c.execute(
            """SELECT r.*, k.titre AS campagne_titre FROM revisions r LEFT JOIN campagnes k ON k.id = r.campagne_id
               WHERE r.statut = 'pret' AND r.kdrive_id IS NULL AND r.pdf_essais < 5 AND r.genre <> 'oral' AND NOT r.a_la_main
                 AND r.cree_le > now() - interval '30 days' ORDER BY r.id LIMIT %s""", (limite,)).fetchall()


def maj_pdf_revision(rev_id: int, kdrive_id: int | None):
    with connect() as c:
        c.execute("UPDATE revisions SET kdrive_id = coalesce(%s, kdrive_id), pdf_essais = pdf_essais + 1 "
                  "WHERE id = %s", (kdrive_id, rev_id))


def import_a_comprendre(lot: str, compte_id: int | None = None):
    """Le lot a besoin de la passe IA sur ses noms de dossiers, faite dès que Claude est disponible."""
    with connect() as c:
        c.execute("""INSERT INTO import_lots (compte_id, lot, a_comprendre) VALUES (coalesce(%s, claunote_compte(), 1), %s, true)
                     ON CONFLICT (compte_id, lot) DO UPDATE SET a_comprendre = true""", (compte_id, lot))


def lots_a_comprendre() -> list[dict]:
    """[{compte_id, lot}] : chaque lot est compris avec les matières de son compte."""
    with connect() as c:
        return c.execute("SELECT compte_id, lot FROM import_lots WHERE a_comprendre ORDER BY maj_le").fetchall()


def lot_compris(lot: str, compte_id: int | None = None):
    with connect() as c:
        c.execute("UPDATE import_lots SET a_comprendre = false, maj_le = now() "
                  "WHERE lot = %s AND compte_id = coalesce(%s, claunote_compte(), 1)", (lot, compte_id))


def journal_ia(tache: str, modele: str, resultat: str, duree: float = 0, jetons_entree: int = 0,
               jetons_sortie: int = 0, detail: str | None = None):
    with connect() as c:
        c.execute("INSERT INTO appels_ia (tache, modele, resultat, duree, jetons_entree, jetons_sortie, detail, "
                  "compte_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                  (tache or "?", modele, resultat, duree, jetons_entree, jetons_sortie, detail, compte_actuel()))


def appels_ia(limite: int = 25, compte_id: int | None = None, tous: bool = True):
    """Derniers appels à Claude (page État) : tous pour l'admin, sinon seulement ceux de ce compte."""
    with connect() as c:
        if tous:
            return c.execute("SELECT * FROM appels_ia ORDER BY id DESC LIMIT %s", (limite,)).fetchall()
        return c.execute("SELECT * FROM appels_ia WHERE compte_id = %s ORDER BY id DESC LIMIT %s",
                         (compte_id, limite)).fetchall()


def bilan_ia(heures: int = 24, compte_id: int | None = None, tous: bool = True):
    """Appels réussis par modèle sur les dernières heures (page État) : tous pour l'admin, sinon ceux du compte."""
    with connect() as c:
        if not tous:
            return c.execute(
                """SELECT modele, count(*) FILTER (WHERE resultat = 'ok') AS appels,
                          count(*) FILTER (WHERE resultat = 'escalade') AS escalades,
                          coalesce(round(sum(duree) FILTER (WHERE resultat = 'ok') / 60), 0) AS minutes,
                          coalesce(sum(jetons_sortie), 0) AS jetons_sortie
                   FROM appels_ia WHERE le > now() - make_interval(hours => %s) AND compte_id = %s
                   GROUP BY modele ORDER BY appels DESC""", (heures, compte_id)).fetchall()
        return c.execute(
            """SELECT modele, count(*) FILTER (WHERE resultat = 'ok') AS appels,
                      count(*) FILTER (WHERE resultat = 'escalade') AS escalades,
                      coalesce(round(sum(duree) FILTER (WHERE resultat = 'ok') / 60), 0) AS minutes,
                      coalesce(sum(jetons_sortie), 0) AS jetons_sortie
               FROM appels_ia WHERE le > now() - make_interval(hours => %s)
               GROUP BY modele ORDER BY appels DESC""", (heures,)).fetchall()


def appels_ia_depuis(compte_id: int, depuis) -> int:
    """Appels à Claude lancés pour ce compte depuis `depuis` (plafond.py)."""
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM appels_ia WHERE compte_id = %s AND le >= %s",
                         (compte_id, depuis)).fetchone()["n"]


def bilan_ia_comptes(heures: int = 24):
    """Appels à Claude par compte sur les dernières heures (page État) : qui consomme le forfait."""
    with connect() as c:
        return c.execute(
            """SELECT a.compte_id, coalesce(k.nom, k.identifiant) AS nom, count(*) AS appels,
                      coalesce(sum(a.jetons_sortie), 0) AS jetons_sortie
               FROM appels_ia a LEFT JOIN comptes k ON k.id = a.compte_id
               WHERE a.le > now() - make_interval(hours => %s)
               GROUP BY a.compte_id, k.nom, k.identifiant ORDER BY appels DESC""", (heures,)).fetchall()


def file_attente() -> dict:
    """Ce qui attend le worker (page État et bandeau). Oraux, révisions, campagnes, référentiels : fil prioritaire ;
    reclassements puis scans : tour de fond."""
    with connect() as c:
        return c.execute(
            """SELECT (SELECT count(*) FROM import_fichiers f LEFT JOIN documents d ON d.kdrive_id = f.kdrive_id
                        WHERE f.decision = 'analyser' AND f.categorie = 'document'
                          AND coalesce(d.statut, 'nouveau') = 'nouveau') AS scans,
                      (SELECT count(*) FROM documents WHERE statut = 'reclasser') AS reclassements,
                      (SELECT count(*) FROM revisions WHERE statut = 'en_attente') AS revisions,
                      (SELECT count(*) FROM campagnes WHERE statut = 'en_attente') AS campagnes,
                      (SELECT count(*) FROM revisions WHERE genre = 'oral' AND statut = 'pret'
                                                        AND oral->>'statut' = 'a_corriger') AS oraux,
                      (SELECT count(*) FROM formations WHERE statut IN ('a_chercher', 'en_cours')) AS referentiels"""
        ).fetchone()


# --- Documents personnels (sensible.py) --------------------------------------------------

def sensible_noter(kdrive_id: int, nom: str, chemin: str, categorie: str | None, raisons: list[str],
                   decision: str, pages: str | None = None) -> int:
    with connect() as c:
        return c.execute(
            """INSERT INTO sensibles (kdrive_id, nom, chemin, categorie, raisons, pages, decision)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (kdrive_id, nom, chemin, categorie, raisons, pages, decision)).fetchone()["id"]


def sensible_decision(kdrive_id: int) -> str | None:
    """Dernière décision connue pour ce fichier (« analyser » : tu as dit que ce n'était pas personnel)."""
    with connect() as c:
        r = c.execute("SELECT decision FROM sensibles WHERE kdrive_id = %s ORDER BY id DESC LIMIT 1",
                      (kdrive_id,)).fetchone()
    return r["decision"] if r else None


def sensibles(decision: str | None = None, jours: int = 30):
    with connect() as c:
        if decision:
            return c.execute("SELECT * FROM sensibles WHERE decision = %s ORDER BY id DESC", (decision,)).fetchall()
        return c.execute("SELECT * FROM sensibles WHERE decision IN ('corbeille', 'supprime') "
                         "AND le > now() - make_interval(days => %s) ORDER BY id DESC LIMIT 100", (jours,)).fetchall()


def sensible_choisir(ids: list[int], decision: str) -> list[dict]:
    """Doutes tranchés sur le site ; renvoie les lignes concernées."""
    with connect() as c:
        return c.execute("UPDATE sensibles SET decision = %s, le = now() WHERE id = ANY(%s) AND decision = 'doute' "
                         "RETURNING *", (decision, ids)).fetchall()


# --- Gros scans découpés (decoupage.py) -----------------------------------------------------

def decoupage(kdrive_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM decoupages WHERE kdrive_id = %s", (kdrive_id,)).fetchone()


def decoupage_maj(kdrive_id: int, **champs):
    """Crée ou complète l'état d'un découpage (reprise après une limite, une panne, un redémarrage)."""
    permis = {"nom", "chemin", "pages", "statut", "lecture", "coupes", "plan"}
    champs = {k: (Jsonb(v) if k in {"lecture", "coupes", "plan"} and v is not None else v)
              for k, v in champs.items() if k in permis}
    cols = ["kdrive_id", *champs]
    maj = sql.SQL(", ").join([*(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(k)) for k in champs),
                              sql.SQL("maj_le = now()")])
    with connect() as c:
        c.execute(_q("INSERT INTO decoupages ({cols}) VALUES ({valeurs}) "
                     "ON CONFLICT (kdrive_id) DO UPDATE SET {maj}", cols=sql.SQL(", ").join(map(sql.Identifier, cols)),
                     valeurs=sql.SQL(", ").join([sql.Placeholder()] * len(cols)), maj=maj), (kdrive_id, *champs.values()))


def decoupages(limite: int = 10):
    with connect() as c:
        return c.execute("SELECT kdrive_id, nom, chemin, pages, statut, plan, coupes, maj_le FROM decoupages "
                         "ORDER BY maj_le DESC LIMIT %s", (limite,)).fetchall()


# --- Demander (chat) -----------------------------------------------------------

def cours_pour_question(requete: str, niveau: str | None = None, matiere: str | None = None, limite: int = 5,
                        avec_texte: bool = False, statuts=("classe",)):
    """Cours classés qui contiennent des mots de la question (« mot1 | mot2 »), les plus pertinents d'abord,
    avec un extrait où les mots sont entre ** (Markdown gras)."""
    if not requete.strip():
        return []
    texte = sql.SQL(", transcription" if avec_texte else "")
    with connect() as c:
        return c.execute(
            _q("""SELECT id, nom, titre, niveau, matiere, type, statut, compte_id, resume{texte},
                       ts_headline('french', coalesce(transcription, ''), requete,
                                   'StartSel=**, StopSel=**, MaxFragments=2, MaxWords=35, MinWords=12, '
                                   'FragmentDelimiter=" … "') AS extrait
                FROM documents, to_tsquery('french', %(q)s) AS requete
                WHERE statut = ANY(%(statuts)s) AND recherche @@ requete
                  AND (%(niveau)s::text IS NULL OR niveau = %(niveau)s)
                  AND (%(matiere)s::text IS NULL OR matiere = %(matiere)s)
                ORDER BY ts_rank(recherche, requete) DESC LIMIT %(limite)s""", texte=texte),
            {"q": requete, "niveau": niveau or None, "matiere": matiere or None, "limite": limite,
             "statuts": list(statuts)}).fetchall()


def creer_conversation(titre: str, niveau: str | None = None, matiere: str | None = None) -> int:
    with connect() as c:
        return c.execute("INSERT INTO conversations (titre, niveau, matiere) VALUES (%s, %s, %s) RETURNING id",
                         (titre, niveau or None, matiere or None)).fetchone()["id"]


def conversation(conv_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM conversations WHERE id = %s", (conv_id,)).fetchone()


def conversations(limite: int = 20):
    with connect() as c:
        return c.execute("SELECT k.*, count(m.id) AS nb FROM conversations k LEFT JOIN messages m "
                         "ON m.conversation_id = k.id GROUP BY k.id ORDER BY k.maj_le DESC LIMIT %s",
                         (limite,)).fetchall()


def ajouter_message(conv_id: int, role: str, contenu: str = "", statut: str = "pret", reperes=None, web=None,
                    modele: str | None = None, passage: dict | None = None) -> int:
    """`passage` : extrait d'un cours à expliquer, {"doc", "titre", "texte"} (question.py), à part de la question."""
    with connect() as c, c.transaction():
        c.execute("UPDATE conversations SET maj_le = now() WHERE id = %s", (conv_id,))
        return c.execute(
            "INSERT INTO messages (conversation_id, role, contenu, statut, reperes, sources_web, modele, passage) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (conv_id, role, contenu, statut, Jsonb(reperes or {}), Jsonb(web or []), modele,
             Jsonb(passage) if passage else None)).fetchone()["id"]


def message(msg_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM messages WHERE id = %s", (msg_id,)).fetchone()


def messages(conv_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM messages WHERE conversation_id = %s ORDER BY id", (conv_id,)).fetchall()


def maj_message(msg_id: int, statut: str, contenu: str = "", reperes=None, web=None, modele: str | None = None,
                erreur: str | None = None, role: str | None = None, detail: str | None = None):
    """`role` : « local » quand l'IA, en pause, a été remplacée par la recherche dans les cours."""
    with connect() as c:
        c.execute("UPDATE messages SET statut = %s, contenu = %s, reperes = %s, sources_web = %s, modele = %s, "
                  "erreur = %s, role = coalesce(%s, role), detail = %s WHERE id = %s",
                  (statut, contenu, Jsonb(reperes or {}), Jsonb(web or []), modele, erreur, role, detail, msg_id))


def voisins(requete: str, limite: int = 12):
    """Cours classés qui partagent le plus de mots avec un texte (classement sans IA, local.py)."""
    if not requete.strip():
        return []
    with connect() as c:
        return c.execute(
            """SELECT id, niveau, matiere, type, ts_rank(recherche, requete) AS score
               FROM documents, to_tsquery('french', %s) AS requete
               WHERE statut = 'classe' AND recherche @@ requete
               ORDER BY score DESC LIMIT %s""", (requete, limite)).fetchall()


# --- File d'analyse (page Analyses) ------------------------------------------------------

def file_analyse(limite: int = 200):
    """Fichiers de l'inbox qui attendent l'analyse (ou suspendus), les documents des profs d'abord."""
    with connect() as c:
        return c.execute(
            """SELECT f.kdrive_id, f.nom, f.chemin, f.lot, f.taille, f.decision, f.moteur, f.cree_le,
                      d.id AS doc_id, coalesce(d.essais, 0) AS essais, coalesce(d.relire, false) AS attend_claude
               FROM import_fichiers f LEFT JOIN documents d ON d.kdrive_id = f.kdrive_id
               WHERE f.categorie = 'document' AND f.decision IN ('analyser', 'suspendu') AND NOT f.dossier
                 AND coalesce(d.statut, 'nouveau') = 'nouveau'
               ORDER BY f.decision = 'suspendu', f.chemin NOT LIKE 'Pronote/%%', f.cree_le, f.chemin
               LIMIT %s""", (limite,)).fetchall()


def file_choisir(ids: list[int], action: str) -> int:
    """Action de masse sur la file : suspendre, reprendre, local, claude, auto (selon le réglage), supprimer."""
    changement = {"suspendre": "decision = 'suspendu'", "reprendre": "decision = 'analyser'", "local": "moteur = 'local'",
                  "claude": "moteur = 'claude'", "auto": "moteur = NULL", "supprimer": "decision = 'supprimer'"}[action]
    avant = {"suspendre": "('analyser')", "reprendre": "('suspendu')"}.get(action, "('analyser', 'suspendu')")
    with connect() as c, c.transaction():
        n = c.execute(_q("UPDATE import_fichiers SET {changement} WHERE kdrive_id = ANY(%s) AND decision IN {avant}",
                         changement=sql.SQL(changement), avant=sql.SQL(avant)),
                      (ids,)).rowcount
        if action == "supprimer":  # analyse jamais finie : rien à garder
            c.execute("DELETE FROM documents WHERE kdrive_id = ANY(%s) AND statut = 'nouveau'", (ids,))
    return n


def import_choix(ids: list[int]) -> tuple[set[int], dict[int, str]]:
    """(fichiers suspendus, {fichier: moteur choisi à la main}) parmi ces fichiers de l'inbox."""
    with connect() as c:
        rows = c.execute("SELECT kdrive_id, decision, moteur FROM import_fichiers WHERE kdrive_id = ANY(%s) "
                         "AND (decision = 'suspendu' OR moteur IS NOT NULL)", (ids,)).fetchall()
    return ({r["kdrive_id"] for r in rows if r["decision"] == "suspendu"},
            {r["kdrive_id"]: r["moteur"] for r in rows if r["moteur"]})


def a_relire(limite: int = 10, sauf=()):
    """Documents analysés sans Claude, à relire par Claude quand il est disponible ; ceux qui l'ont déjà fait planter
    en dernier. `sauf` : comptes au plafond du jour (leurs relectures attendent demain sans boucher la file)."""
    with connect() as c:
        return c.execute("SELECT * FROM documents WHERE relire AND statut NOT IN ('nouveau', 'reclasser') "
                         "AND NOT (compte_id = ANY(%s)) ORDER BY essais, maj_le LIMIT %s",
                         (list(sauf), limite)).fetchall()


def nb_a_relire() -> int:
    with connect() as c:
        return c.execute("SELECT count(*) AS n FROM documents WHERE relire AND statut NOT IN ('nouveau', 'reclasser')"
                         ).fetchone()["n"]


def marquer_relire(ids: list[int], valeur: bool = True) -> int:
    with connect() as c:
        return c.execute("UPDATE documents SET relire = %s WHERE id = ANY(%s) AND statut NOT IN ('nouveau', 'reclasser')",
                         (valeur, ids)).rowcount


def annuler_relectures() -> int:
    with connect() as c:
        return c.execute("UPDATE documents SET relire = false WHERE relire").rowcount


def noter_controle(tache: str, accord: bool, detail: str = ""):
    with connect() as c:
        c.execute("INSERT INTO controles (tache, accord, detail) VALUES (%s, %s, %s)", (tache, accord, detail[:500]))


def fiabilite_locale(jours: int = 30) -> dict:
    """Accord du modèle local avec Claude sur les contrôles récents."""
    with connect() as c:
        r = c.execute("SELECT count(*) AS n, count(*) FILTER (WHERE accord) AS accords FROM controles "
                      "WHERE le > now() - make_interval(days => %s)", (jours,)).fetchone()
        derniers = c.execute("SELECT le, tache, accord, detail FROM controles ORDER BY le DESC LIMIT 8").fetchall()
    return {"n": r["n"], "accords": r["accords"], "taux": r["accords"] / r["n"] if r["n"] else None,
            "derniers": derniers}


# --- Passages (index.py) -----------------------------------------------------------------

STATUTS_UTILES = ("classe", "a_verifier", "hors_cours")  # tout ce qui a été lu, même rangé à part
BONUS_TAG = 0.1   # la question nomme un tag du cours : passe devant les passages aussi proches (modele_sens.py, similitudes)
_vecteurs = {"ok": None}


def vecteurs_possibles() -> bool:
    """pgvector est installé dans la base (image pgvector/pgvector de docker-compose)."""
    if _vecteurs["ok"] is None:
        with connect() as c:
            _vecteurs["ok"] = c.execute("SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                                        "WHERE table_name = 'passages' AND column_name = 'vecteur') AS ok"
                                        ).fetchone()["ok"]
    return _vecteurs["ok"]


def a_indexer(limite: int = 20):
    """Documents lus dont les passages manquent ou sont plus anciens que la dernière modification."""
    with connect() as c:
        return c.execute("SELECT id, nom, titre, transcription FROM documents WHERE statut = ANY(%s) "
                         "AND coalesce(transcription, '') <> '' AND (indexe_le IS NULL OR indexe_le < maj_le) "
                         "ORDER BY maj_le DESC LIMIT %s", (list(STATUTS_UTILES), limite)).fetchall()


def passages_existants(doc_id: int) -> list[tuple[str, str | None]]:
    """(texte, vecteur) des passages déjà indexés d'un document, dans l'ordre (vecteur en texte pgvector ; None s'il
    vient d'un autre modèle : à recalculer)."""
    with connect() as c:
        colonne = sql.SQL("CASE WHEN sens_par = %(m)s THEN vecteur::text END" if vecteurs_possibles() else "NULL")
        return [(r["texte"], r["v"]) for r in c.execute(
            _q("SELECT texte, {colonne} AS v FROM passages WHERE document_id = %(d)s ORDER BY rang", colonne=colonne),
            {"d": doc_id, "m": modele_sens.SIGNATURE}).fetchall()]


def marquer_indexe(doc_id: int):
    """Texte inchangé depuis le dernier index : rien à refaire, on note seulement la date."""
    with connect() as c:
        c.execute("UPDATE documents SET indexe_le = now() WHERE id = %s", (doc_id,))


def remplacer_passages(doc_id: int, textes: list[str], vecteurs: list | None = None):
    """`vecteurs` : un par passage (None pour un passage dont le sens sera calculé plus tard), ou None."""
    avec = vecteurs is not None and vecteurs_possibles()
    with connect() as c, c.transaction():
        c.execute("DELETE FROM passages WHERE document_id = %s", (doc_id,))
        for rang, texte in enumerate(textes):
            if avec and vecteurs[rang] is not None:
                c.execute("INSERT INTO passages (document_id, rang, texte, vecteur, sens_par) VALUES (%s, %s, %s, %s::vector, %s)",
                          (doc_id, rang, texte, str(vecteurs[rang]), modele_sens.SIGNATURE))
            else:
                c.execute("INSERT INTO passages (document_id, rang, texte) VALUES (%s, %s, %s)", (doc_id, rang, texte))
        c.execute("UPDATE documents SET indexe_le = now() WHERE id = %s", (doc_id,))


def passages_sans_vecteur(limite: int = 64):
    """Passages dont le sens manque, ou a été calculé par un autre modèle ; les plus récents d'abord."""
    if not vecteurs_possibles():
        return []
    with connect() as c:
        # Trois morceaux, chacun lu dans l'ordre de l'index (sens_par, id) : avec un seul « différent de », la base
        # relirait et trierait tous les passages restants à chaque lot
        return c.execute(
            """SELECT p.id, p.texte, d.titre, d.nom FROM (
                   (SELECT id FROM passages WHERE sens_par IS NULL ORDER BY sens_par, id DESC LIMIT %(n)s)
                   UNION ALL (SELECT id FROM passages WHERE sens_par < %(m)s ORDER BY sens_par, id DESC LIMIT %(n)s)
                   UNION ALL (SELECT id FROM passages WHERE sens_par > %(m)s ORDER BY sens_par, id DESC LIMIT %(n)s)) x
               JOIN passages p ON p.id = x.id JOIN documents d ON d.id = p.document_id ORDER BY p.id DESC LIMIT %(n)s""",
            {"n": limite, "m": modele_sens.SIGNATURE}).fetchall()


def poser_vecteurs(ids: list[int], vecteurs: list):
    with connect() as c, c.transaction():
        for i, v in zip(ids, vecteurs):
            c.execute("UPDATE passages SET vecteur = %s::vector, sens_par = %s WHERE id = %s",
                      (str(v), modele_sens.SIGNATURE, i))


def bilan_index() -> dict:
    vecteurs = vecteurs_possibles()   # lu avant : sinon deux connexions prises à la fois
    with connect() as c:
        r = c.execute(
            """SELECT (SELECT count(*) FROM documents WHERE statut = ANY(%(s)s)
                        AND coalesce(transcription, '') <> '') AS documents,
                      (SELECT count(*) FROM documents WHERE statut = ANY(%(s)s) AND coalesce(transcription, '') <> ''
                        AND indexe_le IS NOT NULL AND indexe_le >= maj_le) AS indexes,
                      (SELECT count(*) FROM passages) AS passages""", {"s": list(STATUTS_UTILES)}).fetchone()
        # Ceux du modèle actuel, comptés dans l'index (passages_sens_par) sans ouvrir chaque passage
        r["vecteurs"] = c.execute("SELECT count(*) AS n FROM passages WHERE sens_par = %s",
                                  (modele_sens.SIGNATURE,)).fetchone()["n"] if vecteurs else None
    return r


def _filtres_passages(niveau, matiere, statuts, sauf_matieres=None) -> tuple[sql.SQL, dict]:
    return (sql.SQL("d.statut = ANY(%(statuts)s) AND (%(niveau)s::text IS NULL OR d.niveau = %(niveau)s) "
                    "AND (%(matiere)s::text IS NULL OR d.matiere = %(matiere)s) "
                    "AND coalesce(d.matiere, '') <> ALL(%(sauf)s::text[])"),
            {"statuts": list(statuts), "niveau": niveau or None, "matiere": matiere or None,
             "sauf": [m for m in (sauf_matieres or []) if m]})


def chercher_passages(requete: str, vecteur: list | None = None, niveau: str | None = None,
                      matiere: str | None = None, limite: int = 8, statuts=STATUTS_UTILES,
                      sauf_matieres: list[str] | None = None, tags: list[str] | None = None) -> list[dict]:
    """Passages les plus utiles pour une question : le sens d'abord, les mots départagent (modele_sens.py).

        note = similitude du sens + POIDS_MOTS × score des mots (0 à 1) + BONUS_TAG si le cours porte un tag nommé

    Chaque passage vient avec son document et un extrait où les mots de la question sont en **gras**.
    `sauf_matieres` : chercher ailleurs que dans ces matières (autres_matieres.py). La visibilité est celle
    du compte en cours (row-level security sur documents et passages).
    `tags` : la question nomme ces tags (tags.dans_texte) ; les passages des cours qui les portent remontent.
    """
    where, p = _filtres_passages(niveau, matiere, statuts, sauf_matieres)
    p["tags"] = list(tags or [])
    notes: dict[int, float] = {}
    sens_la = vecteur is not None and vecteurs_possibles()
    if sens_la:
        p.update(v=str(vecteur), dmax=modele_sens.DISTANCE_PASSAGES, m=modele_sens.SIGNATURE)
    with connect() as c:
        if sens_la:
            # Calcul exact sur les passages visibles (MATERIALIZED : l'index des vecteurs ne sert pas). L'index rend
            # les plus proches de TOUS les comptes, puis la règle retire ceux des autres : il en manquait la moitié
            for r in c.execute(
                    _q("""WITH visibles AS MATERIALIZED (
                              SELECT p.id, d.tags && %(tags)s::text[] AS du_tag, p.vecteur <=> %(v)s::vector AS distance
                              FROM passages p JOIN documents d ON d.id = p.document_id
                              WHERE {where} AND p.sens_par = %(m)s)
                          SELECT id, du_tag, distance FROM visibles WHERE distance < %(dmax)s ORDER BY distance LIMIT 25""",
                       where=where), p).fetchall():
                notes[r["id"]] = 1 - r["distance"] + (BONUS_TAG if r["du_tag"] else 0)
        if requete.strip():
            distance = sql.SQL("CASE WHEN p.sens_par = %(m)s THEN p.vecteur <=> %(v)s::vector END" if sens_la else "NULL::float")
            mots = c.execute(
                _q("""SELECT p.id, d.tags && %(tags)s::text[] AS du_tag, ts_rank(p.recherche, requete) AS mots, {distance} AS distance
                    FROM passages p JOIN documents d ON d.id = p.document_id, to_tsquery('french', %(q)s) AS requete
                    WHERE {where} AND p.recherche @@ requete ORDER BY mots DESC LIMIT 25""", where=where, distance=distance),
                {**p, "q": requete}).fetchall()
            for r in mots:
                if r["id"] not in notes:
                    notes[r["id"]] = (modele_sens.SIMILITUDE_INCONNUE if r["distance"] is None else 1 - r["distance"]) \
                        + (BONUS_TAG if r["du_tag"] else 0)
                notes[r["id"]] += modele_sens.POIDS_MOTS * r["mots"] / (mots[0]["mots"] or 1)
        meilleurs = sorted(notes, key=notes.get, reverse=True)[:limite]
        if not meilleurs:
            return []
        lignes = c.execute(
            """SELECT p.id, p.document_id, p.rang, p.texte, d.nom, d.titre, d.niveau, d.matiere, d.type, d.statut, d.compte_id, d.tags,
                      ts_headline('french', p.texte, to_tsquery('french', %(q)s),
                                  'StartSel=**, StopSel=**, MaxFragments=2, MaxWords=40, MinWords=15, '
                                  'FragmentDelimiter=" … "') AS extrait
               FROM passages p JOIN documents d ON d.id = p.document_id WHERE p.id = ANY(%(ids)s)""",
            {"q": requete or "", "ids": meilleurs}).fetchall()
    par_id = {l["id"]: l for l in lignes}
    return [par_id[i] for i in meilleurs if i in par_id]


# --- Actualités (actualites.py) ------------------------------------------------

# Ce qui va dans « Pour toi » : un sujet suivi (jugé assez important par l'IA quand elle a trié), ou un flux
# marqué « tout m'intéresse »
PERTINENT = ("((cardinality(a.sujets) > 0 AND (a.tri <> 'ia' OR a.score >= %(seuil)s)) OR f.notifier)")
# Nombre de sources différentes qui racontent la même information (sur 3 jours) : une histoire très reprise compte plus
COUVERTURE = ("(CASE WHEN a.evenement IS NULL THEN 1 ELSE (SELECT count(DISTINCT a2.flux_id) FROM articles a2 "
              "WHERE a2.evenement = a.evenement AND a2.compte_id = a.compte_id AND a2.publie_le > a.publie_le - interval '3 days' "
              "AND a2.publie_le < a.publie_le + interval '3 days') END)")
SEUIL_POUR_TOI = 0.5


def _du_compte(alias: str = "a") -> sql.Composable:
    """Filtre explicite sur le compte en cours, en plus de la row-level security : la règle de la base
    (« compte_id = claunote_compte() OR claunote_tout() ») ne peut pas se servir d'un index, la base lisait alors les
    articles de tous les comptes, ligne par ligne. Rien de plus large que la règle : « Tout voir » et le travail
    interne (sans compte) gardent tout."""
    ctx = _compte.get()
    if not alias.isidentifier():   # alias de table écrit dans le code (« a », « d »…), jamais une saisie
        raise ValueError(alias)
    return sql.SQL("{}.compte_id = {}").format(sql.SQL(alias), sql.Literal(int(ctx[0]))) if ctx and not ctx[1] \
        else sql.SQL("true")


@contextmanager
def _ids_sans_rls(c):
    """Le temps du bloc, la connexion lit en propriétaire des tables, sans la row-level security, pour choisir des
    identifiants : d'articles avec un filtre explicite sur le compte (_du_compte, exactement la règle par_compte des
    articles), ou de documents qui contiennent une recherche. Sous la règle, la base ne peut pas se servir des index
    du texte (recherche @@, LIKE des trigrammes : fonctions non « leakproof », évaluées seulement après la règle) :
    une recherche lisait toute la table, articles des autres comptes compris (~650 Mo avec trois fils en miroir).
    Les lignes montrées sont toujours relues ensuite sous la règle, par leurs identifiants : rien d'un autre compte
    ne peut s'afficher, même par erreur. SET LOCAL : la règle revient à la fin de la transaction, erreur comprise."""
    if _compte.get() is None:   # travail interne : déjà sans règle
        yield
        return
    with c.transaction():
        c.execute("SET LOCAL ROLE NONE")
        yield


# Lecture/écriture en propriétaire des tables, le temps d'un bloc (mêmes garanties : la lecture seule de « Voir en
# tant que » reste, la règle revient à la fin de la transaction)
_proprietaire = _ids_sans_rls


def sujets(comptes: bool = True):
    """Sujets suivis ; comptes=False : sans le nombre d'articles de chacun (la page Actualités n'en montre pas, le
    worker non plus : il les relisait une quinzaine de fois par tour de 30 s, toute la table des articles de chaque
    compte à chaque fois)."""
    if not comptes:
        with connect() as c:
            return c.execute("""SELECT s.*, f.id AS recherche_id, f.erreur AS recherche_erreur, NULL::bigint AS n
                                FROM sujets s LEFT JOIN flux f ON f.sujet_id = s.id ORDER BY s.nom""").fetchall()
    with connect() as c:
        return c.execute(
            # Les articles comptés en un seul passage (avant : un parcours complet de la table par sujet)
            _q("""SELECT s.*, f.id AS recherche_id, f.erreur AS recherche_erreur, coalesce(c.n, 0) AS n
               FROM sujets s LEFT JOIN flux f ON f.sujet_id = s.id
               LEFT JOIN (SELECT x.sujet, count(*) AS n FROM articles a, unnest(a.sujets) AS x(sujet)
                          WHERE {compte} AND (a.tri <> 'ia' OR a.score >= %s) GROUP BY x.sujet) c ON c.sujet = s.id
               ORDER BY s.nom""", compte=_du_compte()), (SEUIL_POUR_TOI,)).fetchall()


def sujet_ajouter(nom: str, description: str, mots_cles: list[str], notifier: bool = True) -> int | None:
    with connect() as c:
        r = c.execute("INSERT INTO sujets (nom, description, mots_cles, notifier) VALUES (%s, %s, %s, %s) "
                      "ON CONFLICT (compte_id, nom) DO NOTHING RETURNING id", (nom, description, mots_cles, notifier)).fetchone()
        return r["id"] if r else None


def sujet_maj(sujet_id: int, **champs):
    champs = {k: v for k, v in champs.items() if k in {"nom", "description", "mots_cles", "notifier"}}
    if champs:
        with connect() as c:
            c.execute(_q("UPDATE sujets SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), sujet_id))


def sujet_supprimer(sujet_id: int):
    with connect() as c:
        c.execute("UPDATE articles SET sujets = array_remove(sujets, %s) WHERE %s = ANY(sujets)", (sujet_id, sujet_id))
        c.execute("DELETE FROM sujets WHERE id = %s", (sujet_id,))


def flux_liste(comptes: bool = True):
    """Sources ; comptes=False : sans leurs nombres d'articles ni leur dernier article (inutiles sur la page Actualités
    et pour le worker ; seule la page Sources les montre)."""
    if not comptes:
        with connect() as c:
            return c.execute(
                """SELECT f.*, s.nom AS sujet, NULL::bigint AS n, NULL::bigint AS non_lus, NULL::timestamptz AS dernier,
                          NULL::text AS media
                   FROM flux f LEFT JOIN sujets s ON s.id = f.sujet_id
                   ORDER BY f.sujet_id IS NOT NULL, lower(coalesce(nullif(f.titre, ''), f.url))""").fetchall()
    with connect() as c:
        return c.execute(
            # Les comptes de chaque source en un seul passage (avant : 4 sous-requêtes par source, ~4 s avec 75 sources)
            _q("""SELECT f.*, s.nom AS sujet, coalesce(c.n, 0) AS n, coalesce(c.non_lus, 0) AS non_lus, c.dernier,
                      (SELECT a.media FROM articles a WHERE a.flux_id = f.id ORDER BY a.publie_le DESC LIMIT 1) AS media
               FROM flux f LEFT JOIN sujets s ON s.id = f.sujet_id
               LEFT JOIN (SELECT a.flux_id, count(*) AS n, count(*) FILTER (WHERE NOT a.lu) AS non_lus,
                                 max(a.publie_le) AS dernier
                          FROM articles a WHERE {compte} GROUP BY a.flux_id) c ON c.flux_id = f.id
               ORDER BY f.sujet_id IS NOT NULL, lower(coalesce(nullif(f.titre, ''), f.url))""", compte=_du_compte())).fetchall()


def flux_ajouter(url: str, titre: str = "", site: str = "", sujet_id: int | None = None,
                 notifier: bool = False, categorie: str = "") -> int:
    with connect() as c:
        return c.execute(
            """INSERT INTO flux (url, titre, site, sujet_id, notifier, categorie) VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (compte_id, url) DO UPDATE SET titre = coalesce(nullif(EXCLUDED.titre, ''), flux.titre),
                   categorie = coalesce(nullif(flux.categorie, ''), EXCLUDED.categorie)
               RETURNING id""", (url, titre, site, sujet_id, notifier, categorie)).fetchone()["id"]


def flux_maj(flux_id: int, **champs):
    champs = {k: v for k, v in champs.items()
              if k in {"titre", "site", "notifier", "etag", "modifie", "releve_le", "erreur", "echecs", "url", "categorie"}}
    if champs:
        with connect() as c:
            c.execute(_q("UPDATE flux SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), flux_id))


def flux_supprimer(flux_id: int):
    with connect() as c:
        c.execute("DELETE FROM flux WHERE id = %s", (flux_id,))


def articles_ajouter(flux_id: int, items: list[dict], annonce: bool) -> int:
    """Ajoute les nouveaux articles d'un flux (ceux déjà vus, même dans un autre flux, sont ignorés)."""
    n = 0
    with connect() as c:
        for i in items:
            r = c.execute(
                """INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, sujets, tri, annonce, image,
                                       media, media_url, duree)
                   VALUES (%(flux)s, %(cle)s, %(lien)s, %(titre)s, %(extrait)s, %(publie_le)s, %(sujets)s,
                           %(tri)s, %(annonce)s, %(image)s, %(media)s, %(media_url)s, %(duree)s)
                   ON CONFLICT (compte_id, cle) DO NOTHING RETURNING id""",
                {"flux": flux_id, "annonce": annonce, "tri": "attente", "sujets": [], "image": "", "media": "",
                 "media_url": "", "duree": None, **i}).fetchone()
            n += r is not None
    return n


def articles_a_trier(limite: int = 200):
    with connect() as c:
        return c.execute(
            """SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source FROM articles a JOIN flux f ON f.id = a.flux_id
               WHERE a.tri = 'attente' ORDER BY a.publie_le DESC LIMIT %s""", (limite,)).fetchall()


def articles_trier(resultats: list[dict]):
    """resultats : {id, tri, sujets, score, pourquoi} pour chaque article trié."""
    with connect() as c:
        for r in resultats:
            c.execute("UPDATE articles SET tri = %(tri)s, sujets = %(sujets)s, score = %(score)s, "
                      "pourquoi = %(pourquoi)s, alerte = %(alerte)s, evenement = %(evenement)s, notion = %(notion)s, "
                      "titre_ia = %(titre_ia)s WHERE id = %(id)s",
                      {"alerte": False, "evenement": None, "notion": None, "titre_ia": None, **r})


def articles_reprendre(heures: int) -> int:
    """Les articles récents rangés par mots-clés faute d'IA repassent au tri."""
    with connect() as c:
        return c.execute(_q("UPDATE articles a SET tri = 'attente' WHERE a.tri = 'mots_cles' AND a.score IS NULL "
                            "AND a.publie_le > now() - make_interval(hours => %s) AND {compte}", compte=_du_compte()),
                         (heures,)).rowcount


def articles_alerter(ids: list[int]):
    """Passe ces articles en alerte (histoire urgente très reprise, vue par « L'essentiel ») : ils sonnent au tour
    suivant (articles_a_annoncer reprend les alertes récentes même déjà décidées), une fois par événement."""
    if not ids:
        return
    with connect() as c:
        c.execute(_q("UPDATE articles a SET alerte = true WHERE a.id = ANY(%s) AND NOT a.alerte AND {compte}", compte=_du_compte()),
                  (list(ids),))


def articles_a_annoncer(jours_alertes: int = 2):
    """Articles triés pas encore décidés, plus les alertes récentes même déjà décidées : une alerte apparue
    après coup (articles relus quand un sujet change, premier relevé d'un nouveau flux) sonne quand même.
    Le doublon est évité par la clé de la notification (`actu-alerte:…`), pas par `annonce`."""
    with connect() as c:
        return c.execute(
            # Filtre explicite sur le compte (index articles_compte_alerte) : avant, chaque compte relisait les articles
            # de 2 jours de tous les comptes, à chaque tour de 30 s du worker
            _q("""SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, f.notifier AS flux_notifier
               FROM articles a JOIN flux f ON f.id = a.flux_id
               WHERE {compte} AND a.tri <> 'attente'
                 AND (NOT a.annonce OR (a.alerte AND a.publie_le > now() - make_interval(days => %s)))
               ORDER BY a.publie_le""", compte=_du_compte()), (jours_alertes,)).fetchall()


def alerte_deja_envoyee(cles: list[str], cves: list[str], jours: int = 7, compte_id: int | None = None,
                        sonnees: bool = False) -> bool:
    """Une de ces clés a déjà servi, ou une alerte des derniers jours pour ce compte (None : les admins)
    citait déjà une de ces CVE. Chaque compte a la sienne : l'alerte d'un autre ne l'empêche pas de sonner.
    `sonnees` : une alerte d'article notée sans sonner (statut « ignore ») ne compte pas."""
    with connect() as c, _proprietaire(c):
        return c.execute(
            """SELECT 1 FROM notifications WHERE NOT (%(sonnees)s AND statut = 'ignore' AND cle LIKE 'actu-alerte:%%')
                  AND (cle = ANY(%(cles)s)
                  OR (cle LIKE 'actu-alerte:%%' AND cree_le > now() - make_interval(days => %(jours)s)
                      AND compte_id IS NOT DISTINCT FROM %(compte)s::int
                      AND EXISTS (SELECT 1 FROM unnest(%(cves)s::text[]) v
                                  WHERE notifications.titre || ' ' || notifications.corps ILIKE '%%' || v || '%%')))
               LIMIT 1""", {"cles": cles, "cves": cves, "jours": jours, "compte": compte_id,
                            "sonnees": sonnees}).fetchone() is not None


def notifications_par_prefixe(prefixe: str, heures: int = 72, compte_id: int | None | str = "actuel") -> list[dict]:
    """Notifications de ce compte (« actuel » : le compte en cours ; None : les admins) dont la clé commence par
    `prefixe`, des dernières heures, parties ou non (statut « ignore » : notées sans sonner), les plus anciennes
    d'abord. Sert à reconnaître une histoire déjà annoncée sous une autre clé."""
    compte = sql.SQL("claunote_compte()" if compte_id == "actuel" else "%(compte)s::int")
    with connect() as c, _proprietaire(c):
        return c.execute(
            _q("""SELECT cle, titre, corps, statut, cree_le FROM notifications
               WHERE cle LIKE %(prefixe)s || '%%' AND cree_le > now() - make_interval(hours => %(heures)s)
                 AND compte_id IS NOT DISTINCT FROM {compte} ORDER BY cree_le, id""", compte=compte),
            {"prefixe": prefixe, "heures": heures,
             "compte": None if compte_id == "actuel" else compte_id}).fetchall()


def comptes_actualites() -> list[int]:
    """Comptes qui ont un fil d'actualités à relever : actifs, pas expirés, admin ou avec le droit « actualites »
    (l'admin d'origine d'abord : ses verdicts de l'IA servent aux comptes sans forfait)."""
    with sans_compte(), connect() as c:
        return [r["id"] for r in c.execute(
            """SELECT id FROM comptes WHERE actif AND (expire_le IS NULL OR expire_le > now())
                 AND (role = 'admin' OR 'actualites' = ANY(droits)) ORDER BY id <> 1, id""").fetchall()]


def verdicts_ia(cles: list[str], compte_id: int) -> dict[str, dict]:
    """Ce que l'IA a dit des mêmes articles chez un autre compte (résumé, alerte, événement, notion) : un compte
    sans forfait Claude en profite. Rien de personnel : ni ses sujets, ni son score, ni lu ou favori."""
    if not cles:
        return {}
    with sans_compte(), connect() as c:
        return {r["cle"]: r for r in c.execute(
            """SELECT DISTINCT ON (cle) cle, pourquoi, alerte, evenement, notion, titre_ia FROM articles
               WHERE cle = ANY(%s) AND tri = 'ia' AND compte_id <> %s ORDER BY cle, compte_id <> 1, id""",
            (list(cles), compte_id)).fetchall()}


def alertes_recentes(jours: int = 7) -> list[str]:
    """Étiquettes des alertes de la semaine : l'IA réutilise la même pour un événement déjà vu."""
    with connect() as c:
        return [r["evenement"] for r in c.execute(
            "SELECT evenement, max(publie_le) AS le FROM articles WHERE alerte AND evenement IS NOT NULL "
            "AND publie_le > now() - make_interval(days => %s) GROUP BY evenement ORDER BY le DESC LIMIT 40",
            (jours,)).fetchall()]


def evenements_recents(jours: int = 3, limite: int = 80) -> list[str]:
    """Étiquettes des informations des derniers jours : la même info chez un autre site reçoit la même."""
    with connect() as c:
        return [r["evenement"] for r in c.execute(
            "SELECT evenement, max(publie_le) AS le FROM articles WHERE evenement IS NOT NULL "
            "AND publie_le > now() - make_interval(days => %s) GROUP BY evenement ORDER BY le DESC LIMIT %s",
            (jours, limite)).fetchall()]


def articles_pour_point(heures: int = 24, seuil: float = 0.6, limite: int = 14):
    """Les articles importants des dernières heures, pour « L'essentiel » (les alertes d'abord)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, {COUVERTURE} AS sources
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE a.publie_le > now() - make_interval(hours => %(heures)s)
                  AND ((a.tri = 'ia' AND (a.alerte OR (a.score >= %(seuil)s AND {PERTINENT})))
                       -- compte sans forfait : résumé repris de l'IA, rangé dans ses sujets par mots-clés
                       OR (a.tri = 'mots_cles' AND a.pourquoi IS NOT NULL AND cardinality(a.sujets) > 0))
                ORDER BY a.alerte DESC, coalesce(a.score, %(seuil)s) DESC, a.publie_le DESC LIMIT %(limite)s""", COUVERTURE=sql.SQL(COUVERTURE), PERTINENT=sql.SQL(PERTINENT)),
            {"heures": heures, "seuil": max(seuil, SEUIL_POUR_TOI), "limite": limite}).fetchall()


def articles_miroir(compte_id: int, depuis, jours: int = 14) -> int:
    """Fil identique à celui de l'admin : ses articles triés sont recopiés dans le fil de ce compte (mêmes adresses
    de flux, sujets retrouvés par leur nom), avec le verdict de l'IA. Ni relevé ni IA pour lui. Lu, favori et
    « déjà annoncé » restent à lui ; les articles arrivés chez l'admin avant `depuis` (None : tous) sont rangés
    sans notification, les autres passent par ses alertes comme chez l'admin.

    Seuls les articles nouveaux sont insérés et seuls ceux dont le verdict a changé sont réécrits. Avant : chaque
    article des 14 derniers jours repassait par « INSERT … ON CONFLICT DO UPDATE », qui verrouille (donc réécrit sur
    le disque) chaque ligne déjà là même sans rien changer, et par le trigger de propriétaire : ~5 s de base et
    ~35 Mo de journal (WAL) par compte en miroir, toutes les 30 s, pour recopier le plus souvent 0 article."""
    with sans_compte(), connect() as c:
        return c.execute(
            """WITH admin AS MATERIALIZED (
                   SELECT a.id AS aid, fm.id AS flux_id, a.cle, a.tri,
                          CASE WHEN cardinality(a.sujets) = 0 THEN '{}'::int[] ELSE
                          ARRAY(SELECT sm.id FROM sujets s JOIN sujets sm ON sm.nom = s.nom AND sm.compte_id = %(moi)s
                                WHERE s.id = ANY(a.sujets) ORDER BY sm.id) END AS sujets,
                          a.score, a.pourquoi, %(depuis)s::timestamptz IS NULL OR a.cree_le < %(depuis)s AS annonce,
                          a.alerte, a.evenement, a.notion, a.titre_ia
                   FROM articles a JOIN flux f ON f.id = a.flux_id AND f.compte_id = 1
                   JOIN flux fm ON fm.compte_id = %(moi)s AND fm.url = f.url
                   WHERE a.compte_id = 1 AND a.tri <> 'attente' AND a.publie_le > now() - make_interval(days => %(jours)s)),
               -- Chaque article de l'admin face à sa copie (une seule recherche par article) ; le texte des articles
               -- n'est relu que pour les nouveaux
               source AS MATERIALIZED (
                   SELECT x.*, m.id AS mid,
                          (x.tri, x.sujets, x.score, x.pourquoi, x.alerte, x.evenement, x.titre_ia)
                          IS DISTINCT FROM (m.tri, m.sujets, m.score, m.pourquoi, m.alerte, m.evenement, m.titre_ia) AS change
                   FROM admin x LEFT JOIN LATERAL (SELECT m.id, m.tri, m.sujets, m.score, m.pourquoi, m.alerte, m.evenement,
                                                          m.titre_ia FROM articles m
                                                   WHERE m.compte_id = %(moi)s AND m.cle = x.cle) m ON true),
               changes AS (
                   UPDATE articles m SET tri = s.tri, sujets = s.sujets, score = s.score, pourquoi = s.pourquoi,
                          alerte = s.alerte, evenement = s.evenement, notion = s.notion, titre_ia = s.titre_ia
                   FROM source s
                   WHERE s.mid IS NOT NULL AND s.change AND m.id = s.mid
                   RETURNING m.id),
               nouveaux AS (
                   INSERT INTO articles (flux_id, cle, lien, titre, extrait, publie_le, tri, sujets, score, pourquoi,
                                         annonce, alerte, evenement, image, notion, media, media_url, duree, titre_ia)
                   SELECT s.flux_id, s.cle, a.lien, a.titre, a.extrait, a.publie_le, s.tri, s.sujets, s.score, s.pourquoi,
                          s.annonce, s.alerte, s.evenement, a.image, s.notion, a.media, a.media_url, a.duree, s.titre_ia
                   FROM source s JOIN articles a ON a.id = s.aid
                   WHERE s.mid IS NULL
                   ON CONFLICT (compte_id, cle) DO NOTHING
                   RETURNING id)
               SELECT (SELECT count(*) FROM changes) + (SELECT count(*) FROM nouveaux) AS n""",
            {"moi": compte_id, "depuis": depuis, "jours": jours}).fetchone()["n"]


def miroir_attente_depuis() -> dt.datetime | None:
    """Arrivée du plus ancien article de l'admin ni trié ni annoncé (None : aucun), voir actualites.miroir."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT min(cree_le) AS le FROM articles WHERE compte_id = 1 AND tri = 'attente' "
                         "AND NOT annonce").fetchone()["le"]


def cles_articles(ids: list[int]) -> dict[int, str]:
    """Lien nettoyé (cle) de ces articles, quel que soit leur compte (copie de « L'essentiel » de l'admin)."""
    if not ids:
        return {}
    with sans_compte(), connect() as c:
        return {r["id"]: r["cle"] for r in c.execute("SELECT id, cle FROM articles WHERE id = ANY(%s)", (list(ids),)).fetchall()}


def ids_par_cles(cles: list[str]) -> dict[str, int]:
    """Les mêmes articles dans le fil du compte en cours."""
    if not cles:
        return {}
    with connect() as c:
        return {r["cle"]: r["id"] for r in c.execute("SELECT id, cle FROM articles WHERE cle = ANY(%s)", (list(cles),)).fetchall()}


def images_recentes(limite: int = 360, heures: int = 48) -> list[str]:
    """Illustrations des articles arrivés ces dernières heures, les plus récents d'abord (vignettes à préparer)."""
    with connect() as c:
        return [r["image"] for r in c.execute(
            """SELECT image, max(cree_le) AS le FROM articles
               WHERE cree_le > now() - make_interval(hours => %s) AND image <> ''
               GROUP BY image ORDER BY le DESC LIMIT %s""", (heures, limite)).fetchall()]


def _editeur(ligne: dict) -> dict:
    """Google Actualités : le vrai site (« … - Le Monde » à la fin du titre) au lieu de « Google Actualités : sujet »,
    répété à chaque article et qui faisait croire à une seule source."""
    if (ligne.get("lien") or "").startswith("https://news.google.com/") and " - " in (ligne.get("titre") or ""):
        nom = ligne["titre"].rsplit(" - ", 1)[1].strip()
        if 1 < len(nom) <= 50:
            return {**ligne, "source": nom}
    return ligne


def articles_par_ids(ids: list[int]):
    if not ids:
        return []
    with connect() as c:
        lignes = c.execute(
            """SELECT a.id, a.cle, a.titre, a.titre_ia, a.lien, a.lu, a.alerte, a.cree_le, a.publie_le, a.notion, a.evenement,
                      coalesce(nullif(f.titre, ''), f.site) AS source
               FROM articles a JOIN flux f ON f.id = a.flux_id WHERE a.id = ANY(%s)""", (ids,)).fetchall()
    return [_editeur(l) for l in lignes]


def articles_annonces(ids: list[int]):
    if ids:
        with connect() as c:
            c.execute("UPDATE articles SET annonce = true WHERE id = ANY(%s)", (ids,))


def articles_retrier(jours: int = 7) -> int:
    """Sujets changés : les articles récents repassent au tri (sans renotifier les anciens)."""
    with connect() as c:
        return c.execute("UPDATE articles SET tri = 'attente' WHERE publie_le > now() - make_interval(days => %s) "
                         "AND tri <> 'attente' RETURNING id", (jours,)).rowcount


def articles_nettoyer(jours: int = 120):
    with connect() as c:
        c.execute("DELETE FROM articles WHERE NOT favori AND publie_le < now() - make_interval(days => %s)", (jours,))


ACCENTS = ("àâäáãåçéèêëíìîïñóòôöõúùûüýÿœæ", "aaaaaaceeeeiiiinooooouuuuyyoa")


def _motif(mot: str) -> str:
    """Un mot cherché → motif LIKE sans accents ni casse (%, _ et \\ pris tels quels)."""
    mot = mot.strip('"').lower().translate(str.maketrans(*ACCENTS))
    return "%" + re.sub(r"[%_\\]", lambda x: "\\" + x.group(0), mot) + "%"


def motifs_recherche(q: str) -> tuple[list[str], list[str]]:
    """(mots qui doivent y être, mots exclus par « -mot »), en motifs LIKE."""
    voulus, exclus = [], []
    for m in re.findall(r'-?"[^"]+"|-?\S+', q or ""):
        if m.lower() in {"or", "ou"}:
            continue
        cible = exclus if m.startswith("-") else voulus
        m = m.lstrip("-")
        if len(m.strip('"')) >= 2:
            cible.append(_motif(m))
    return voulus[:8], exclus[:8]


# Au-delà, le total n'est plus compté exactement (« plus de 1 000 ») : compter des dizaines de milliers d'articles à
# chaque page coûtait plus cher que tout le reste de la page
PLAFOND_TOTAL = 1000


def articles(vue: str = "pour_toi", sujet_id: int | None = None, flux_id: int | None = None,
             limite: int = 30, decalage: int = 0, non_lus_jours: int | None = None, q: str = "",
             categorie: str | None = None, media: str | None = None, jours: int | None = None,
             non_lus: bool = False, tri: str = "recents") -> tuple[list, int]:
    """Articles de la page Actualités, les plus récents d'abord (ou les plus pertinents pour une recherche) :
    (page, total). Le total est exact jusqu'à decalage + limite + PLAFOND_TOTAL, plafonné au-delà.
    tri « importance » (comme Techmeme) : jour par jour, les alertes, puis les histoires les plus
    importantes et les plus reprises par tes sources, avant les autres. Recherche : mots racinisés en français (« failles » trouve « faille », "phrase exacte",
    -exclu, OU), et sinon chaque mot tel quel, sans accents (« securite » trouve « sécurité »)."""
    where, p = [_du_compte()], {"seuil": SEUIL_POUR_TOI, "limite": limite, "decalage": decalage}
    q = (q or "").strip()[:200]
    rang = sql.SQL("0")
    if q:
        p["q"] = q
        voulus, exclus = motifs_recherche(q)
        # Chaque mot dans le texte à plat de l'article (index trigrammes) ou dans le nom de sa source
        sources = _sources_par_motif(voulus + exclus)
        mots = []
        for i, m in enumerate(voulus):
            p[f"m{i}"], p[f"fm{i}"] = m, sources[m]
            mots.append(_q("(a.plat LIKE {m} OR a.flux_id = ANY({fm}::int[]))",
                           m=sql.Placeholder(f"m{i}"), fm=sql.Placeholder(f"fm{i}")))
        where.append(_q("(a.recherche @@ websearch_to_tsquery('french', %(q)s){mots})",
                        mots=_q(" OR ({mots})", mots=_et(mots)) if mots else _VIDE))
        for i, m in enumerate(exclus):
            p[f"x{i}"], p[f"fx{i}"] = m, sources[m]
            where.append(_q("NOT (a.plat LIKE {x} OR a.flux_id = ANY({fx}::int[]))",
                            x=sql.Placeholder(f"x{i}"), fx=sql.Placeholder(f"fx{i}")))
        rang = sql.SQL("ts_rank(a.recherche, websearch_to_tsquery('french', %(q)s))")
    if categorie is not None:
        where.append(sql.SQL("f.categorie = %(categorie)s"))
        p["categorie"] = categorie
    if media is not None:
        where.append(sql.SQL("a.media = %(media)s"))
        p["media"] = media
    if jours:
        where.append(sql.SQL("a.publie_le > now() - make_interval(days => %(depuis)s)"))
        p["depuis"] = jours
    if non_lus:
        where.append(sql.SQL("NOT a.lu"))
    if vue == "favoris":
        where.append(sql.SQL("a.favori"))
    elif vue == "pour_toi":
        where.append(sql.SQL(PERTINENT))
    if sujet_id:
        where.append(sql.SQL("%(sujet)s = ANY(a.sujets) AND (a.tri <> 'ia' OR a.score >= %(seuil)s)"))
        p["sujet"] = sujet_id
    if non_lus_jours:
        where.append(sql.SQL("NOT a.lu AND a.publie_le > now() - make_interval(days => %(jours)s)"))
        p["jours"] = non_lus_jours
    if flux_id:
        where.append(sql.SQL("a.flux_id = %(flux)s"))
        p["flux"] = flux_id
    ordre = _VIDE
    if q and tri == "pertinence":
        ordre = _q("{rang} DESC, ", rang=rang)
    elif tri == "importance":
        ordre = _q("(a.publie_le AT TIME ZONE 'Europe/Paris')::date DESC, a.alerte DESC, "
                   "coalesce(a.score, 0.55) + 0.05 * least({COUVERTURE} - 1, 4) DESC, ", COUVERTURE=sql.SQL(COUVERTURE))
    p["plafond"] = decalage + limite + PLAFOND_TOTAL
    filtre = _q("FROM articles a JOIN flux f ON f.id = a.flux_id WHERE {where}", where=_et(where))
    with connect() as c:
        with _ids_sans_rls(c):
            # La page seule (la base s'arrête aux premiers articles dans l'ordre de l'index), puis le total à part,
            # plafonné. Avant : « count(*) OVER () » lisait et classait chaque article correspondant à chaque page.
            page = c.execute(_q("SELECT a.id {filtre} ORDER BY {ordre}a.publie_le DESC, a.id DESC "
                                "LIMIT %(limite)s OFFSET %(decalage)s", filtre=filtre, ordre=ordre), p).fetchall()
            if not page:
                return [], 0
            if len(page) < limite:
                total = decalage + len(page)
            else:
                # Sans ordre, la base comptait en lisant la table depuis son début (les articles les plus anciens, jamais
                # en cache : ~30 Mo lus sur le disque à chaque page) ; par date, elle relit les pages que la liste vient
                # d'ouvrir. Recherche : sans ordre, l'index du texte trouve mieux les articles que la date.
                ordre_total = sql.SQL("" if q else " ORDER BY a.publie_le DESC")
                total = c.execute(_q("SELECT count(*) AS n FROM (SELECT 1 {filtre}{ordre_total} LIMIT %(plafond)s) t", filtre=filtre, ordre_total=ordre_total),
                                  p).fetchone()["n"]
        par_id = _articles_par_ids(c, [l["id"] for l in page])
    return [_editeur({**par_id[l["id"]], "total": total}) for l in page if l["id"] in par_id], total


def _articles_par_ids(c, ids: list[int]) -> dict[int, dict]:
    """Les articles demandés, lus sous la règle du compte (rien d'un autre compte, même avec un mauvais identifiant)."""
    return {l["id"]: l for l in c.execute(
        """SELECT a.*, coalesce(nullif(f.titre, ''), f.site) AS source, f.notifier AS flux_notifier, f.categorie,
                  ARRAY(SELECT s.nom FROM sujets s WHERE s.id = ANY(a.sujets) ORDER BY s.nom) AS noms_sujets
           FROM articles a JOIN flux f ON f.id = a.flux_id WHERE a.id = ANY(%s)""", (list(ids),)).fetchall()}


def _sources_par_motif(motifs: list[str]) -> dict[str, list[int]]:
    """Pour chaque mot cherché : les sources du compte dont le nom le contient (peu de lignes, lues une fois)."""
    if not motifs:
        return {}
    with connect() as c:
        flux = c.execute(_q("""SELECT id, translate(lower(coalesce(titre, '')), {avec}, {sans}) AS nom
                             FROM flux a WHERE {compte}""", avec=sql.Literal(ACCENTS[0]), sans=sql.Literal(ACCENTS[1]),
                            compte=_du_compte())).fetchall()
    # Motif LIKE « %mot% » (caractères spéciaux échappés par _motif) → le mot tel quel
    mots = {m: re.sub(r"\\(.)", r"\1", m[1:-1]) for m in motifs}
    return {m: [f["id"] for f in flux if mot in f["nom"]] for m, mot in mots.items()}


def actualites_depuis(depuis, limite: int = 5) -> dict:
    """Ce qui est arrivé dans « Pour toi » depuis ta dernière visite (comme Inoreader ou Feedly) : nouveaux
    articles, alertes, histoires (même information = une seule), et les plus importantes (rattrapage)."""
    p = {"seuil": SEUIL_POUR_TOI, "depuis": depuis, "limite": limite}
    with connect() as c:
        r = c.execute(
            _q("""SELECT count(*) AS nouveaux, count(DISTINCT coalesce(a.evenement, a.id::text)) FILTER (WHERE a.alerte) AS alertes,
                       count(DISTINCT coalesce(a.evenement, a.id::text)) AS histoires,
                       count(*) FILTER (WHERE NOT a.lu) AS non_lus
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND a.cree_le > %(depuis)s AND a.tri <> 'attente' AND {PERTINENT}""", compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)), p).fetchone()
        # Le nombre de sources (COUVERTURE) une fois par histoire, après le choix de son article : avant, il était
        # compté pour chaque article arrivé depuis ta visite (des centaines après une nuit), puis jeté
        tops = c.execute(
            _q("""SELECT a.id, a.evenement, a.titre, a.titre_ia, a.lien, a.pourquoi, a.alerte, a.score, a.lu, a.publie_le,
                       a.source, {COUVERTURE} AS sources
                FROM (SELECT DISTINCT ON (coalesce(a.evenement, a.id::text)) a.id, a.compte_id, a.evenement, a.titre,
                             a.titre_ia, a.lien, a.pourquoi, a.alerte, a.score, a.lu, a.publie_le,
                             coalesce(nullif(f.titre, ''), f.site) AS source
                      FROM articles a JOIN flux f ON f.id = a.flux_id
                      WHERE {compte} AND a.cree_le > %(depuis)s AND a.tri <> 'attente' AND {PERTINENT}
                      ORDER BY coalesce(a.evenement, a.id::text), a.alerte DESC, a.score DESC NULLS LAST, a.publie_le DESC) a
                ORDER BY a.alerte DESC, coalesce(a.score, 0.55) + 0.05 * least({COUVERTURE} - 1, 4) DESC, a.publie_le DESC
                LIMIT %(limite)s""", COUVERTURE=sql.SQL(COUVERTURE), compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)), p).fetchall()
    return {**r, "a_la_une": [_editeur(t) for t in tops]}


def tendances(heures: int = 24, avant: int = 96, limite: int = 8) -> list[dict]:
    """Notions qui montent (comme les tendances d'Inoreader ou de Google Actualités) : citées par au moins deux
    articles des dernières heures, de sources différentes ; « nouveau » si on n'en parlait pas avant."""
    with connect() as c:
        return c.execute(
            _q("""SELECT min(a.notion) AS notion, count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) AS n,
                      count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) AS sources,
                      count(*) FILTER (WHERE a.publie_le <= now() - make_interval(hours => %(h)s)) AS avant,
                      bool_or(a.alerte AND a.publie_le > now() - make_interval(hours => %(h)s)) AS alerte
               FROM articles a
               WHERE {du_compte} AND a.notion IS NOT NULL AND a.tri <> 'attente' AND coalesce(a.score, 0.5) >= 0.3
                 AND a.publie_le > now() - make_interval(hours => %(tout)s)
               GROUP BY lower(a.notion)
               HAVING count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) >= 2
                  AND count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) >= 2
               ORDER BY bool_or(a.alerte AND a.publie_le > now() - make_interval(hours => %(h)s)) DESC,
                        count(DISTINCT a.flux_id) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) DESC,
                        count(*) FILTER (WHERE a.publie_le > now() - make_interval(hours => %(h)s)) DESC
               LIMIT %(limite)s""", du_compte=_du_compte()),
            {"h": heures, "tout": heures + avant, "limite": limite}).fetchall()


def histoire_lue(article_id: int, jours: int = 7) -> list[int]:
    """L'article et tous ceux qui racontent la même information (même étiquette) : lus d'un coup."""
    pastille_oublier()
    with connect() as c:
        return [r["id"] for r in c.execute(
            """UPDATE articles SET lu = true WHERE id = %(id)s OR (evenement IS NOT NULL AND evenement =
                   (SELECT evenement FROM articles WHERE id = %(id)s) AND publie_le > now() - make_interval(days => %(j)s))
               RETURNING id""", {"id": article_id, "j": jours}).fetchall()]


def article(article_id: int):
    with connect() as c:
        return c.execute("SELECT * FROM articles WHERE id = %s", (article_id,)).fetchone()


def article_maj(article_id: int, **champs):
    champs = {k: bool(v) for k, v in champs.items() if k in {"lu", "favori"}}
    if champs:
        pastille_oublier()
        with connect() as c:
            c.execute(_q("UPDATE articles SET {cols} WHERE id = %s", cols=_colonnes(champs)),
                      (*champs.values(), article_id))


def articles_tout_lu(vue: str = "pour_toi"):
    pastille_oublier()
    with connect() as c:
        c.execute(_q("UPDATE articles a SET lu = true FROM flux f WHERE f.id = a.flux_id AND NOT a.lu"
                     "{pertinent}", pertinent=sql.SQL(" AND " + PERTINENT if vue == "pour_toi" else "")),
                  {"seuil": SEUIL_POUR_TOI})


_pastille: dict = {}   # (compte, tout voir) → (moment, nombre) : la même page la demande jusqu'à trois fois
PASTILLE_CACHE = 3.0


def pastille_oublier():
    _pastille.clear()


def nb_actualites_nouvelles() -> int:
    """Pastille du menu : articles « Pour toi » pas encore lus des 3 derniers jours (gardée 3 s : le menu et les
    onglets de la page la demandent chacun ; oubliée dès qu'un article est lu ici)."""
    cle_ = _compte.get()
    deja = _pastille.get(cle_)
    if deja and time.monotonic() - deja[0] < PASTILLE_CACHE:
        return deja[1]
    n = _nb_actualites_nouvelles()
    _pastille[cle_] = (time.monotonic(), n)
    return n


def _nb_actualites_nouvelles() -> int:
    with connect() as c:
        return c.execute(
            _q("""SELECT count(*) AS n FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND NOT a.lu AND a.publie_le > now() - interval '3 days' AND {PERTINENT}""", compte=_du_compte(), PERTINENT=sql.SQL(PERTINENT)),
            {"seuil": SEUIL_POUR_TOI}).fetchone()["n"]


ALERTE_POPUP_HEURES = 48   # une alerte plus vieille ne surgit plus : elle reste marquée « ! » dans Actualités


@une_fois
def alertes_a_montrer(heures: int = ALERTE_POPUP_HEURES) -> list[dict]:
    """Alertes urgentes du compte en cours pas encore vues (ni lues, ni montrées en pop-up, ni vues sur Actualités),
    les plus récentes d'abord. Rien en « Tout voir » ni sans compte : on ne surgit pas avec l'alerte d'un autre."""
    ctx = _compte.get()
    if not ctx or ctx[1]:
        return []
    with connect() as c:
        return [dict(r) for r in c.execute(
            _q("""SELECT a.id, a.titre, a.titre_ia, a.pourquoi, a.evenement, a.publie_le,
                       coalesce(nullif(f.titre, ''), f.site) AS source
                FROM articles a JOIN flux f ON f.id = a.flux_id
                WHERE {compte} AND a.alerte AND NOT a.alerte_vue AND NOT a.lu
                  AND a.publie_le > now() - make_interval(hours => %s)
                ORDER BY a.publie_le DESC LIMIT 30""", compte=_du_compte()), (heures,)).fetchall()]


def alertes_vues(ids: list[int] | None = None) -> int:
    """Ces alertes (et leurs reprises, même événement) ont été montrées : elles ne surgiront plus.
    Sans ids : toutes celles du compte (la page Actualités est ouverte, il les a sous les yeux).
    Jamais pendant un « Voir en tant que » : l'admin qui regarde ne les voit pas à la place du compte."""
    ctx = _compte.get()
    if en_lecture_seule() or not ctx or ctx[1] or (ids is not None and not ids):
        return 0
    with connect() as c:
        if ids is None:
            return c.execute(_q("UPDATE articles a SET alerte_vue = true WHERE {compte} AND a.alerte AND NOT a.alerte_vue", compte=_du_compte())).rowcount
        return c.execute(
            _q("""UPDATE articles a SET alerte_vue = true
                WHERE {compte} AND a.alerte AND NOT a.alerte_vue
                  AND (a.id = ANY(%(ids)s) OR a.evenement IN (SELECT evenement FROM articles
                                                              WHERE id = ANY(%(ids)s) AND evenement IS NOT NULL))""", compte=_du_compte()),
            {"ids": [int(i) for i in ids]}).rowcount


# --- Journal de sécurité (securite.py) ------------------------------------------

def securite_noter(type: str, gravite: str, ip: str | None, pays: str | None, internet: bool, chemin: str | None,
                   navigateur: str | None, detail: str, alerte: bool) -> int:
    with sans_compte(), connect() as c:   # noté même pendant un « Voir en tant que » (base en lecture seule)
        return c.execute(
            "INSERT INTO securite (type, gravite, ip, pays, internet, chemin, navigateur, detail, alerte) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (type, gravite, ip, pays, internet, chemin, navigateur, detail, alerte)).fetchone()["id"]


def securite_alerte_envoyee(evenement_id: int):
    with sans_compte(), connect() as c:   # journal fermé au rôle des comptes : lu par le travail interne
        c.execute("UPDATE securite SET alerte = true WHERE id = %s", (evenement_id,))


def securite_journal(gravite: str | None = None, limite: int = 100, decalage: int = 0) -> tuple[list[dict], int]:
    filtre, params = (sql.SQL("WHERE gravite = %s"), [gravite]) if gravite else (_VIDE, [])
    with sans_compte(), connect() as c:
        total = c.execute(_q("SELECT count(*) AS n FROM securite {filtre}", filtre=filtre), params).fetchone()["n"]
        lignes = c.execute(_q("SELECT * FROM securite {filtre} ORDER BY le DESC, id DESC LIMIT %s OFFSET %s", filtre=filtre),
                           params + [limite, decalage]).fetchall()
    return lignes, total


# Types du journal comptés comme « échecs de connexion » (tuile de la page Sécurité)
TYPES_ECHEC = ["connexion_echec", "faceid_echec", "code_echec", "code_2fa_echec", "code_admin_echec", "raccourci_echec",
               "invitation_echec"]


def securite_bilan() -> dict:
    """Comptes des dernières 24 h et 7 jours, par gravité, et dernière alerte."""
    with sans_compte(), connect() as c:
        r = c.execute("""SELECT
              count(*) FILTER (WHERE le > now() - interval '24 hours' AND gravite = 'alerte') AS alertes_24h,
              count(*) FILTER (WHERE le > now() - interval '24 hours' AND gravite = 'attention') AS attention_24h,
              count(*) FILTER (WHERE le > now() - interval '7 days' AND gravite = 'alerte') AS alertes_7j,
              count(*) FILTER (WHERE le > now() - interval '7 days' AND type = ANY(%s)) AS echecs_7j,
              count(DISTINCT ip) FILTER (WHERE le > now() - interval '7 days' AND internet) AS ips_internet_7j,
              max(le) FILTER (WHERE gravite = 'alerte') AS derniere_alerte
            FROM securite""", (TYPES_ECHEC,)).fetchone()
    return dict(r)


@une_fois
def securite_nb_alertes_depuis(depuis: str | None) -> int:
    with sans_compte(), connect() as c:
        return c.execute("SELECT count(*) AS n FROM securite WHERE gravite = 'alerte' AND le > COALESCE(%s::timestamptz, "
                         "now() - interval '7 days')", (depuis,)).fetchone()["n"]


def securite_ip_connue(ip: str) -> bool:
    """Cette adresse s'est-elle déjà connectée avec succès (90 derniers jours) ?"""
    with sans_compte(), connect() as c:
        return c.execute("SELECT 1 FROM securite WHERE type = 'connexion_ok' AND ip = %s "
                         "AND le > now() - interval '90 days' LIMIT 1", (ip,)).fetchone() is not None


# --- Comptes et invitations (comptes.py) ----------------------------------------------
# Toujours sans filtre par compte : ces tables servent à la connexion et à l'administration.

COLONNES_COMPTE = {"nom", "hash", "mdp_defaut", "role", "droits", "actif", "generation", "tout_voir", "connecte_le",
                   "expire_le", "conditions_version", "conditions_le", "connexion_appareil", "vu_le", "vu_appareil",
                   "supprime_le", "totp_obligatoire"}


def comptes():
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT k.*, (SELECT count(*) FROM documents d WHERE d.compte_id = k.id) AS nb_documents,
                      (SELECT count(*) FROM revisions r WHERE r.compte_id = k.id) AS nb_revisions
               FROM comptes k ORDER BY k.role = 'admin' DESC, k.id""").fetchall()


def compte(compte_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM comptes WHERE id = %s", (compte_id,)).fetchone()


def compte_par_identifiant(identifiant: str):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM comptes WHERE identifiant = %s", (identifiant.strip().lower(),)).fetchone()


def creer_compte(identifiant: str, hash_: str, role: str, droits: list[str], nom: str | None = None,
                 cree_par: int | None = None) -> int | None:
    """None si l'identifiant est déjà pris."""
    with sans_compte(), connect() as c:
        r = c.execute("INSERT INTO comptes (identifiant, nom, hash, role, droits, cree_par) VALUES (%s, %s, %s, %s, %s, %s) "
                      "ON CONFLICT (identifiant) DO NOTHING RETURNING id",
                      (identifiant.strip().lower(), nom, hash_, role, droits, cree_par)).fetchone()
        return r["id"] if r else None


def maj_compte(compte_id: int, **champs):
    inconnus = set(champs) - COLONNES_COMPTE
    if inconnus:
        raise ValueError(f"champs inconnus : {inconnus}")
    if not champs:
        return
    cols = _colonnes(champs)
    with sans_compte(), connect() as c:
        c.execute(_q("UPDATE comptes SET {cols} WHERE id = %s", cols=cols), (*champs.values(), compte_id))


def deconnecter_compte(compte_id: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE comptes SET generation = generation + 1 WHERE id = %s", (compte_id,))


def fermer_compte(compte_id: int):
    """Supprimer un compte : il ne se connecte plus (sessions coupées, plus de notifications), ses données restent.
    Elles ne partent qu'à la demande de la personne, par supprimer_compte.
    Ce qu'il avait rendu public redevient privé (choix d'Anto, dit par comptes.PUBLIC_APRES_SUPPRESSION) : un compte
    rétabli ne le republie pas tout seul."""
    with sans_compte(), connect() as c:
        c.execute("UPDATE comptes SET actif = false, tout_voir = false, generation = generation + 1, "
                  "supprime_le = COALESCE(supprime_le, now()) WHERE id = %s", (compte_id,))
        c.execute("DELETE FROM abonnements_push WHERE compte_id = %s", (compte_id,))
        c.execute("DELETE FROM invitations WHERE compte_id = %s AND utilise_le IS NULL", (compte_id,))
        for table in ("documents", "notes", "revisions", "campagnes"):
            c.execute(_q("UPDATE {t} SET public = false WHERE compte_id = %s AND public", t=sql.Identifier(table)), (compte_id,))
        c.execute("DELETE FROM matieres_publiques WHERE compte_id = %s", (compte_id,))


def supprimer_compte(compte_id: int):
    """Effacer : le compte et toutes ses données (documents, révisions, cartes…) partent avec lui (ON DELETE CASCADE).
    Les fichiers de ses cours (scan, transcription, variante), les PDF de ses fiches (aussi celles de « Récemment
    supprimés ») et ses dépôts pas encore triés partent à la corbeille
    (le worker les y envoie) : sans ça, ils restaient sur kDrive ou la VM, rattachés à personne. Ses réglages rangés
    dans `etat` (jeton du raccourci iOS, apparence, Pronote…) partent aussi."""
    with sans_compte(), connect() as c:
        c.execute(
            """INSERT INTO kdrive_corbeille (kdrive_id)
               SELECT f FROM (SELECT unnest(ARRAY[kdrive_id, kdrive_md_id, variante_kdrive_id]) AS f
                              FROM documents WHERE compte_id = %(id)s
                              UNION SELECT kdrive_id FROM revisions WHERE compte_id = %(id)s
                              UNION SELECT (l->'ligne'->>'kdrive_id')::bigint
                                      FROM supprimes s, jsonb_array_elements(s.lignes) l
                                     WHERE s.compte_id = %(id)s AND l->>'table' = 'revisions'
                              UNION SELECT kdrive_id FROM depots WHERE compte_id = %(id)s) x
               WHERE f IS NOT NULL ON CONFLICT DO NOTHING""", {"id": compte_id})
        c.execute("DELETE FROM comptes WHERE id = %s", (compte_id,))
        if int(compte_id) != 1:   # clés « nom:<id> » (cle_du_compte) ; celles du compte 1 n'ont pas de suffixe
            c.execute("DELETE FROM etat WHERE cle LIKE %s", (f"%:{int(compte_id)}",))
    _etat_perime()


def nb_admins_actifs(sauf: int | None = None) -> int:
    """Admins sur qui compter : actifs et sans fin d'accès (un admin temporaire ne sera plus là le jour venu)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT count(*) AS n FROM comptes WHERE role = 'admin' AND actif AND expire_le IS NULL "
                         "AND id IS DISTINCT FROM %s", (sauf,)).fetchone()["n"]


def creer_invitation(empreinte: str, genre: str, expire_le, role: str = "invite", droits: list[str] | None = None,
                     note: str | None = None, cree_par: int | None = None, compte_id: int | None = None,
                     appareil: str | None = None) -> int:
    with sans_compte(), connect() as c:
        if genre == "mot_de_passe":   # un seul lien de nouveau mot de passe valable à la fois par compte
            c.execute("DELETE FROM invitations WHERE genre = 'mot_de_passe' AND compte_id = %s AND utilise_le IS NULL",
                      (compte_id,))
        return c.execute(
            "INSERT INTO invitations (empreinte, genre, expire_le, role, droits, note, cree_par, compte_id, appareil) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (empreinte, genre, expire_le, role, droits or [], note, cree_par, compte_id, appareil)).fetchone()["id"]


def invitation(empreinte: str):
    """Invitation encore valable (pas expirée, pas utilisée)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM invitations WHERE empreinte = %s AND utilise_le IS NULL AND expire_le > now()",
                         (empreinte,)).fetchone()


def utiliser_invitation(invitation_id: int, compte_id: int | None) -> bool:
    """Vrai une seule fois : deux envois simultanés du même jeton ne créent pas deux comptes."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE invitations SET utilise_le = now(), utilise_par = %s WHERE id = %s "
                         "AND utilise_le IS NULL AND expire_le > now() RETURNING id",
                         (compte_id, invitation_id)).fetchone() is not None


def invitations_recentes(limite: int = 20):
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT i.*, k.identifiant AS pour, u.identifiant AS utilise_par_identifiant FROM invitations i
               LEFT JOIN comptes k ON k.id = i.compte_id LEFT JOIN comptes u ON u.id = i.utilise_par
               ORDER BY i.id DESC LIMIT %s""", (limite,)).fetchall()


def annuler_invitation(invitation_id: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE invitations SET expire_le = now() WHERE id = %s AND utilise_le IS NULL", (invitation_id,))


def noter_depot(kdrive_id: int, compte_id: int | None, nom: str | None = None):
    """Fichier envoyé dans l'inbox par ce compte : le worker lui donnera le document. `nom` : déposé par la personne
    elle-même, suivi dans « Mes derniers dépôts »."""
    if compte_id is None:
        return
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO depots (kdrive_id, compte_id, nom) VALUES (%s, %s, %s) ON CONFLICT (kdrive_id) DO UPDATE "
                  "SET compte_id = EXCLUDED.compte_id", (kdrive_id, compte_id, nom))


def depots_recents(limite: int) -> list[dict]:
    """Dépôts suivis du compte, du dernier mois, avec leur tri et leur document (depots.py). Une page fusionnée ou un
    autre format (PDF + Word) suit le document gardé ; un fichier supprimé depuis n'y est plus."""
    with connect() as c:
        return c.execute(
            _q("""SELECT p.kdrive_id, p.nom, p.le, d.id AS doc, d.statut, d.titre, d.niveau, d.matiere, d.type, d.relire,
                      coalesce(g.decision, f.decision) AS decision, coalesce(g.sur, f.sur) AS sur, f.groupe, f.decision = 'fusionne' AS reunie,
                      EXISTS (SELECT 1 FROM sensibles s WHERE s.kdrive_id = p.kdrive_id AND s.decision = 'corbeille') AS personnel
               FROM (SELECT * FROM depots WHERE {A_MOI} AND nom IS NOT NULL AND le > now() - interval '30 days') p
               LEFT JOIN import_fichiers f ON f.kdrive_id = p.kdrive_id
               -- g : le fichier gardé à sa place (PDF réuni, autre format) ; c'est son état qui compte
               LEFT JOIN LATERAL (SELECT x.* FROM import_fichiers x WHERE x.compte_id = f.compte_id AND CASE
                    WHEN f.decision = 'fusionne' THEN x.groupe = f.groupe AND x.decision <> 'fusionne'
                    ELSE x.kdrive_id = f.principal END ORDER BY x.cree_le DESC LIMIT 1) g ON true
               LEFT JOIN documents d ON d.kdrive_id = coalesce(g.kdrive_id, f.principal, p.kdrive_id)
               WHERE (d.id IS NULL AND ((coalesce(g.decision, f.decision) = 'fait' AND f.categorie = 'document')
                                        OR (f.decision = 'fusionne' AND g.kdrive_id IS NULL))) IS NOT TRUE
                 AND NOT EXISTS (SELECT 1 FROM kdrive_corbeille k WHERE k.kdrive_id = p.kdrive_id)
               ORDER BY p.le DESC, p.kdrive_id DESC LIMIT %s""", A_MOI=sql.SQL(A_MOI)), (limite,)).fetchall()


def depot_supprime(kdrive_id: int):
    """Fichier supprimé (inutile, document effacé) : il sort de « Mes derniers dépôts »."""
    with sans_compte(), connect() as c:
        c.execute("UPDATE depots SET nom = NULL WHERE kdrive_id = %s", (kdrive_id,))


def proprietaires(kdrive_ids: list[int]) -> dict[int, int]:
    """Compte de chaque fichier de l'inbox : celui qui l'a déposé, sinon l'admin d'origine (1)."""
    if not kdrive_ids:
        return {}
    with sans_compte(), connect() as c:
        lus = {r["kdrive_id"]: r["compte_id"] for r in c.execute(
            "SELECT kdrive_id, compte_id FROM depots WHERE kdrive_id = ANY(%s)", (list(kdrive_ids),)).fetchall()}
    return {i: lus.get(i, 1) for i in kdrive_ids}


def compte_du_fichier(kdrive_id: int) -> int:
    """Compte d'un fichier kDrive : celui de son document s'il est connu, sinon celui qui l'a déposé, sinon 1."""
    with sans_compte(), connect() as c:
        r = c.execute("SELECT compte_id FROM documents WHERE kdrive_id = %s", (kdrive_id,)).fetchone()
    return r["compte_id"] if r else proprietaires([kdrive_id])[kdrive_id]


def renommer_compte(compte_id: int, identifiant: str) -> bool:
    with sans_compte(), connect() as c:
        return c.execute("UPDATE comptes SET identifiant = %s WHERE id = %s AND NOT EXISTS "
                         "(SELECT 1 FROM comptes WHERE identifiant = %s AND id <> %s) RETURNING id",
                         (identifiant.strip().lower(), compte_id, identifiant.strip().lower(), compte_id)
                         ).fetchone() is not None


# --- Réglages de l'installation (reglages.py) : secrets chiffrés, page admin seulement --------------

def reglages():
    try:
        with sans_compte(), connect() as c:
            return c.execute("SELECT * FROM reglages ORDER BY cle").fetchall()
    except Exception:   # table pas encore créée (tout premier démarrage)
        return []


def reglage_ecrire(cle: str, valeur: str, chiffre: bool, compte_id: int | None):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO reglages (cle, valeur, chiffre, maj_par) VALUES (%s, %s, %s, %s) ON CONFLICT (cle) DO "
                  "UPDATE SET valeur = EXCLUDED.valeur, chiffre = EXCLUDED.chiffre, maj_le = now(), maj_par = EXCLUDED.maj_par",
                  (cle, valeur, chiffre, compte_id))
        c.execute("INSERT INTO etat VALUES ('reglages_version', %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                  (str(time.time()),))


def reglage_effacer(cle: str):
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM reglages WHERE cle = %s", (cle,))
        c.execute("INSERT INTO etat VALUES ('reglages_version', %s) ON CONFLICT (cle) DO UPDATE SET valeur = EXCLUDED.valeur",
                  (str(time.time()),))


# --- Fichiers sur la VM (stockage_local.py) ------------------------------------------------

def fichier_local_id(chemin: str) -> int:
    with sans_compte(), connect() as c:
        ligne = c.execute("SELECT id FROM fichiers_locaux WHERE chemin = %s", (chemin,)).fetchone()
        if ligne:
            return ligne["id"]
        return c.execute("INSERT INTO fichiers_locaux (chemin) VALUES (%s) ON CONFLICT (chemin) DO UPDATE "
                         "SET chemin = EXCLUDED.chemin RETURNING id", (chemin,)).fetchone()["id"]


def fichier_local_chemin(fichier_id: int) -> str | None:
    with sans_compte(), connect() as c:
        ligne = c.execute("SELECT chemin FROM fichiers_locaux WHERE id = %s", (fichier_id,)).fetchone()
        return ligne["chemin"] if ligne else None


def fichiers_locaux_deplacer(ancien: str, nouveau: str):
    """Un fichier ou un dossier a changé de chemin : lui et tout son contenu gardent leurs identifiants."""
    with sans_compte(), connect() as c:
        c.execute("DELETE FROM fichiers_locaux WHERE chemin = %s OR left(chemin, length(%s) + 1) = %s || '/'",
                  (nouveau, nouveau, nouveau))   # un ancien fichier du même nom, déjà parti
        c.execute("UPDATE fichiers_locaux SET chemin = %s || substr(chemin, length(%s) + 1) "
                  "WHERE chemin = %s OR left(chemin, length(%s) + 1) = %s || '/'",
                  (nouveau, ancien, ancien, ancien, ancien))


def copies_kdrive() -> dict[str, dict]:
    with sans_compte(), connect() as c:
        return {r["chemin"]: r for r in c.execute("SELECT * FROM copies_kdrive").fetchall()}


def copie_kdrive_faite(chemin: str, taille: int, mtime: float, kdrive_id: int | None):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO copies_kdrive (chemin, taille, mtime, kdrive_id) VALUES (%s, %s, %s, %s) "
                  "ON CONFLICT (chemin) DO UPDATE SET taille = EXCLUDED.taille, mtime = EXCLUDED.mtime, "
                  "kdrive_id = EXCLUDED.kdrive_id, copie_le = now()", (chemin, taille, mtime, kdrive_id))


# --- « kDrive seul » (kdrive_seul.py) ------------------------------------------------------

def pieces_a_ranger(limite: int = 20, sauf: list[int] | None = None) -> list[dict]:
    """Pièces jointes encore gardées dans la base (contenu compris), les plus anciennes d'abord ; `sauf` : celles que
    kDrive a refusées."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT id, nom, contenu, compte_id FROM pieces_jointes WHERE contenu IS NOT NULL "
                         "AND NOT (id = ANY(%s::bigint[])) ORDER BY id LIMIT %s", (list(sauf or []), limite)).fetchall()


def piece_rangee(piece_id: int, kdrive_id: int) -> bool:
    """La pièce est sur kDrive : la base n'en garde plus les octets. False si elle a été supprimée entre-temps
    (le fichier kDrive part alors à la corbeille)."""
    with sans_compte(), connect() as c:
        fait = c.execute("UPDATE pieces_jointes SET kdrive_id = %s, contenu = NULL WHERE id = %s",
                         (kdrive_id, piece_id)).rowcount == 1
        if not fait:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (kdrive_id,))
        return fait


def place_pieces() -> int:
    """Octets que les pièces jointes occupent encore dans la base (table et TOAST)."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT pg_total_relation_size('pieces_jointes') AS n").fetchone()["n"]


def compacter_pieces():
    """Rend au disque la place des octets partis sur kDrive (VACUUM FULL : table verrouillée quelques instants)."""
    with sans_compte(), connect() as c:
        c.execute("VACUUM FULL pieces_jointes")


def notes_a_copier(limite: int = 30, sauf: list[int] | None = None) -> list[dict]:
    """Notes jamais copiées sur kDrive, ou modifiées depuis la dernière copie ; `sauf` : celles que kDrive a refusées."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT id, compte_id, titre, contenu, niveau, matiere, maj_le, kdrive_id FROM notes "
                         "WHERE (kdrive_copie_le IS NULL OR maj_le > kdrive_copie_le) AND NOT (id = ANY(%s::bigint[])) "
                         "ORDER BY maj_le LIMIT %s", (list(sauf or []), limite)).fetchall()


def note_copiee(note_id: int, kdrive_id: int, version) -> bool:
    """Copie faite pour la version `version` (maj_le lu avant l'envoi : une frappe pendant l'envoi sera recopiée)."""
    with sans_compte(), connect() as c:
        fait = c.execute("UPDATE notes SET kdrive_id = %s, kdrive_copie_le = %s WHERE id = %s",
                         (kdrive_id, version, note_id)).rowcount == 1
        if not fait:
            c.execute("INSERT INTO kdrive_corbeille (kdrive_id) VALUES (%s) ON CONFLICT DO NOTHING", (kdrive_id,))
        return fait


# --- Public ou privé (visibilite.py) ---------------------------------------------------
# Changer la visibilité : seulement ses propres éléments (même en « Tout voir », l'admin ne choisit pas pour les autres)

TABLES_VISIBILITE = {"documents", "revisions", "campagnes", "notes"}


def changer_visibilite(table: str, element_id: int, public: bool | None) -> bool:
    """public None (documents seulement) : comme sa matière. False si l'élément n'est pas à ce compte."""
    if table not in TABLES_VISIBILITE or (public is None and table != "documents"):
        raise ValueError(table)
    with connect() as c:
        return c.execute(_q("UPDATE {table} SET public = %s WHERE id = %s AND compte_id = claunote_compte() RETURNING id",
                            table=sql.Identifier(table)),
                         (public, element_id)).fetchone() is not None


def matieres_publiques() -> set[tuple[str, str]]:
    """(niveau, matière) rendues publiques par ce compte."""
    with connect() as c:
        return {(r["niveau"], r["matiere"]) for r in c.execute(
            "SELECT niveau, matiere FROM matieres_publiques WHERE compte_id = claunote_compte()").fetchall()}


def rendre_matiere(niveau: str, matiere: str, public: bool):
    with connect() as c:
        if public:
            c.execute("INSERT INTO matieres_publiques (compte_id, niveau, matiere) VALUES (claunote_compte(), %s, %s) "
                      "ON CONFLICT DO NOTHING", (niveau, matiere))
        else:
            c.execute("DELETE FROM matieres_publiques WHERE compte_id = claunote_compte() AND niveau = %s "
                      "AND matiere = %s", (niveau, matiere))


@une_fois
def plusieurs_comptes() -> bool:
    """Le partage n'a de sens qu'à plusieurs : seul sur l'environnement, les boutons restent cachés."""
    with connect() as c:
        return c.execute("SELECT count(*) > 1 AS v FROM comptes WHERE actif").fetchone()["v"]


# Pages « Partagés » : ce que les AUTRES comptes ont rendu public, en lecture seule. Les conditions sont redites
# ici (pas seulement dans la base) : avec « Tout voir », l'admin y voit la même chose que les autres (rien d'un compte
# coupé ou expiré, claunote_compte_actif), et une recherche qui choisit sans la règle ne garde pas ses éléments cachés.
_AUTEUR = "coalesce(nullif(a.nom, ''), a.identifiant) AS auteur"
_DOC_PUBLIC = ("d.statut = 'classe' AND d.compte_id <> claunote_compte() "
               "AND claunote_compte_actif(d.compte_id) AND claunote_document_public(d.compte_id, d.public, d.niveau, d.matiere)")
_REV_PUBLIQUE = ("r.statut = 'pret' AND r.compte_id <> claunote_compte() "
                 "AND claunote_compte_actif(r.compte_id) AND (r.public OR claunote_campagne_publique(r.campagne_id))")


def partages_documents():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.id, d.titre, d.nom, d.niveau, d.matiere, d.type, d.chapitre, d.date_doc, d.compte_id, {_AUTEUR}
                FROM documents d JOIN comptes a ON a.id = d.compte_id WHERE {_DOC_PUBLIC}
                ORDER BY auteur, d.niveau DESC, d.matiere, d.type, d.date_doc DESC NULLS LAST, d.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC))).fetchall()


def partages_revisions():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT r.id, r.genre, r.sujet, r.niveau, r.matiere, r.cree_le, r.campagne_id, r.compte_id, {_AUTEUR}
                FROM revisions r JOIN comptes a ON a.id = r.compte_id WHERE {_REV_PUBLIQUE}
                ORDER BY r.cree_le DESC, r.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _REV_PUBLIQUE=sql.SQL(_REV_PUBLIQUE))).fetchall()


def partages_campagnes():
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT k.id, k.titre, k.debut, k.fin, k.compte_id, {_AUTEUR}
                FROM campagnes k JOIN comptes a ON a.id = k.compte_id
                WHERE k.public AND k.compte_id <> claunote_compte() AND claunote_compte_actif(k.compte_id) ORDER BY k.debut DESC, k.id DESC""", _AUTEUR=sql.SQL(_AUTEUR))).fetchall()


def document_partage(doc_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT d.*, {_AUTEUR} FROM documents d JOIN comptes a ON a.id = d.compte_id "
                            "WHERE d.id = %s AND {_DOC_PUBLIC}", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)), (doc_id,)).fetchone()


def revision_partagee(rev_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT r.*, {_AUTEUR} FROM revisions r JOIN comptes a ON a.id = r.compte_id "
                            "WHERE r.id = %s AND {_REV_PUBLIQUE}", _AUTEUR=sql.SQL(_AUTEUR), _REV_PUBLIQUE=sql.SQL(_REV_PUBLIQUE)), (rev_id,)).fetchone()


def cartes_partagees(rev_id: int):
    with partages(), connect() as c:
        return c.execute("SELECT id, recto, verso, source FROM cartes WHERE revision_id = %s AND claunote_revision_publique(%s) "
                         "ORDER BY id", (rev_id, rev_id)).fetchall()


def campagne_partagee(campagne_id: int):
    """La campagne publique et ses révisions prêtes."""
    with partages(), connect() as c:
        k = c.execute(_q("SELECT k.*, {_AUTEUR} FROM campagnes k JOIN comptes a ON a.id = k.compte_id "
                         "WHERE k.id = %s AND k.public AND k.compte_id <> claunote_compte() AND claunote_compte_actif(k.compte_id)", _AUTEUR=sql.SQL(_AUTEUR)), (campagne_id,)).fetchone()
        if k is None:
            return None, []
        revs = c.execute("SELECT id, genre, sujet, matiere, niveau FROM revisions WHERE campagne_id = %s "
                         "AND statut = 'pret' ORDER BY matiere NULLS LAST, id", (campagne_id,)).fetchall()
        return k, revs


def documents_partages(ids: list[int]):
    """Sources d'une révision partagée : seulement celles qui sont publiques elles aussi."""
    with partages(), connect() as c:
        rows = c.execute(_q("SELECT d.id, d.titre, d.nom FROM documents d WHERE d.id = ANY(%s) AND {_DOC_PUBLIC}", _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)),
                         (ids,)).fetchall()
    par_id = {r["id"]: r for r in rows}
    return [par_id[i] for i in ids if i in par_id]


# --- Pastilles du menu, lues ensemble -------------------------------------------------------------------------------

def precharger_pastilles(compte_id: int, nouvelles_max: int | None = None, admin: bool = False,
                         alertes_depuis: str | None = None):
    """Les compteurs du menu en une requête (deux pour l'admin) au lieu d'une chacun : posés dans la mémoire de la
    requête, où nb_a_verifier(), nb_documents()… les trouvent. Rien n'est gardé après la page : jamais un compteur
    périmé. Une page qui s'en sert aussi (Réviser, Cours) appelle au début ; le menu ne relit alors que si elle a écrit.
    Sans mémoire de requête (worker, tests d'une fonction), rien n'est lu."""
    ctx, m = _compte.get(), _memoire_vive()
    deja = _cle_memoire("precharger_pastilles", (compte_id, nouvelles_max, admin, alertes_depuis), {})
    if m is None or not ctx or deja in m:
        return
    with connect() as c:
        r = c.execute(_q("""
            SELECT k.vues, k.nouvelles, d.classes, d.a_verifier,
                   {jour} AS nouvelles_du_jour,
                   (SELECT count(*) FROM import_fichiers WHERE decision = 'inutile' AND {A_MOI})
                     + (SELECT count(DISTINCT groupe) FROM import_fichiers WHERE decision = 'page' AND NOT sur AND {A_MOI})
                     + (SELECT count(*) FROM sensibles WHERE decision = 'doute' AND {A_MOI}) AS imports,
                   (SELECT count(*) > 1 FROM comptes WHERE actif) AS plusieurs,
                   EXISTS (SELECT 1 FROM articles a WHERE {compte} AND a.alerte AND NOT a.alerte_vue AND NOT a.lu
                             AND a.publie_le > now() - make_interval(hours => %(heures)s)) AS alertes,
                   (SELECT coalesce(jsonb_agg(to_jsonb(g)), '[]') FROM ({GENERATIONS}) g) AS generations
              FROM (SELECT count(*) FILTER (WHERE k.vue_le IS NOT NULL) AS vues,
                           count(*) FILTER (WHERE k.vue_le IS NULL) AS nouvelles
                      FROM cartes k WHERE {A_REVOIR} AND {ACTIVE}) k,
                   (SELECT count(*) FILTER (WHERE statut = 'classe') AS classes,
                           count(*) FILTER (WHERE statut <> 'classe' AND {A_MOI}) AS a_verifier
                      FROM documents WHERE statut IN ('classe', 'a_verifier', 'erreur')) d""",
                         jour=_q("({NOUVELLES_DU_JOUR})", NOUVELLES_DU_JOUR=sql.SQL(NOUVELLES_DU_JOUR)) if nouvelles_max else sql.SQL("0"),
                         A_MOI=sql.SQL(A_MOI), compte=_du_compte(), GENERATIONS=sql.SQL(_GENERATIONS),
                         A_REVOIR=sql.SQL(A_REVOIR), ACTIVE=sql.SQL(ACTIVE)),
                      {"heures": ALERTE_POPUP_HEURES, "compte": compte_id, "suivies": []}).fetchone()
    nouvelles = min(r["nouvelles"], max(0, nouvelles_max - r["nouvelles_du_jour"])) if nouvelles_max else r["nouvelles"]
    _poser("nb_cartes_a_revoir", r["vues"] + nouvelles, nouvelles_max=nouvelles_max)
    _poser("nb_documents", r["classes"])
    _poser("nb_a_verifier", r["a_verifier"])
    _poser("nb_import_a_confirmer", r["imports"])
    _poser("plusieurs_comptes", r["plusieurs"])
    _poser("generations", _generations(r["generations"], []), compte_id)
    if not r["alertes"]:   # presque toujours : pas d'alerte à faire surgir, donc rien à lire
        _poser("alertes_a_montrer", [])
    if admin:
        with sans_compte(), connect() as c:
            a = c.execute(_q("SELECT ({NB_DUELS}) AS duels, (SELECT count(*) FROM securite WHERE gravite = 'alerte' "
                             "AND le > COALESCE(%(depuis)s::timestamptz, now() - interval '7 days')) AS securite, "
                             "(SELECT count(*) FROM revisions r WHERE r.validation = 'attente' AND r.statut = 'en_attente' "
                             "AND {_SEULE}) + (SELECT count(*) FROM campagnes WHERE validation = 'attente' "
                             "AND statut = 'en_attente') AS demandes", _SEULE=sql.SQL(_SEULE), NB_DUELS=sql.SQL(NB_DUELS)),
                          {"depuis": alertes_depuis, **_p_duels(compte_id)}).fetchone()
        _poser("nb_duels_a_jouer", a["duels"], compte_id)
        _poser("securite_nb_alertes_depuis", a["securite"], alertes_depuis)
        _poser("nb_demandes_ia", a["demandes"])
    m[deja] = True


# --- Demandes IA des comptes sans forfait Claude (demandes_ia.py) ------------------------
# Lues et décidées hors du compte de la requête (sans_compte) : l'admin voit celles de tous les invités.

def mettre_en_demande(table: str, item_id: int) -> bool:
    """Marque une révision ou une campagne « chez l'admin » ; vrai si elle ne l'était pas déjà."""
    assert table in ("revisions", "campagnes")
    with sans_compte(), connect() as c:
        ok = c.execute(_q("UPDATE {table} SET validation = 'attente', demande_le = now() "
                          "WHERE id = %s AND validation IS NULL", table=sql.Identifier(table)), (item_id,)).rowcount == 1
        if ok and table == "campagnes":   # ses supports font partie de la même demande
            c.execute("UPDATE revisions SET validation = 'attente', demande_le = now() "
                      "WHERE campagne_id = %s AND statut = 'en_attente' AND validation IS NULL", (item_id,))
        return ok


# Support qui a sa propre demande : hors campagne, ou d'une campagne qui n'attend plus rien (relancé seul)
_SEULE = """NOT EXISTS (SELECT 1 FROM campagnes g WHERE g.id = r.campagne_id AND g.validation = 'attente'
                        AND g.statut = 'en_attente')"""


def demandes_ia():
    """Demandes en attente de l'admin, les plus anciennes d'abord (supports d'une campagne qui attend : avec elle)."""
    with sans_compte(), connect() as c:
        revs = c.execute(
            _q("""SELECT 'revision' AS quoi, r.id, r.genre, r.sujet, r.consigne, r.retouche, r.doc_ids, r.niveau,
                       r.matiere, r.demande_le, r.compte_id, {_AUTEUR}
                FROM revisions r JOIN comptes a ON a.id = r.compte_id
                WHERE r.validation = 'attente' AND r.statut = 'en_attente' AND {_SEULE}""", _AUTEUR=sql.SQL(_AUTEUR), _SEULE=sql.SQL(_SEULE))).fetchall()
        camps = c.execute(
            _q("""SELECT 'campagne' AS quoi, k.id, 'campagne' AS genre, k.titre AS sujet, k.consigne, NULL AS retouche,
                       k.debut, k.fin, k.demande_le, k.compte_id, {_AUTEUR},
                       (SELECT count(*) FROM revisions r WHERE r.campagne_id = k.id) AS nb_supports
                FROM campagnes k JOIN comptes a ON a.id = k.compte_id
                WHERE k.validation = 'attente' AND k.statut = 'en_attente'""", _AUTEUR=sql.SQL(_AUTEUR))).fetchall()
    return sorted([*revs, *camps], key=lambda d: (d["demande_le"] is None, d["demande_le"]))


@une_fois
def nb_demandes_ia() -> int:
    with sans_compte(), connect() as c:
        return c.execute(
            _q("SELECT (SELECT count(*) FROM revisions r WHERE r.validation = 'attente' AND r.statut = 'en_attente' "
               "AND {_SEULE}) + (SELECT count(*) FROM campagnes WHERE validation = 'attente' "
               "AND statut = 'en_attente') AS n", _SEULE=sql.SQL(_SEULE))).fetchone()["n"]


def decider_demande(quoi: str, item_id: int, oui: bool, erreur: str = ""):
    """Oui : la tâche part au prochain tour du worker, sur le forfait de l'admin. Non : en erreur avec la raison
    (une modification refusée garde la version d'avant). Renvoie la ligne décidée, ou None si déjà décidée."""
    with sans_compte(), connect() as c:
        if quoi == "campagne":
            k = c.execute("UPDATE campagnes SET validation = %s, statut = CASE WHEN %s THEN statut ELSE 'erreur' END, "
                          "erreur = CASE WHEN %s THEN erreur ELSE %s END "
                          "WHERE id = %s AND validation = 'attente' RETURNING id, titre AS sujet, compte_id",
                          ("acceptee" if oui else "refusee", oui, oui, erreur, item_id)).fetchone()
            if k:
                c.execute("UPDATE revisions SET validation = %s, statut = CASE WHEN %s THEN statut "
                          "WHEN contenu IS NOT NULL THEN 'pret' ELSE 'erreur' END, "
                          "retouche = CASE WHEN %s THEN retouche END, erreur = CASE WHEN %s THEN erreur ELSE %s END "
                          "WHERE campagne_id = %s AND statut = 'en_attente'",
                          ("acceptee" if oui else "refusee", oui, oui, oui, erreur, item_id))
            return k
        if oui:
            return c.execute("UPDATE revisions SET validation = 'acceptee' WHERE id = %s AND validation = 'attente' "
                             "RETURNING id, genre, sujet, compte_id, retouche", (item_id,)).fetchone()
        # Refus d'une modification (ou de « Refaire ») : la fiche reste prête, avec la raison ; sinon en erreur
        return c.execute(
            """UPDATE revisions SET validation = 'refusee', erreur = %(e)s,
                      statut = CASE WHEN contenu IS NOT NULL THEN 'pret' ELSE 'erreur' END,
                      retouche = NULL
               WHERE id = %(id)s AND validation = 'attente' RETURNING id, genre, sujet, compte_id""",
            {"e": erreur, "id": item_id}).fetchone()


def notifier_compte(compte_id: int | None, cle: str, titre: str, corps: str = "", url: str = "/",
                    statut: str = "attente") -> bool:
    """Notification pour un compte précis (None : les admins), d'où qu'on soit (site ou worker)."""
    with sans_compte(), connect() as c:
        return c.execute("INSERT INTO notifications (cle, titre, corps, url, compte_id, statut) "
                         "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (cle) DO NOTHING RETURNING id",
                         (cle, titre, corps, url, compte_id, statut)).fetchone() is not None


def bibliotheque_partagee():
    """Cours que les autres comptes ont rendus publics, comptés par niveau, matière, type (lecture seule)."""
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.niveau, d.matiere, d.type, count(*) AS n, array_agg(DISTINCT coalesce(nullif(a.nom, ''), a.identifiant)) AS auteurs
                FROM documents d JOIN comptes a ON a.id = d.compte_id WHERE {_DOC_PUBLIC}
                GROUP BY d.niveau, d.matiere, d.type ORDER BY d.niveau, d.matiere, d.type""", _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC))).fetchall()


def liste_partagee(niveau: str, matiere: str, type_: str = ""):
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT d.id, d.titre, d.nom, d.type, d.chapitre, d.date_doc, d.resume, d.tags, {_AUTEUR}
                FROM documents d JOIN comptes a ON a.id = d.compte_id
                WHERE {_DOC_PUBLIC} AND d.niveau = %(niveau)s AND d.matiere = %(matiere)s AND (%(type)s = '' OR d.type = %(type)s)
                ORDER BY d.date_doc DESC NULLS LAST, d.id DESC""", _AUTEUR=sql.SQL(_AUTEUR), _DOC_PUBLIC=sql.SQL(_DOC_PUBLIC)),
            {"niveau": niveau, "matiere": matiere, "type": type_ or ""}).fetchall()


def titres_documents_tous(ids: list[int]) -> dict[int, str]:
    """Titres des cours d'une demande IA, quel que soit le compte (page de l'admin)."""
    if not ids:
        return {}
    with sans_compte(), connect() as c:
        return {r["id"]: r["titre"] or r["nom"] for r in
                c.execute("SELECT id, titre, nom FROM documents WHERE id = ANY(%s)", (list(set(ids)),)).fetchall()}


# --- Notes (notes.py) : à chaque compte les siennes ; « Tout voir » de l'admin les montre toutes ---------------
# Seul l'auteur les modifie (compte_id = claunote_compte()), même l'admin avec « Tout voir ».

_NOTE_COLS = ("n.id, n.genre, n.titre, n.niveau, n.matiere, n.document_id, n.epinglee, n.public, n.archive_le, n.cree_le, "
              "n.maj_le, n.compte_id, left(n.contenu, 600) AS debut, length(n.contenu) AS taille, "
              "coalesce(nullif(a.nom, ''), a.identifiant) AS auteur, "
              "(SELECT coalesce(nullif(d.titre, ''), d.nom) FROM documents d WHERE d.id = n.document_id) AS cours_titre")
_NOTE_DE = "notes n LEFT JOIN comptes a ON a.id = n.compte_id"
_A_L_AUTEUR = "compte_id = claunote_compte()"


def creer_note(titre: str = "", contenu: str = "", niveau: str | None = None, matiere: str | None = None,
               document_id: int | None = None, genre: str = "note") -> dict:
    """genre : 'note', ou 'config' (carnet de configs SISR, configs.py)."""
    with connect() as c:
        return c.execute("INSERT INTO notes (titre, contenu, niveau, matiere, document_id, genre) "
                         "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, maj_le",
                         (titre, contenu, niveau, matiere, document_id, genre if genre == "config" else "note")).fetchone()


def note(note_id: int):
    with connect() as c:
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE n.id = %s", _NOTE_DE=sql.SQL(_NOTE_DE)), (note_id,)).fetchone()


CHAMPS_NOTE = {"titre", "contenu", "niveau", "matiere", "document_id", "epinglee", "archive_le"}


def maj_note(note_id: int, base=None, **champs) -> tuple[str, object]:
    """('ok', maj_le), ('conflit', note actuelle) si elle a changé depuis `base`, ('absente', None) sinon.
    `base` : la version (maj_le) sur laquelle l'éditeur a travaillé ; None : pas de contrôle (actions)."""
    inconnus = set(champs) - CHAMPS_NOTE
    if inconnus or not champs:
        raise ValueError(f"champs : {inconnus or 'aucun'}")
    cols = _colonnes(champs)
    with connect() as c:
        r = c.execute(_q("UPDATE notes SET {cols}, maj_le = clock_timestamp() WHERE id = %s AND {_A_L_AUTEUR} "
                         "AND (%s::timestamptz IS NULL OR maj_le = %s::timestamptz) RETURNING maj_le", cols=cols, _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                      (*champs.values(), note_id, base, base)).fetchone()
        if r:
            return "ok", r["maj_le"]
        actuelle = c.execute(_q("SELECT id, titre, contenu, maj_le FROM notes WHERE id = %s AND {_A_L_AUTEUR}", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                             (note_id,)).fetchone()
    return ("conflit", actuelle) if actuelle else ("absente", None)


def changer_note(note_id: int, **champs) -> bool:
    """Épingler, archiver, restaurer : sans toucher à la date de modification du texte."""
    inconnus = set(champs) - {"epinglee", "archive_le"}
    if inconnus or not champs:
        raise ValueError(f"champs : {inconnus or 'aucun'}")
    cols = _colonnes(champs)
    with connect() as c:
        return c.execute(_q("UPDATE notes SET {cols} WHERE id = %s AND {_A_L_AUTEUR}", cols=cols, _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (*champs.values(), note_id)).rowcount == 1


def ajouter_a_note_titree(titre: str, morceau: str) -> int:
    """Ajoute `morceau` à la fin de SA note (non archivée) nommée `titre`, créée au besoin. Renvoie son id.
    Sert aux extraits surlignés dans Actualités (une seule note « Extraits d'articles » par compte)."""
    with connect() as c:
        r = c.execute(_q("UPDATE notes SET contenu = CASE WHEN contenu = '' THEN %s ELSE contenu || E'\\n\\n' || %s END, "
                         "maj_le = clock_timestamp() WHERE id = (SELECT id FROM notes WHERE {_A_L_AUTEUR} "
                         "AND titre = %s AND archive_le IS NULL ORDER BY id LIMIT 1) RETURNING id", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                      (morceau, morceau, titre)).fetchone()
        if r:
            return r["id"]
        return c.execute("INSERT INTO notes (titre, contenu) VALUES (%s, %s) RETURNING id", (titre, morceau)).fetchone()["id"]


def versions_note(note_id: int) -> list[dict]:
    """Les versions gardées d'une note, de la plus récente à la plus ancienne (lisibles par son auteur, et par
    l'admin en « Tout voir », comme la note)."""
    with connect() as c:
        return c.execute("SELECT id, titre, contenu, le, raison FROM notes_versions WHERE note_id = %s "
                         "ORDER BY le DESC, id DESC", (note_id,)).fetchall()


def version_note(note_id: int, version_id: int):
    with connect() as c:
        return c.execute("SELECT id, titre, contenu, le, raison FROM notes_versions WHERE id = %s AND note_id = %s",
                         (version_id, note_id)).fetchone()


def revenir_version_note(note_id: int, version_id: int):
    """Remet SA note dans l'état d'une version. L'état actuel est gardé avant (on peut revenir du retour).
    Renvoie la nouvelle date de modification, None si la note ou la version n'est pas à lui."""
    with connect() as c, c.transaction():   # set_config(…, true) ne vaut que pour cette transaction
        c.execute("SELECT set_config('claunote.version_raison', 'avant_retour', true)")
        r = c.execute(_q("UPDATE notes n SET titre = v.titre, contenu = v.contenu, maj_le = clock_timestamp() "
                         "FROM notes_versions v WHERE n.id = %s AND v.id = %s AND v.note_id = n.id "
                         "AND n.{_A_L_AUTEUR} RETURNING n.maj_le", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (note_id, version_id)).fetchone()
    return r["maj_le"] if r else None


def eclaircir_versions_notes(maintenant: dt.datetime | None = None) -> int:
    """Éclaircit les vieilles versions, sans plafond de nombre : tout est gardé pendant 7 jours, puis la dernière
    version de chaque jour jusqu'à 3 mois, puis la dernière de chaque semaine. Renvoie le nombre effacé."""
    with connect() as c:
        return c.execute("""
            DELETE FROM notes_versions WHERE id IN (
                SELECT id FROM (
                    SELECT id, row_number() OVER (PARTITION BY note_id,
                        date_trunc(CASE WHEN le < %(t)s - interval '3 months' THEN 'week' ELSE 'day' END,
                                   le AT TIME ZONE 'Europe/Paris') ORDER BY le DESC, id DESC) AS rang
                    FROM notes_versions WHERE le < %(t)s - interval '7 days') x
                WHERE rang > 1)""", {"t": maintenant or dt.datetime.now(dt.timezone.utc)}).rowcount


TRIS_NOTES = {"modifiee": "n.maj_le DESC, n.id DESC", "creee": "n.cree_le DESC, n.id DESC",
              "titre": "lower(coalesce(nullif(n.titre, ''), ltrim(n.contenu, E'# \\t\\n-*>'))), n.id"}


def notes(q: str = "", niveau: str | None = None, matiere: str | None = None, libres: bool = False,
          archivees: bool = False, publiques_des_autres: bool = False, tri: str = "modifiee", genre: str | None = None):
    """Les notes (sans leur texte entier), épinglées puis les plus récentes. `q` : recherche pendant la frappe
    (début des mots, titre, matière et texte) ; `libres` : celles sans matière. `publiques_des_autres` : les notes
    que les autres comptes ont rendues publiques (lecture seule), avec les mêmes filtres."""
    from claunote import notes as n_
    conditions = [sql.SQL("n.archive_le IS NOT NULL" if archivees and not publiques_des_autres else "n.archive_le IS NULL")]
    if publiques_des_autres:
        conditions += [sql.SQL("n.public"), sql.SQL("n.compte_id <> claunote_compte()"),
                       sql.SQL("claunote_compte_actif(n.compte_id)")]
    params: list = []
    if genre:   # « Configs » : seulement le carnet de configs
        conditions.append(sql.SQL("n.genre = %s"))
        params.append(genre)
    if libres:
        conditions.append(sql.SQL("n.matiere IS NULL"))
    elif matiere:
        conditions.append(sql.SQL("n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s"))
        params += [matiere, niveau]
    requete = n_.requete_prefixe(q)
    if q.strip():
        conditions.append(sql.SQL("(n.recherche @@ to_tsquery('french', %s) OR n.titre ILIKE %s OR n.contenu ILIKE %s)"
                                  if requete else "(n.titre ILIKE %s OR n.contenu ILIKE %s)"))
        motif = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params += ([requete] if requete else []) + [motif, motif]
    ordre = sql.SQL(TRIS_NOTES.get(tri, TRIS_NOTES["modifiee"]))
    ordre = ordre if publiques_des_autres else _q("n.epinglee DESC, {ordre}", ordre=ordre)
    if requete:
        ordre = _q("ts_rank(n.recherche, to_tsquery('french', %s)) DESC, {ordre}", ordre=ordre)
        params.append(requete)
    with partages() if publiques_des_autres else nullcontext(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE {conditions} ORDER BY {ordre}",
                            _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), conditions=_et(conditions),
                            ordre=ordre),
                         params).fetchall()


def matieres_notes():
    """(niveau, matière, nombre) des notes en cours (pas archivées), pour les filtres."""
    with connect() as c:
        return c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL AND matiere IS NOT NULL "
                         "GROUP BY niveau, matiere ORDER BY niveau DESC NULLS LAST, matiere").fetchall()


def notes_par_matiere() -> dict:
    """Pour l'onglet Cours : {(niveau, matière): {"miennes": n, "publiques": n}} des notes en cours (pas archivées).
    « miennes » suit la règle du compte (ses notes ; tout en « Tout voir ») ; « publiques » : celles que les AUTRES
    comptes ont rendues publiques (jamais une note privée d'un autre)."""
    par: dict = {}
    with connect() as c:
        for r in c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL "
                           "AND matiere IS NOT NULL GROUP BY niveau, matiere").fetchall():
            par.setdefault((r["niveau"], r["matiere"]), {"miennes": 0, "publiques": 0})["miennes"] = r["n"]
    with partages(), connect() as c:
        for r in c.execute("SELECT niveau, matiere, count(*) AS n FROM notes WHERE archive_le IS NULL AND public "
                           "AND matiere IS NOT NULL AND compte_id <> claunote_compte() AND claunote_compte_actif(compte_id) GROUP BY niveau, matiere").fetchall():
            par.setdefault((r["niveau"], r["matiere"]), {"miennes": 0, "publiques": 0})["publiques"] = r["n"]
    return par


def nb_notes() -> dict:
    with connect() as c:
        return c.execute("SELECT count(*) FILTER (WHERE archive_le IS NULL) AS actives, "
                         "count(*) FILTER (WHERE archive_le IS NULL AND matiere IS NULL) AS libres, "
                         "count(*) FILTER (WHERE archive_le IS NOT NULL) AS archivees FROM notes").fetchone()


def notes_du_document(doc_id: int):
    """Ses notes sur ce cours (le sien, ou un cours partagé qu'il lit)."""
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.document_id = %s AND n.archive_le IS NULL "
                            "AND n.{_A_L_AUTEUR} ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (doc_id,)).fetchall()


def notes_matiere(niveau: str, matiere: str):
    """Ses notes d'une matière, à cocher pour une fiche ou un quiz."""
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s "
                            "AND n.archive_le IS NULL AND n.{_A_L_AUTEUR} ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (matiere, niveau)).fetchall()


def notes_publiques_du_document(doc_id: int):
    """Les notes que les autres comptes ont rendues publiques sur ce cours (lecture seule)."""
    with partages(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.document_id = %s AND n.public "
                            "AND n.archive_le IS NULL AND n.compte_id <> claunote_compte() AND claunote_compte_actif(n.compte_id) ORDER BY n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE)),
                         (doc_id,)).fetchall()


def notes_a_lier(niveau: str | None, matiere: str | None, doc_id: int):
    """Ses notes de la matière d'un cours qui ne sont rattachées à aucun cours : à lier en un appui."""
    if not matiere:
        return []
    with connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.matiere = %s AND n.niveau IS NOT DISTINCT FROM %s "
                            "AND n.document_id IS NULL AND n.archive_le IS NULL AND n.{_A_L_AUTEUR} "
                            "ORDER BY n.epinglee DESC, n.maj_le DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE), _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)), (matiere, niveau)).fetchall()


def lier_note(note_id: int, document_id: int | None, niveau: str | None = None, matiere: str | None = None) -> bool:
    """Rattache sa note à un cours (ou la détache : None). Une note sans matière prend celle du cours : sa copie
    kDrive (« kDrive seul ») change alors de dossier (Notes/Libres → Notes/<année>/<matière>), refaite au prochain
    tour sans toucher à maj_le (la version de l'éditeur)."""
    with connect() as c:
        return c.execute(_q("UPDATE notes SET document_id = %s, niveau = CASE WHEN matiere IS NULL THEN %s ELSE niveau END, "
                            "kdrive_copie_le = CASE WHEN matiere IS NULL AND %s::text IS NOT NULL THEN NULL "
                            "ELSE kdrive_copie_le END, "
                            "matiere = coalesce(matiere, %s) WHERE id = %s AND {_A_L_AUTEUR}", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (document_id, niveau, matiere, matiere, note_id)).rowcount == 1


def notes_pour_revision(doc_ids: list[int], matieres: list[tuple[str | None, str]], sujet: str | None = None,
                        choisies: list[int] | None = None, exclues: list[int] | None = None):
    """Notes que l'IA lit avec les cours d'une révision : les siennes et celles que les autres ont rendues
    publiques (jamais une note privée d'un autre), pas archivées, pas vides.

        cochées dans le formulaire ─┐
        rattachées aux cours lus ───┼─► toujours
        de la matière ──────────────┴─► toutes si la révision couvre la matière entière (`sujet` vide),
                                        sinon celles qui parlent du sujet (un mot du sujet suffit)
    `exclues` : décochées par l'élève, jamais lues. Ordre : cochées et rattachées, puis les plus proches du sujet."""
    from claunote import notes as n_
    requete = n_.requete_prefixe(sujet or "")
    souple = requete.replace(" & ", " | ") if requete else None
    niveaux = [niv or "" for niv, _ in matieres]
    noms = [mat for _, mat in matieres]
    with partages(), connect() as c:
        return c.execute(
            _q("""SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE}
               WHERE n.archive_le IS NULL AND length(btrim(n.contenu)) > 0
                 AND (n.compte_id = claunote_compte() OR (n.public AND claunote_compte_actif(n.compte_id))) AND NOT (n.id = ANY(%(exclues)s))
                 AND (n.id = ANY(%(choisies)s) OR n.document_id = ANY(%(docs)s)
                      OR (EXISTS (SELECT 1 FROM unnest(%(niveaux)s::text[], %(noms)s::text[]) AS m(niv, mat)
                                  WHERE n.matiere = m.mat AND coalesce(n.niveau, '') = m.niv)
                          AND (%(souple)s::text IS NULL OR n.recherche @@ to_tsquery('french', %(souple)s))))
               ORDER BY coalesce(n.id = ANY(%(choisies)s) OR n.document_id = ANY(%(docs)s), false) DESC,
                        CASE WHEN %(souple)s::text IS NULL THEN 0
                             ELSE ts_rank(n.recherche, to_tsquery('french', %(souple)s)) END DESC,
                        n.compte_id <> claunote_compte(), n.epinglee DESC, n.maj_le DESC, n.id""", _NOTE_DE=sql.SQL(_NOTE_DE)),
            {"exclues": list(exclues or []), "choisies": list(choisies or []), "docs": list(doc_ids or []),
             "niveaux": niveaux, "noms": noms, "souple": souple}).fetchall()


def notes_lisibles(ids: list[int]):
    """Notes citées par une révision : les siennes et les publiques des autres, dans l'ordre demandé."""
    if not ids:
        return []
    with partages(), connect() as c:
        lignes = c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                              "WHERE n.id = ANY(%s) AND (n.compte_id = claunote_compte() OR (n.public AND claunote_compte_actif(n.compte_id)))", _NOTE_DE=sql.SQL(_NOTE_DE)),
                           (list(ids),)).fetchall()
    par_id = {n["id"]: n for n in lignes}
    return [par_id[i] for i in ids if i in par_id]


def notes_choisies(ids: list[int]):
    """Notes cochées (les siennes seulement), texte compris."""
    if not ids:
        return []
    with connect() as c:
        return c.execute(_q("SELECT * FROM notes WHERE id = ANY(%s) AND {_A_L_AUTEUR} ORDER BY maj_le DESC", _A_L_AUTEUR=sql.SQL(_A_L_AUTEUR)),
                         (list(ids),)).fetchall()


def notes_pour_question(q: str, niveau: str | None, matiere: str | None, limite: int = 3):
    """Les notes qui parlent de la question (chat « Une question »), dans la matière choisie s'il y en a une :
    les siennes et celles que les autres ont rendues publiques, les plus proches d'abord."""
    from claunote import notes as n_
    requete = n_.requete_prefixe(q)
    if not requete:
        return []
    conditions = [sql.SQL("(n.compte_id = claunote_compte() OR (n.public AND claunote_compte_actif(n.compte_id)))"), sql.SQL("n.archive_le IS NULL"),
                  sql.SQL("n.recherche @@ to_tsquery('french', %s)")]
    params = [requete]
    if matiere:
        conditions.append(sql.SQL("n.matiere = %s"))
        params.append(matiere)
    if niveau:
        conditions.append(sql.SQL("n.niveau IS NOT DISTINCT FROM %s"))
        params.append(niveau)
    with partages(), connect() as c:
        # Les mots d'une question ne sont pas tous dans la note : au moins l'un d'eux (|), les meilleures d'abord
        souple = requete.replace(" & ", " | ")
        params[0] = souple
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE {conditions} "
                            "ORDER BY ts_rank(n.recherche, to_tsquery('french', %s)) DESC, n.compte_id <> claunote_compte() "
                            "LIMIT %s", _NOTE_DE=sql.SQL(_NOTE_DE), conditions=_et(conditions)),
                         (*params, requete, limite)).fetchall()


def cours_pour_note(niveau: str, matiere: str):
    """Cours auxquels rattacher une note : les siens et ceux qu'il lit en partage, de cette matière."""
    with partages(), connect() as c:
        lignes = c.execute("SELECT d.id, d.titre, d.nom, d.type, d.date_doc, d.compte_id FROM documents d "
                           "WHERE d.statut = 'classe' AND d.niveau = %s AND d.matiere = %s "
                           "ORDER BY d.compte_id <> claunote_compte(), d.date_doc DESC NULLS LAST, d.id DESC",
                           (niveau, matiere)).fetchall()
    vus, uniques = set(), []
    for d in lignes:                      # même titre en double (scans repris) : un seul, le sien et le plus récent
        cle = " ".join((d["titre"] or d["nom"] or "").casefold().split())
        if cle not in vus:
            vus.add(cle)
            uniques.append(d)
    return uniques


def cours_lisible(doc_id: int):
    """Le cours si ce compte peut le lire (le sien, ou partagé avec lui) : titre, matière, à qui."""
    with partages(), connect() as c:
        return c.execute("SELECT d.id, d.titre, d.nom, d.niveau, d.matiere, d.type, d.compte_id FROM documents d "
                         "WHERE d.id = %s AND (d.compte_id = claunote_compte() OR claunote_tout() OR d.statut = 'classe')",
                         (doc_id,)).fetchone()


def partages_notes():
    with partages(), connect() as c:
        return c.execute(_q("SELECT {_NOTE_COLS} FROM {_NOTE_DE} WHERE n.public AND n.archive_le IS NULL "
                            "AND n.compte_id <> claunote_compte() AND claunote_compte_actif(n.compte_id) ORDER BY n.maj_le DESC, n.id DESC", _NOTE_COLS=sql.SQL(_NOTE_COLS), _NOTE_DE=sql.SQL(_NOTE_DE))).fetchall()


def note_partagee(note_id: int):
    with partages(), connect() as c:
        return c.execute(_q("SELECT n.*, coalesce(nullif(a.nom, ''), a.identifiant) AS auteur FROM {_NOTE_DE} "
                            "WHERE n.id = %s AND n.public AND n.archive_le IS NULL AND n.compte_id <> claunote_compte() AND claunote_compte_actif(n.compte_id)", _NOTE_DE=sql.SQL(_NOTE_DE)),
                         (note_id,)).fetchone()


# --- Santé de la VM (sante.py) -----------------------------------------------------------------------------

def taille_base_mo() -> float:
    with sans_compte(), connect() as c:
        return c.execute("SELECT pg_database_size(current_database()) / 1048576.0 AS mo").fetchone()["mo"]


def sante_noter(m: dict):
    with sans_compte(), connect() as c:
        c.execute("INSERT INTO sante_mesures (cpu, ram_pct, ram_mo, ram_total_mo, swap_mo, charge, disque_libre_go, "
                  "base_mo) VALUES (%(cpu)s, %(ram_pct)s, %(ram_mo)s, %(ram_total_mo)s, %(swap_mo)s, %(charge)s, "
                  "%(disque_libre_go)s, %(base_mo)s) ON CONFLICT (le) DO NOTHING", m)


def sante_pages_noter(lignes: list[dict]):
    if not lignes:
        return
    with sans_compte(), connect() as c:
        c.cursor().executemany(
            "INSERT INTO sante_pages (le, chemin, n, moyenne_ms, p95_ms, max_ms) "
            "VALUES (%(le)s, %(chemin)s, %(n)s, %(moyenne_ms)s, %(p95_ms)s, %(max_ms)s)", lignes)


def sante_serie(heures: int = 24, points: int = 96) -> list[dict]:
    """Mesures regroupées en `points` intervalles (graphique de la page État) : moyenne et pic."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT to_timestamp(floor(extract(epoch FROM le) / %(pas)s) * %(pas)s) AS le,
                      avg(cpu) AS cpu, max(cpu) AS cpu_max, avg(ram_pct) AS ram_pct, max(ram_pct) AS ram_max,
                      max(swap_mo) AS swap_mo, avg(charge) AS charge
                 FROM sante_mesures WHERE le > now() - make_interval(hours => %(h)s)
                GROUP BY 1 ORDER BY 1""", {"h": heures, "pas": heures * 3600 / points}).fetchall()


def sante_derniere() -> dict | None:
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM sante_mesures ORDER BY le DESC LIMIT 1").fetchone()


def sante_recentes(minutes: int) -> list[dict]:
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM sante_mesures WHERE le > now() - make_interval(mins => %s) ORDER BY le",
                         (minutes,)).fetchall()


def sante_pages_lentes(heures: int = 24, limite: int = 12) -> list[dict]:
    """Pages les plus lentes côté serveur : moyenne pondérée, pire p95 d'une fenêtre, pire temps."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT chemin, sum(n)::int AS n, sum(moyenne_ms * n) / sum(n) AS moyenne_ms,
                      max(p95_ms) AS p95_ms, max(max_ms) AS max_ms
                 FROM sante_pages WHERE le > now() - make_interval(hours => %s)
                GROUP BY chemin ORDER BY sum(moyenne_ms * n) / sum(n) DESC LIMIT %s""",
            (heures, limite)).fetchall()


def sante_page(chemin: str, minutes: int) -> dict:
    """Ouvertures récentes d'une page : nombre, moyenne, pire temps (alerte « Actualités lente »)."""
    with sans_compte(), connect() as c:
        r = c.execute(
            """SELECT coalesce(sum(n), 0)::int AS n, sum(moyenne_ms * n) / nullif(sum(n), 0) AS moyenne_ms,
                      max(max_ms) AS max_ms
                 FROM sante_pages WHERE chemin = %s AND le > now() - make_interval(mins => %s)""",
            (chemin, minutes)).fetchone()
    return dict(r)


def sante_purger(jours: int = 14) -> int:
    with sans_compte(), connect() as c:
        n = c.execute("DELETE FROM sante_mesures WHERE le < now() - make_interval(days => %s)", (jours,)).rowcount
        return n + c.execute("DELETE FROM sante_pages WHERE le < now() - make_interval(days => %s)",
                             (jours,)).rowcount


# --- Mode duel (duel.py) : toujours sans compte ; ce sont les routes qui vérifient que le compte est l'un des deux
# joueurs (pages/reviser.py, _duel_ou_404) ---

_DUEL = """SELECT d.*, coalesce(nullif(a.nom, ''), a.identifiant) AS createur_nom,
                  coalesce(nullif(b.nom, ''), b.identifiant) AS adversaire_nom
           FROM duels d JOIN comptes a ON a.id = d.createur_id JOIN comptes b ON b.id = d.adversaire_id"""


def creer_duel(createur_id: int, adversaire_id: int, revision_id: int | None, sujet: str, questions: list[dict],
               duree: int) -> int:
    with sans_compte(), connect() as c:
        return c.execute("INSERT INTO duels (createur_id, adversaire_id, revision_id, sujet, questions, duree) "
                         "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                         (createur_id, adversaire_id, revision_id, sujet, Jsonb(questions), duree)).fetchone()["id"]


def duel(duel_id: int, compte_id: int):
    """Le duel s'il oppose ce compte, sinon None (même identifiant exact)."""
    with sans_compte(), connect() as c:
        return c.execute(_q("{_DUEL} WHERE d.id = %s AND %s IN (d.createur_id, d.adversaire_id)", _DUEL=sql.SQL(_DUEL)),
                         (duel_id, compte_id)).fetchone()


def duels_du_compte(compte_id: int, limite: int | None = 30):
    with sans_compte(), connect() as c:
        return c.execute(_q("{_DUEL} WHERE %s IN (d.createur_id, d.adversaire_id) ORDER BY d.cree_le DESC, d.id DESC "
                            "LIMIT %s", _DUEL=sql.SQL(_DUEL)), (compte_id, limite)).fetchall()


NB_DUELS = """SELECT count(*) AS n FROM duels
               WHERE (((adversaire_id = %(k)s AND statut = 'invite') OR (%(k)s IN (createur_id, adversaire_id) AND statut = 'pret'))
                      AND cree_le > now() - make_interval(secs => %(expire)s))
                  OR (%(k)s IN (createur_id, adversaire_id) AND statut = 'en_cours'
                      AND debut_ms + 1000 * (%(decompte)s + jsonb_array_length(questions) * (duree + %(revelation)s))::bigint
                          > extract(epoch FROM now()) * 1000)"""


def _p_duels(compte_id: int) -> dict:
    return {"k": compte_id, "expire": EXPIRE_INVITATION, "decompte": DECOMPTE, "revelation": REVELATION}


@une_fois
def nb_duels_a_jouer(compte_id: int) -> int:
    """Défis reçus pas encore acceptés, et duels prêts ou en cours (pastille, carte sur Réviser). Le statut ne change
    que quand quelqu'un ouvre le duel : un défi périmé ou un duel dont le temps est écoulé ne compte pas."""
    with sans_compte(), connect() as c:
        return c.execute(NB_DUELS, _p_duels(compte_id)).fetchone()["n"]


def changer_statut_duel(duel_id: int, avant: tuple[str, ...], apres: str, debut_ms: int | None = None) -> bool:
    """Passe le duel d'un des statuts « avant » à « apres » (rien si un autre l'a déjà changé)."""
    with sans_compte(), connect() as c:
        return c.execute(
            "UPDATE duels SET statut = %s, debut_ms = coalesce(%s, debut_ms), "
            "fini_le = CASE WHEN %s IN ('fini', 'refuse', 'annule', 'expire') THEN now() ELSE fini_le END "
            "WHERE id = %s AND statut = ANY(%s) RETURNING id",
            (apres, debut_ms, apres, duel_id, list(avant))).fetchone() is not None


def noter_presence_duel(duel_id: int, compte_id: int, le_ms: int):
    with sans_compte(), connect() as c:
        c.execute("UPDATE duels SET presence = presence || jsonb_build_object(%s::text, %s::bigint) WHERE id = %s",
                  (str(compte_id), le_ms, duel_id))


def repondre_duel(duel_id: int, compte_id: int, i: int, choix: int, le_ms: int) -> bool:
    """Une seule réponse par question et par joueur : la première compte."""
    j, q = str(compte_id), str(i)
    with sans_compte(), connect() as c:
        return c.execute(
            "UPDATE duels SET reponses = reponses || jsonb_build_object(%s::text, "
            "  coalesce(reponses -> %s, '{}') || jsonb_build_object(%s::text, jsonb_build_object('choix', %s::int, 'le', %s::bigint))) "
            "WHERE id = %s AND statut = 'en_cours' AND NOT coalesce((reponses -> %s) ? %s, false) RETURNING id",
            (j, j, q, choix, le_ms, duel_id, j, q)).fetchone() is not None


def expirer_duels(avant_secondes: int) -> int:
    """Défis restés sans suite (pas acceptés, ou acceptés sans que les deux se retrouvent)."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE duels SET statut = 'expire', fini_le = now() WHERE statut IN ('invite', 'pret') "
                         "AND cree_le < now() - make_interval(secs => %s)", (avant_secondes,)).rowcount


# --- Recherche globale (recherche.py) ------------------------------------------
# Une barre pour tout : notes, révisions et Actualités par les mots et par le sens (les cours : recherche() et
# chercher_passages() plus haut). Les identifiants se choisissent en propriétaire des tables avec un filtre explicite
# (_ids_sans_rls : sous la règle, la base ne sait pas se servir des index du texte ni des vecteurs), exactement la
# visibilité du compte : les siens, et ce que les autres ont rendu public. Les lignes montrées sont relues ensuite
# sous la règle de la base : rien d'un autre compte ne peut s'afficher, même par erreur.

SENS_ARTICLES_JOURS = 30    # articles vectorisés : le dernier mois (plus vieux : par les mots seulement)
SENS_ARTICLES_GARDES = 40   # vecteurs d'articles effacés au-delà (la table d'articles va jusqu'à 120 jours)
# Textes vectorisés : le début suffit pour le sens (le modèle local lit ~2 000 caractères)
_NOTE_SENS = "left(n.titre || E'\\n' || coalesce(n.matiere, '') || E'\\n' || n.contenu, 2000)"
_REV_SENS = "left(r.sujet || E'\\n' || coalesce(r.matiere, '') || E'\\n' || coalesce(r.contenu, ''), 2000)"
_ART_SENS = "left(coalesce(nullif(a.titre_ia, ''), a.titre) || E'\\n' || a.extrait, 1000)"
# Même expression que l'index revisions_recherche (sinon la base relit chaque révision)
_REV_MOTS = ("(setweight(to_tsvector('french', coalesce(r.sujet, '')), 'A') || "
             "setweight(to_tsvector('french', left(coalesce(r.contenu, ''), 200000)), 'C'))")
_NOTE_VISIBLE = "n.archive_le IS NULL AND (n.compte_id = claunote_compte() OR (n.public AND claunote_compte_actif(n.compte_id)))"
_REV_VISIBLE = ("r.statut = 'pret' AND r.archive_le IS NULL AND (r.compte_id = claunote_compte() "
                "OR (claunote_compte_actif(r.compte_id) AND (r.public OR claunote_campagne_publique(r.campagne_id))))")


def sens_a_calculer(genre: str, limite: int, apres: int = 0) -> list[dict]:
    """Éléments dont le sens manque ou a changé (worker, travail interne) : id, texte, empreinte.
    Une note qu'on est en train d'écrire attend 2 minutes de calme (pas un calcul à chaque sauvegarde).
    Le modèle fait partie de l'empreinte : un vecteur calculé par un autre est refait."""
    m = {"m": modele_sens.SIGNATURE + "|", "n": limite}
    with connect() as c:
        if genre == "note":
            return c.execute(
                _q("""SELECT n.id, {_NOTE_SENS} AS texte, %(m)s || md5({_NOTE_SENS}) AS empreinte
                    FROM notes n LEFT JOIN sens_notes s ON s.note_id = n.id
                    WHERE n.archive_le IS NULL AND n.maj_le < now() - interval '2 minutes'
                      AND btrim(n.titre || n.contenu) <> '' AND s.empreinte IS DISTINCT FROM %(m)s || md5({_NOTE_SENS})
                    ORDER BY n.maj_le DESC LIMIT %(n)s""", _NOTE_SENS=sql.SQL(_NOTE_SENS)), m).fetchall()
        if genre == "revision":
            return c.execute(
                _q("""SELECT r.id, {_REV_SENS} AS texte, %(m)s || md5({_REV_SENS}) AS empreinte
                    FROM revisions r LEFT JOIN sens_revisions s ON s.revision_id = r.id
                    WHERE r.statut = 'pret' AND r.contenu IS NOT NULL AND r.archive_le IS NULL
                      AND s.empreinte IS DISTINCT FROM %(m)s || md5({_REV_SENS})
                    ORDER BY r.id DESC LIMIT %(n)s""", _REV_SENS=sql.SQL(_REV_SENS)), m).fetchall()
        # Articles : dans l'ordre d'arrivée, à partir du dernier vu (le worker garde où il en est)
        return c.execute(
            _q("""SELECT a.id, a.compte_id, a.publie_le, {_ART_SENS} AS texte, %(m)s || md5({_ART_SENS}) AS empreinte
                FROM articles a WHERE a.id > %(apres)s AND a.publie_le > now() - make_interval(days => %(jours)s)
                  AND NOT EXISTS (SELECT 1 FROM sens_articles s WHERE s.article_id = a.id AND starts_with(s.empreinte, %(m)s))
                ORDER BY a.id LIMIT %(n)s""", _ART_SENS=sql.SQL(_ART_SENS)),
            {**m, "apres": apres, "jours": SENS_ARTICLES_JOURS}).fetchall()


def sens_articles_debut() -> int:
    """Premier article du dernier mois (id - 1) : là où le worker commence après un démarrage."""
    with connect() as c:
        r = c.execute("SELECT min(id) AS i FROM articles WHERE publie_le > now() - make_interval(days => %s)",
                      (SENS_ARTICLES_JOURS,)).fetchone()
    return (r["i"] or 1) - 1


def sens_articles_connus(empreintes: list[str]) -> dict[str, str]:
    """Vecteurs déjà calculés pour ces textes (le même article recopié dans un fil en miroir)."""
    if not empreintes:
        return {}
    with connect() as c:
        return {r["empreinte"]: r["v"] for r in c.execute(
            "SELECT DISTINCT ON (empreinte) empreinte, vecteur::text AS v FROM sens_articles WHERE empreinte = ANY(%s)",
            (list(set(empreintes)),)).fetchall()}


def sens_poser(genre: str, lignes: list[dict], vecteurs: list) -> None:
    """Enregistre le sens calculé (vecteurs : listes de nombres ou texte pgvector)."""
    v = [str(x) if not isinstance(x, str) else x for x in vecteurs]
    with connect() as c, c.cursor() as cur:
        if genre == "note":
            cur.executemany("INSERT INTO sens_notes (note_id, empreinte, vecteur) VALUES (%s, %s, %s::vector) "
                            "ON CONFLICT (note_id) DO UPDATE SET empreinte = EXCLUDED.empreinte, vecteur = EXCLUDED.vecteur",
                            [(l["id"], l["empreinte"], x) for l, x in zip(lignes, v)])
        elif genre == "revision":
            cur.executemany("INSERT INTO sens_revisions (revision_id, empreinte, vecteur) VALUES (%s, %s, %s::vector) "
                            "ON CONFLICT (revision_id) DO UPDATE SET empreinte = EXCLUDED.empreinte, vecteur = EXCLUDED.vecteur",
                            [(l["id"], l["empreinte"], x) for l, x in zip(lignes, v)])
        else:
            # L'article a pu être effacé entre-temps (nettoyage) : ignoré
            cur.executemany("INSERT INTO sens_articles (article_id, compte_id, publie_le, empreinte, vecteur) "
                            "SELECT %s, %s, %s, %s, %s::vector WHERE EXISTS (SELECT 1 FROM articles WHERE id = %s) "
                            "ON CONFLICT (article_id) DO UPDATE SET empreinte = EXCLUDED.empreinte, vecteur = EXCLUDED.vecteur",
                            [(l["id"], l["compte_id"], l["publie_le"], l["empreinte"], x, l["id"])
                             for l, x in zip(lignes, v)])


def sens_articles_purger() -> int:
    with connect() as c:
        return c.execute("DELETE FROM sens_articles WHERE publie_le < now() - make_interval(days => %s)",
                         (SENS_ARTICLES_GARDES,)).rowcount


def sens_global_possible() -> bool:
    """Les tables de vecteurs de la recherche globale existent (pgvector présent)."""
    if _vecteurs.get("global") is None:
        with connect() as c:
            _vecteurs["global"] = c.execute("SELECT to_regclass('sens_notes') IS NOT NULL AS ok").fetchone()["ok"]
    return _vecteurs["global"]


def global_mots(genre: str, q: str, limite: int = 40) -> list[int]:
    """Identifiants qui contiennent tous les mots (les plus pertinents d'abord), puis, s'il y en a peu, au moins
    l'un des mots importants (une question tapée en entier)."""
    from claunote.question import requete as mots_souples   # import ici : question charge l'agent
    q = (q or "").strip()[:200]
    if not q:
        return []
    souple = mots_souples(q)
    if genre == "note":
        table, x, vecteur_mots, visible = "notes", "n", "n.recherche", _NOTE_VISIBLE
    else:
        table, x, vecteur_mots, visible = "revisions", "r", _REV_MOTS, _REV_VISIBLE
    table, x, vecteur_mots, visible = sql.Identifier(table), sql.Identifier(x), sql.SQL(vecteur_mots), sql.SQL(visible)
    trouves: list[int] = []
    with connect() as c, _ids_sans_rls(c):
        for fonction, texte in (("websearch_to_tsquery", q), ("to_tsquery", souple)):
            if len(trouves) >= 5 or not texte:
                break
            try:
                with c.transaction():
                    lignes = c.execute(
                        _q("""SELECT {x}.id FROM {table} {x}, {fonction}('french', %(q)s) AS rq
                            WHERE {vecteur_mots} @@ rq AND {visible} AND NOT ({x}.id = ANY(%(vus)s))
                            ORDER BY ts_rank({vecteur_mots}, rq) DESC, {x}.id DESC LIMIT %(n)s""", x=x, table=table,
                           fonction=sql.Identifier(fonction), vecteur_mots=vecteur_mots, visible=visible),
                        {"q": texte, "vus": trouves, "n": limite - len(trouves)}).fetchall()
            except psycopg.Error:   # requête souple illisible pour PostgreSQL : les mots exacts suffisent
                continue
            trouves += [l["id"] for l in lignes]
    return trouves


def global_sens(genre: str, vecteur: list | None, limite: int = 20, aussi: list[int] | None = None) -> list[tuple[int, float]]:
    """(identifiant, distance) des éléments visibles les plus proches par le sens ; rien sans pgvector. Seulement les
    vecteurs du modèle actuel (début de l'empreinte). `aussi` : ceux-là aussi, même loin (trouvés par les mots)."""
    if vecteur is None or not sens_global_possible():
        return []
    p = {"v": str(vecteur), "n": limite, "m": modele_sens.SIGNATURE + "|", "aussi": list(aussi or [])}
    if genre == "note":
        i, d = sql.SQL("n.id"), sql.SQL("s.vecteur <=> %(v)s::vector")
        source = _q("sens_notes s JOIN notes n ON n.id = s.note_id WHERE starts_with(s.empreinte, %(m)s) AND {x}",
                    x=sql.SQL(_NOTE_VISIBLE))
    elif genre == "revision":
        i, d = sql.SQL("r.id"), sql.SQL("s.vecteur <=> %(v)s::vector")
        source = _q("sens_revisions s JOIN revisions r ON r.id = s.revision_id WHERE starts_with(s.empreinte, %(m)s) AND {x}",
                    x=sql.SQL(_REV_VISIBLE))
    else:
        # Ses articles seulement (pas ceux des autres comptes, même en « Tout voir »)
        i, d = sql.SQL("article_id"), sql.SQL("vecteur <=> %(v)s::vector")
        source = sql.SQL("sens_articles WHERE compte_id = claunote_compte() AND starts_with(empreinte, %(m)s)")
    with connect() as c, _ids_sans_rls(c):
        if genre == "article":
            # L'index des vecteurs continue de chercher tant qu'il n'a pas assez d'articles de ce compte (pgvector 0.8,
            # sinon ignoré)
            for nom, valeur in (("hnsw.iterative_scan", "relaxed_order"), ("hnsw.ef_search", "100")):
                try:
                    with c.transaction():
                        c.execute("SELECT set_config(%s, %s, true)", (nom, valeur))
                except psycopg.Error:
                    pass
        lignes = c.execute(_q("SELECT {i} AS id, {d} AS d FROM {source} ORDER BY {d} LIMIT %(n)s", i=i, d=d, source=source), p).fetchall()
        if p["aussi"]:
            lignes += c.execute(_q("SELECT {i} AS id, {d} AS d FROM {source} AND {i} = ANY(%(aussi)s)", i=i, d=d, source=source), p).fetchall()
    return sorted({l["id"]: float(l["d"]) for l in lignes}.items(), key=lambda x: x[1])


def global_lignes(genre: str, ids: list[int], q: str = "") -> dict[int, dict]:
    """Ce qu'on montre de chaque élément trouvé, relu sous la règle de la base (ses éléments et les publics)."""
    if not ids:
        return {}
    options = sql.Literal("MaxFragments=2, MaxWords=25, MinWords=8")
    with partages(), connect() as c:
        if genre == "note":
            lignes = c.execute(
                _q("""SELECT n.id, n.titre, n.niveau, n.matiere, n.maj_le, n.compte_id, n.public, left(n.contenu, 600) AS debut,
                           coalesce(nullif(a.nom, ''), a.identifiant) AS auteur,
                           ts_headline('french', left(n.contenu, 20000), websearch_to_tsquery('french', %s), {options}) AS extrait
                    FROM notes n LEFT JOIN comptes a ON a.id = n.compte_id
                    WHERE n.id = ANY(%s) AND {_NOTE_VISIBLE}""", options=options, _NOTE_VISIBLE=sql.SQL(_NOTE_VISIBLE)), (q, list(ids))).fetchall()
        elif genre == "revision":
            # Quiz et flashcards sont du JSON : pas d'extrait (illisible), le titre suffit
            lignes = c.execute(
                _q("""SELECT r.id, r.genre, r.sujet, r.niveau, r.matiere, r.cree_le, r.compte_id, r.public,
                           coalesce(nullif(a.nom, ''), a.identifiant) AS auteur,
                           CASE WHEN left(ltrim(coalesce(r.contenu, '')), 1) IN ('{{', '[') THEN NULL
                                ELSE ts_headline('french', left(r.contenu, 20000), websearch_to_tsquery('french', %s),
                                                 {options}) END AS extrait
                    FROM revisions r LEFT JOIN comptes a ON a.id = r.compte_id
                    WHERE r.id = ANY(%s) AND {_REV_VISIBLE}""", options=options, _REV_VISIBLE=sql.SQL(_REV_VISIBLE)), (q, list(ids))).fetchall()
        else:
            mon = (_compte.get() or (None,))[0]   # ses articles seulement, comme global_sens (pas en « Tout voir »)
            lignes = [_editeur(l) for l in _articles_par_ids(c, ids).values() if mon is None or l["compte_id"] == mon]
    return {l["id"]: l for l in lignes}


# --- Mémoire perso de l'IA (memoire.py) ------------------------------------------------------------------------

def souvenir_retenir(compte_id: int, cle: str, genre: str, texte: str, source: str, matiere: str | None,
                     poids: int, ajouter: bool):
    """Un souvenir effacé par l'élève (oublie) n'est jamais réécrit."""
    with connect() as c:
        c.execute(
            """INSERT INTO souvenirs (compte_id, cle, genre, texte, source, matiere, poids)
               VALUES (%(c)s, %(cle)s, %(g)s, %(t)s, %(s)s, %(m)s, %(p)s)
               ON CONFLICT (compte_id, cle) DO UPDATE SET genre = EXCLUDED.genre, texte = EXCLUDED.texte,
                   matiere = coalesce(EXCLUDED.matiere, souvenirs.matiere), maj_le = now(),
                   poids = CASE WHEN %(a)s THEN souvenirs.poids + EXCLUDED.poids ELSE EXCLUDED.poids END
               WHERE NOT souvenirs.oublie""",
            {"c": compte_id, "cle": cle, "g": genre, "t": texte, "s": source, "m": matiere, "p": poids, "a": ajouter})


def souvenirs_elaguer(compte_id: int, garder: int):
    """Au-delà de `garder`, les moins utiles partent (jamais les épinglés ni ceux écrits par l'élève)."""
    with connect() as c:
        c.execute(
            """DELETE FROM souvenirs WHERE id IN (
                   SELECT id FROM souvenirs WHERE compte_id = %s AND NOT oublie AND NOT epingle AND source <> 'moi'
                   ORDER BY poids DESC, maj_le DESC OFFSET %s)""", (compte_id, garder))


def souvenirs(compte_id: int) -> list[dict]:
    with connect() as c:
        return c.execute("SELECT * FROM souvenirs WHERE compte_id = %s AND NOT oublie "
                         "ORDER BY epingle DESC, poids DESC, maj_le DESC", (compte_id,)).fetchall()


def souvenir_regle(compte_id: int, cle: str):
    with connect() as c:
        c.execute("DELETE FROM souvenirs WHERE compte_id = %s AND cle = %s AND NOT oublie AND NOT epingle",
                  (compte_id, cle))


def souvenirs_regles_prefixe(compte_id: int, prefixe: str):
    with connect() as c:
        c.execute("DELETE FROM souvenirs WHERE compte_id = %s AND starts_with(cle, %s) AND NOT oublie AND NOT epingle",
                  (compte_id, prefixe))


def souvenir_oublier(compte_id: int, souvenir_id: int) -> bool:
    """Ce qu'il a écrit lui-même part vraiment ; un souvenir appris garde seulement sa clé pour ne pas revenir."""
    with connect() as c:
        r = c.execute("DELETE FROM souvenirs WHERE id = %s AND compte_id = %s AND source = 'moi'",
                      (souvenir_id, compte_id))
        if r.rowcount:
            return True
        r = c.execute("UPDATE souvenirs SET oublie = true, texte = '', matiere = NULL, epingle = false, maj_le = now() "
                      "WHERE id = %s AND compte_id = %s", (souvenir_id, compte_id))
        return r.rowcount > 0


def souvenir_epingler(compte_id: int, souvenir_id: int, oui: bool) -> bool:
    with connect() as c:
        return c.execute("UPDATE souvenirs SET epingle = %s WHERE id = %s AND compte_id = %s AND NOT oublie",
                         (bool(oui), souvenir_id, compte_id)).rowcount > 0


def souvenirs_effacer(compte_id: int) -> int:
    with connect() as c:
        return c.execute("DELETE FROM souvenirs WHERE compte_id = %s", (compte_id,)).rowcount


def carte_pour_memoire(carte_id: int, compte_id: int, depuis: dt.datetime) -> dict | None:
    """Recto/verso, matière, « À revoir » des 45 derniers jours et les 3 dernières notes (la plus récente d'abord)."""
    with connect() as c:
        return c.execute(
            """SELECT k.recto, k.verso, r.matiere,
                      (SELECT count(*) FROM revues_cartes v WHERE v.carte_id = k.id AND v.note = 0
                          AND v.le > greatest(now() - interval '45 days', %s)) AS oublis,
                      (SELECT array_agg(note ORDER BY le DESC) FROM (SELECT note, le FROM revues_cartes v
                          WHERE v.carte_id = k.id AND v.le > %s ORDER BY le DESC LIMIT 3) d) AS dernieres
               FROM cartes k JOIN revisions r ON r.id = k.revision_id
               WHERE k.id = %s AND k.compte_id = %s""", (depuis, depuis, carte_id, compte_id)).fetchone()


def scores_quiz_matiere(compte_id: int, matiere: str, depuis: dt.datetime) -> dict:
    """Moyenne des 5 derniers quiz notés de la matière : {"n", "taux"}."""
    with connect() as c:
        lignes = c.execute(
            """SELECT (score->>'bonnes')::int AS bonnes, (score->>'total')::int AS total FROM revisions
               WHERE compte_id = %s AND genre = 'quiz' AND matiere = %s AND score IS NOT NULL
                 AND (score->>'total')::int > 0 AND coalesce(fait_le, cree_le) > %s
               ORDER BY coalesce(fait_le, cree_le) DESC LIMIT 5""", (compte_id, matiere, depuis)).fetchall()
    total = sum(r["total"] for r in lignes)
    return {"n": len(lignes), "taux": (sum(r["bonnes"] for r in lignes) / total) if total else 0.0}


# --- Erreurs regroupées (erreurs.py, page Serveur › Erreurs) -------------------------------------------------

def erreur_noter(empreinte: str, source: str, genre: str, type_: str, message: str, lieu: str, contexte: str,
                 pile: str, compte_id: int | None) -> dict:
    """Une occurrence de plus. Rend nb, lieu, source, fois_heure, revenue_maintenant (elle était marquée résolue)
    et alerte_possible (pas de notification pour elle depuis 24 h)."""
    with sans_compte(), connect() as c, c.transaction():
        avant = c.execute("SELECT resolue_le FROM erreurs WHERE empreinte = %s FOR UPDATE", (empreinte,)).fetchone()
        r = c.execute(
            """INSERT INTO erreurs AS e (empreinte, source, genre, type, message, lieu, contexte, pile, nb, compte_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s)
               ON CONFLICT (empreinte) DO UPDATE SET
                   nb = e.nb + 1, derniere = now(), message = EXCLUDED.message, contexte = EXCLUDED.contexte,
                   pile = EXCLUDED.pile, compte_id = EXCLUDED.compte_id, genre = EXCLUDED.genre,
                   revenue = e.revenue OR e.resolue_le IS NOT NULL, resolue_le = NULL
               RETURNING nb, lieu, source,
                   alerte_le IS NULL OR alerte_le < now() - interval '24 hours' AS alerte_possible""",
            (empreinte, source, genre, type_, message, lieu, contexte, pile, compte_id)).fetchone()
        c.execute("INSERT INTO erreurs_fois (empreinte) VALUES (%s)", (empreinte,))
        fois = c.execute("SELECT count(*) AS n FROM erreurs_fois WHERE empreinte = %s AND le > now() - interval '1 hour'",
                         (empreinte,)).fetchone()["n"]
    return {**r, "fois_heure": fois, "revenue_maintenant": bool(avant and avant["resolue_le"])}


def erreur_alerte_envoyee(empreinte: str, revenue: bool = False) -> bool:
    """Réserve la notification : une par empreinte et par 24 h (même si site et worker notent en même temps),
    sauf `revenue` (elle était marquée résolue : on prévient de toute façon)."""
    with sans_compte(), connect() as c:
        return c.execute("UPDATE erreurs SET alerte_le = now() WHERE empreinte = %s "
                         "AND (%s OR alerte_le IS NULL OR alerte_le < now() - interval '24 hours') RETURNING 1",
                         (empreinte, revenue)).fetchone() is not None


def erreurs_liste(vue: str = "bugs", limite: int = 200) -> list[dict]:
    """vue : bugs (non résolus), pannes (services extérieurs, non résolues), resolues."""
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT e.*, (SELECT count(*) FROM erreurs_fois f WHERE f.empreinte = e.empreinte
                              AND f.le > now() - interval '24 hours') AS fois_24h, k.identifiant AS compte
               FROM erreurs e LEFT JOIN comptes k ON k.id = e.compte_id
               WHERE CASE %(vue)s WHEN 'resolues' THEN e.resolue_le IS NOT NULL
                                  WHEN 'pannes' THEN e.genre = 'panne' AND e.resolue_le IS NULL
                                  ELSE e.genre = 'bug' AND e.resolue_le IS NULL END
               ORDER BY e.derniere DESC LIMIT %(limite)s""", {"vue": vue, "limite": limite}).fetchall()


def erreurs_compter() -> dict:
    """{"bugs", "pannes", "resolues", "nouveaux"} ; nouveaux : bugs non résolus vus depuis la dernière visite."""
    with sans_compte(), connect() as c:
        vu = c.execute("SELECT valeur FROM etat WHERE cle = 'erreurs_vu'").fetchone()
        return c.execute(
            """SELECT count(*) FILTER (WHERE genre = 'bug' AND resolue_le IS NULL) AS bugs,
                      count(*) FILTER (WHERE genre = 'panne' AND resolue_le IS NULL) AS pannes,
                      count(*) FILTER (WHERE resolue_le IS NOT NULL) AS resolues,
                      count(*) FILTER (WHERE genre = 'bug' AND resolue_le IS NULL
                                       AND derniere > coalesce(%s::timestamptz, '-infinity')) AS nouveaux
               FROM erreurs""", (vu["valeur"] if vu else None,)).fetchone()


def erreur_resoudre(empreinte: str | None = None, genre: str = "bug") -> int:
    """« Résolue » : sort de la liste ; si elle revient, elle y retourne marquée « revenue ».
    Sans empreinte : toutes celles du genre (bug ou panne) pas encore résolues."""
    with sans_compte(), connect() as c:
        if empreinte is None:
            return c.execute("UPDATE erreurs SET resolue_le = now(), revenue = false "
                             "WHERE resolue_le IS NULL AND genre = %s", (genre,)).rowcount
        return c.execute("UPDATE erreurs SET resolue_le = now(), revenue = false WHERE empreinte = %s",
                         (empreinte,)).rowcount


def erreurs_effacer_resolues() -> int:
    with sans_compte(), connect() as c:
        return c.execute("DELETE FROM erreurs WHERE resolue_le IS NOT NULL").rowcount


# --- Points faibles par notion (points_faibles.py, migrations/0003) ----------------------------------------------

def reponses_quiz_noter(compte_id: int, revision_id: int, lignes: list[dict]):
    """Un passage de quiz, question par question : {question, juste, doc_id, matiere, notion}."""
    if not lignes:
        return
    with connect() as c, c.cursor() as cur:
        cur.executemany(
            """INSERT INTO reponses_quiz (compte_id, revision_id, question, juste, doc_id, matiere, notion)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            [(compte_id, revision_id, l["question"], l["juste"], l.get("doc_id"), l.get("matiere"), l.get("notion") or "")
             for l in lignes])


def points_faibles(compte_id: int, jours: int = 60, minimum: int = 3, limite: int = 8) -> list[dict]:
    """Notions où ce compte se trompe le plus (quiz et flashcards des `jours` derniers jours), la pire d'abord.
    Notion = premier tag du cours cité par la question ou la carte, sinon son titre, sinon le sujet de la révision.
    Au moins `minimum` réponses et une erreur : une seule question ratée n'est pas un point faible."""
    with connect() as c:
        return c.execute(
            """WITH reponses AS (
                   SELECT coalesce(r.matiere, q.matiere) AS matiere, q.doc_id, q.notion AS repli, q.juste
                     FROM reponses_quiz q LEFT JOIN revisions r ON r.id = q.revision_id   -- matière renommée depuis
                    WHERE q.compte_id = %(c)s AND q.le > now() - make_interval(days => %(j)s)
                   UNION ALL
                   SELECT r.matiere,
                          CASE WHEN r.reperes->>k.source ~ '^[0-9]+$' THEN (r.reperes->>k.source)::int END,
                          r.sujet, v.note >= 3
                     FROM revues_cartes v JOIN cartes k ON k.id = v.carte_id JOIN revisions r ON r.id = k.revision_id
                    WHERE r.compte_id = %(c)s AND v.le > now() - make_interval(days => %(j)s))
               SELECT x.matiere, coalesce(d.tags[1], nullif(d.titre, ''), d.nom, x.repli) AS notion,
                      coalesce(array_agg(DISTINCT x.doc_id) FILTER (WHERE x.doc_id > 0), '{}') AS doc_ids,
                      count(*) AS reponses, count(*) FILTER (WHERE NOT x.juste) AS ratees
                 FROM reponses x LEFT JOIN documents d ON d.id = x.doc_id AND x.doc_id > 0
                GROUP BY 1, 2
               HAVING count(*) >= %(m)s AND count(*) FILTER (WHERE NOT x.juste) > 0
                ORDER BY count(*) FILTER (WHERE NOT x.juste)::float / count(*) DESC,
                         count(*) FILTER (WHERE NOT x.juste) DESC, 2
                LIMIT %(l)s""", {"c": compte_id, "j": jours, "m": minimum, "l": limite}).fetchall()


def questions_ratees(compte_id: int, jours: int = 60, limite: int = 60) -> list[dict]:
    """Questions de quiz dont la DERNIÈRE réponse est fausse : {revision_id, question, doc_id}, la plus récente d'abord.
    Sans score, le quiz a été refait par l'IA depuis (maj_revision) : ses anciens numéros visent d'autres questions."""
    with connect() as c:
        return c.execute(
            """SELECT x.revision_id, x.question, x.doc_id FROM (
                   SELECT DISTINCT ON (q.revision_id, q.question) q.revision_id, q.question, q.doc_id, q.juste, q.le, q.id
                     FROM reponses_quiz q JOIN revisions r ON r.id = q.revision_id
                    WHERE q.compte_id = %s AND r.compte_id = q.compte_id AND q.le > now() - make_interval(days => %s)
                      AND r.genre = 'quiz' AND r.statut = 'pret' AND r.archive_le IS NULL AND r.score IS NOT NULL
                    ORDER BY q.revision_id, q.question, q.le DESC, q.id DESC) x
                WHERE NOT x.juste ORDER BY x.le DESC, x.revision_id, x.question LIMIT %s""",
            (compte_id, jours, limite)).fetchall()


# --- Incidents suivis en direct (incidents.py) : tables communes, toujours en propriétaire --------------------------

def articles_incidents(heures: int = 48, motif: str = ""):
    """Articles triés du compte en cours, des dernières heures, qui parlent peut-être d'une panne (`motif` : regex
    POSIX, insensible à la casse, sur titre, titre de l'IA, étiquette et résumé)."""
    with connect() as c:
        return c.execute(
            _q("""SELECT a.id, a.cle, a.lien, a.titre, a.titre_ia, a.pourquoi, a.evenement, a.alerte, a.score,
                         a.publie_le, coalesce(nullif(f.titre, ''), f.site) AS source
                  FROM articles a JOIN flux f ON f.id = a.flux_id
                  WHERE {compte} AND a.tri <> 'attente' AND a.publie_le > now() - make_interval(hours => %s)
                    AND concat_ws(' ', a.titre, a.titre_ia, a.evenement, a.pourquoi) ~* %s
                  ORDER BY a.publie_le""", compte=_du_compte()), (heures, motif)).fetchall()


def incident_rattacher(service: str, nom: str, cle: str, evenement: str | None, publie_le: dt.datetime,
                       rouvrir_apres: int = 6 * 3600) -> tuple[int, bool]:
    """Rattache un article à l'incident ouvert de ce service, ou en ouvre un. Un article publié avant la clôture
    d'un incident clos depuis moins de `rouvrir_apres` secondes (article en retard) va à cet incident.
    Renvoie (id, nouveau)."""
    with sans_compte(), connect() as c, c.transaction():   # le verrou tient jusqu'à la fin de la transaction
        c.execute("SELECT pg_advisory_xact_lock(hashtext('incident:' || %s))", (service,))
        r = c.execute(
            """SELECT id FROM incidents WHERE service = %(s)s
                 AND (statut <> 'clos' OR (clos_le > now() - make_interval(secs => %(r)s) AND %(p)s <= clos_le))
               ORDER BY statut = 'clos', id DESC LIMIT 1""", {"s": service, "r": rouvrir_apres, "p": publie_le}).fetchone()
        if r:
            c.execute("""UPDATE incidents SET
                           articles = CASE WHEN %(cle)s = ANY(articles) THEN articles ELSE articles || %(cle)s END,
                           evenements = CASE WHEN %(ev)s::text IS NULL OR %(ev)s = ANY(evenements) THEN evenements
                                             ELSE evenements || %(ev)s::text END,
                           debut = least(debut, %(p)s), dernier_article = greatest(dernier_article, %(p)s)
                         WHERE id = %(id)s""", {"cle": cle, "ev": evenement, "p": publie_le, "id": r["id"]})
            return r["id"], False
        i = c.execute("""INSERT INTO incidents (service, nom, debut, articles, evenements, dernier_article)
                         VALUES (%s, %s, %s, ARRAY[%s], %s, %s) RETURNING id""",
                      (service, nom, publie_le, cle, [evenement] if evenement else [], publie_le)).fetchone()["id"]
        return i, True


def incident_remplacer(ancien_id: int, nouveau_id: int | None):
    """Un suivi ouvert à tort (`ancien_id`) laisse la place au bon : ceux qui le suivaient suivent maintenant le nouveau,
    sa page y mène, et ses articles ne portent plus sa pastille. `nouveau_id` None : ce n'était pas une panne."""
    with sans_compte(), connect() as c, c.transaction():
        if nouveau_id:
            c.execute("""INSERT INTO incidents_suivis (incident_id, compte_id, depuis, notifie_le, vu)
                         SELECT i.id, s.compte_id, s.depuis, s.notifie_le, jsonb_array_length(i.journal)
                         FROM incidents_suivis s JOIN incidents i ON i.id = %s WHERE s.incident_id = %s
                         ON CONFLICT DO NOTHING""", (nouveau_id, ancien_id))
            c.execute("DELETE FROM incidents_suivis WHERE incident_id = %s", (ancien_id,))
        c.execute("UPDATE incidents SET articles = '{}', remplace_par = %s WHERE id = %s", (nouveau_id, ancien_id))


def incidents_ouverts():
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM incidents WHERE statut <> 'clos' ORDER BY debut").fetchall()


def incidents_a_relever(limite: int = 10):
    with sans_compte(), connect() as c:
        return c.execute("""SELECT i.*, EXISTS (SELECT 1 FROM incidents_suivis s WHERE s.incident_id = i.id) AS suivi
                            FROM incidents i WHERE statut <> 'clos' AND prochain_le <= now()
                            ORDER BY prochain_le LIMIT %s""", (limite,)).fetchall()


def incidents_relever_maintenant():
    with sans_compte(), connect() as c:
        c.execute("UPDATE incidents SET prochain_le = now() WHERE statut <> 'clos'")


def incident(incident_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM incidents WHERE id = %s", (incident_id,)).fetchone()


def incident_clos_avant(service: str, avant_id: int):
    """La dernière panne close de ce service avant celle-ci : {id, clos_le, officiel}, ou None."""
    with sans_compte(), connect() as c:
        return c.execute("SELECT id, clos_le, officiel FROM incidents WHERE service = %s AND id < %s AND statut = 'clos' "
                         "ORDER BY id DESC LIMIT 1", (service, avant_id)).fetchone()


_INCIDENT_COLONNES = {"statut", "retabli_le", "clos_le", "fin_raison", "pages", "pages_le", "officiel", "signalements",
                      "downdetector", "journal", "releve_le", "prochain_le", "fin_prevue"}


def incident_maj(incident_id: int, **champs):
    if not champs:
        return
    inconnues = set(champs) - _INCIDENT_COLONNES
    if inconnues:
        raise ValueError(f"colonnes inconnues : {inconnues}")
    valeurs = [Jsonb(v) if k in ("pages", "officiel", "signalements", "journal") and v is not None else v
               for k, v in champs.items()]
    with sans_compte(), connect() as c:
        c.execute(_q("UPDATE incidents SET {champs} WHERE id = %s", champs=_colonnes(champs)), (*valeurs, incident_id))


def incidents_des_cles(cles: list[str]) -> dict[str, dict]:
    """Pour chaque clé d'article, l'incident (le plus récent) qui en parle : {cle: {id, nom, statut, ...}}."""
    if not cles:
        return {}
    with sans_compte(), connect() as c:
        lignes = c.execute(
            """SELECT DISTINCT ON (k) k AS cle, i.id, i.nom, i.service, i.statut, i.debut, i.retabli_le, i.clos_le,
                      i.fin_raison, i.officiel, i.signalements, i.fin_prevue
               FROM incidents i, unnest(i.articles) k WHERE i.articles && %s::text[] AND k = ANY(%s::text[])
               ORDER BY k, i.id DESC""", (cles, cles)).fetchall()
    return {l["cle"]: l for l in lignes}


def articles_des_cles(cles: list[str]):
    """Articles du compte en cours parmi ces clés (son fil seulement), les plus récents d'abord."""
    if not cles:
        return []
    with connect() as c:
        return c.execute(
            _q("""SELECT a.id, a.cle, a.lien, a.titre, a.titre_ia, a.pourquoi, a.lu, a.media, a.publie_le, a.alerte,
                         coalesce(nullif(f.titre, ''), f.site) AS source
                  FROM articles a JOIN flux f ON f.id = a.flux_id WHERE {compte} AND a.cle = ANY(%s)
                  ORDER BY a.publie_le DESC LIMIT 40""", compte=_du_compte()), (cles,)).fetchall()


def cles_du_fil(cles: list[str]) -> set[str]:
    """Celles de ces clés qui sont dans le fil du compte en cours (toutes, contrairement à articles_des_cles)."""
    if not cles:
        return set()
    with connect() as c:
        return {l["cle"] for l in c.execute(_q("SELECT DISTINCT a.cle FROM articles a WHERE {compte} AND a.cle = ANY(%s)",
                                               compte=_du_compte()), (cles,)).fetchall()}


def articles_d_incident(cles: list[str]):
    """Tous les articles d'une panne, un par clé : le même article est dans le fil de plusieurs comptes, celui que l'IA a
    trié (étiquette, titre) d'abord. Pour le worker, tous comptes confondus."""
    if not cles:
        return []
    with sans_compte(), connect() as c:
        return c.execute(
            """SELECT DISTINCT ON (cle) cle, lien, titre, titre_ia, pourquoi, extrait, evenement, publie_le
               FROM articles WHERE cle = ANY(%s)
               ORDER BY cle, evenement IS NULL, titre_ia IS NULL, id""", (cles,)).fetchall()


def mot_courant(mot: str, jours: int = 30) -> bool:
    """Ce mot (en minuscules) est-il écrit ainsi, sans majuscule, dans au moins deux articles récents de tous les fils ?
    Un nom propre ne l'est jamais, sauf dans une adresse (« parcoursup.fr »), qui ne compte pas."""
    motif = r"(?<![\w./@#-])" + re.escape(mot) + r"(?![\w@/-]|\.\w)"
    with sans_compte(), connect() as c:
        return c.execute("""SELECT count(*) AS n FROM (
                                SELECT DISTINCT cle FROM articles WHERE publie_le > now() - make_interval(days => %s)
                                   AND (titre ~ %s OR extrait ~ %s) LIMIT 2) x""", (jours, motif, motif)).fetchone()["n"] >= 2


def incident_suivre(incident_id: int, compte_id: int, suivre: bool = True) -> bool:
    with sans_compte(), connect() as c:
        if not suivre:
            c.execute("DELETE FROM incidents_suivis WHERE incident_id = %s AND compte_id = %s", (incident_id, compte_id))
            return False
        c.execute("""INSERT INTO incidents_suivis (incident_id, compte_id, vu)
                     SELECT id, %s, jsonb_array_length(journal) FROM incidents WHERE id = %s
                     ON CONFLICT DO NOTHING""", (compte_id, incident_id))
        return True


def incident_suivi_par(incident_id: int, compte_id: int) -> bool:
    with sans_compte(), connect() as c:
        return c.execute("SELECT 1 FROM incidents_suivis WHERE incident_id = %s AND compte_id = %s",
                         (incident_id, compte_id)).fetchone() is not None


def incident_suiveurs(incident_id: int):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM incidents_suivis WHERE incident_id = %s ORDER BY compte_id",
                         (incident_id,)).fetchall()


def incident_suiveur_maj(incident_id: int, compte_id: int, vu: int, notifie: bool):
    with sans_compte(), connect() as c:
        c.execute("UPDATE incidents_suivis SET vu = %s, notifie_le = CASE WHEN %s THEN now() ELSE notifie_le END "
                  "WHERE incident_id = %s AND compte_id = %s", (vu, notifie, incident_id, compte_id))


def page_statut_connue(service: str):
    with sans_compte(), connect() as c:
        return c.execute("SELECT * FROM pages_statut WHERE service = %s", (service,)).fetchone()


def page_statut_noter(service: str, pages: list):
    with sans_compte(), connect() as c:
        c.execute("""INSERT INTO pages_statut (service, pages) VALUES (%s, %s)
                     ON CONFLICT (service) DO UPDATE SET pages = excluded.pages, cherche_le = now()""",
                  (service, Jsonb(pages)))


def incidents_nettoyer(jours: int = 90) -> int:
    """Worker, toutes les heures : les incidents clos depuis plus de `jours` jours partent."""
    with sans_compte(), connect() as c:
        return c.execute("DELETE FROM incidents WHERE statut = 'clos' AND clos_le < now() - make_interval(days => %s)",
                         (jours,)).rowcount


# --- Fiches des failles (cve.py) : table commune, hors règles de ligne --------------------

CVE_COLONNES = ("cvss", "severite", "vecteur", "vendeur", "produit", "nom", "description", "exploitee", "kev_le",
                "kev_echeance", "rancongiciel", "epss", "epss_centile", "publie_le", "rejetee", "fiche_le",
                "fiche_trouvee", "epss_le", "vu_le")


def cve_enregistrer(fiches: list[dict]):
    """Crée ou complète les fiches : seules les colonnes données changent (une fiche CVE.org ne retire pas
    l'entrée au catalogue KEV, et inversement)."""
    with connect() as c, _proprietaire(c):
        for f in fiches:
            cles = [k for k in CVE_COLONNES if k in f]
            if not cles:
                c.execute("INSERT INTO cve_infos (cve) VALUES (%s) ON CONFLICT DO NOTHING", (f["cve"],))
                continue
            c.execute(_q("INSERT INTO cve_infos (cve, {cols}) VALUES (%s, {places}) "
                         "ON CONFLICT (cve) DO UPDATE SET {maj}",
                         cols=sql.SQL(", ").join(sql.Identifier(k) for k in cles),
                         places=sql.SQL(", ").join(sql.Placeholder() for _ in cles),
                         # « kev » (catalogue de la CISA) n'est jamais rétrogradé par une fiche qui dit « active »
                         maj=_colonnes(cles, "{0} = EXCLUDED.{0}") if "exploitee" not in cles else sql.SQL(", ").join(
                             [_colonnes([k for k in cles if k != "exploitee"], "{0} = EXCLUDED.{0}")]
                             * bool(len(cles) > 1)
                             + [sql.SQL("exploitee = CASE WHEN cve_infos.exploitee = 'kev' THEN 'kev' "
                                        "ELSE EXCLUDED.exploitee END")])),
                      [f["cve"], *[f[k] for k in cles]])


def cve_kev_remplacer(entrees: list[dict]):
    """Catalogue KEV complet : chaque entrée marquée exploitée (ce que la fiche CVE.org ne sait pas encore)."""
    if not entrees:
        return
    with connect() as c, _proprietaire(c):
        c.cursor().executemany(
            """INSERT INTO cve_infos (cve, vendeur, produit, nom, description, exploitee, kev_le, kev_echeance, rancongiciel)
               VALUES (%(cve)s, %(vendeur)s, %(produit)s, %(nom)s, %(description)s, 'kev', %(kev_le)s, %(kev_echeance)s,
                       %(rancongiciel)s)
               ON CONFLICT (cve) DO UPDATE SET exploitee = 'kev', kev_le = EXCLUDED.kev_le,
                   kev_echeance = EXCLUDED.kev_echeance, rancongiciel = EXCLUDED.rancongiciel,
                   vendeur = coalesce(cve_infos.vendeur, EXCLUDED.vendeur),
                   produit = coalesce(cve_infos.produit, EXCLUDED.produit), nom = EXCLUDED.nom,
                   description = coalesce(cve_infos.description, EXCLUDED.description)""", entrees)


def cve_infos(cves: list[str]) -> dict[str, dict]:
    if not cves:
        return {}
    with connect() as c, _proprietaire(c):
        return {r["cve"]: r for r in c.execute("SELECT * FROM cve_infos WHERE cve = ANY(%s)", (list(cves),)).fetchall()}


def cve_vues(cves: list[str]):
    if cves:
        with connect() as c, _proprietaire(c):
            c.execute("""INSERT INTO cve_infos (cve, vu_le) SELECT unnest(%s::text[]), now()
                         ON CONFLICT (cve) DO UPDATE SET vu_le = now()""", (list(cves),))


def kev_recents(jours: int = 7) -> list[dict]:
    with connect() as c, _proprietaire(c):
        return c.execute("SELECT * FROM cve_infos WHERE kev_le >= (now() - make_interval(days => %s))::date "
                         "ORDER BY kev_le DESC", (jours,)).fetchall()


def textes_avec_cve(jours: int = 3) -> list[str]:
    """Titres et extraits des articles récents (de tous les comptes) qui citent une CVE."""
    with sans_compte(), connect() as c:
        return [r["t"] for r in c.execute(
            """SELECT concat_ws(' ', titre, titre_ia, pourquoi, extrait) AS t FROM articles
               WHERE publie_le > now() - make_interval(days => %s)
                 AND concat_ws(' ', titre, pourquoi, extrait) ~* 'CVE-[0-9]{4}-[0-9]'""", (jours,)).fetchall()]


def articles_avec_cve(jours: int = 7, limite: int = 600) -> list[dict]:
    """Articles du compte en cours (règles de ligne) des derniers jours qui citent une CVE."""
    with connect() as c:
        lignes = c.execute(
            _q("""SELECT a.id, a.cle, a.titre, a.titre_ia, a.pourquoi, a.extrait, a.lien, a.lu, a.alerte, a.publie_le,
                      a.score, coalesce(nullif(f.titre, ''), f.site) AS source
               FROM articles a JOIN flux f ON f.id = a.flux_id
               WHERE {compte} AND a.publie_le > now() - make_interval(days => %s)
                 AND concat_ws(' ', a.titre, a.pourquoi, a.extrait) ~* 'CVE-[0-9]{{4}}-[0-9]'
               ORDER BY a.publie_le DESC LIMIT %s""", compte=_du_compte()), (jours, limite)).fetchall()
    return [_editeur(l) for l in lignes]
