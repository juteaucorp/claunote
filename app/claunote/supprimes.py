"""« Récemment supprimés » : supprimer une note, une fiche, une flashcard, une campagne ou une conversation la met de côté 30 jours.

Juste après, le message « Note supprimée · Annuler » la remet en un toucher ; ensuite, Réglages › Mes données › Récemment supprimés
la montre jusqu'à 30 jours (comme l'album du même nom sur iPhone). Rien n'est perdu sur une fausse manip.

Comment : avant de supprimer, la base donne la ligne ET tout ce qui partirait avec elle (lignes liées en ON DELETE
CASCADE, trouvées dans le catalogue de PostgreSQL, donc rien à tenir à jour quand une table s'ajoute : cartes d'une
fiche, messages d'une conversation, versions d'une note, pièces jointes…). Le tout est gardé en JSON et remis tel quel,
avec les mêmes identifiants, à la restauration. Les références remises à vide (ON DELETE SET NULL, ex. une fiche
dont on supprime la campagne mais qu'on garde) sont notées pour être reposées.
Les fichiers kDrive de ces lignes (notes .md, pièces jointes rangées sur kDrive) ne partent pas à la corbeille kDrive
avant la fin des 30 jours : la ligne restaurée retrouve son fichier.
"""
import datetime as dt

from psycopg import errors, sql
from psycopg.types.json import Jsonb

from claunote import db

GARDE_JOURS = 30
GENRES = {"note": "Note", "revision": "Fiche", "campagne": "Campagne", "conversation": "Conversation",
          "carte": "Flashcard", "saisie": "Échéance"}
# Ce qu'on peut retrouver après restauration (lien du message « Restaurée »)
LIENS = {"note": "/notes/{id}", "revision": "/revision/{id}", "campagne": "/campagne/{id}",
         "conversation": "/demander/{id}", "carte": "/cartes/{id}/voir",
         "saisie": "/agenda"}
TABLES = {"note": "notes", "revision": "revisions", "campagne": "campagnes", "conversation": "conversations",
          "carte": "cartes", "saisie": "pronote_evenements"}
# Références qu'une ligne remise peut perdre sans perdre son sens (ON DELETE SET NULL pendant sa mise de côté)
LIENS_FACULTATIFS = {"pronote_evenements": ("revision_id",)}


def _cles_etrangeres(c, table: str) -> list[dict]:
    """Les tables qui pointent vers `table` : (enfant, mode de suppression, colonnes de l'enfant, colonnes visées)."""
    return c.execute("""
        SELECT con.conrelid::regclass::text AS enfant, con.confdeltype AS mode,
               (SELECT array_agg(a.attname::text ORDER BY k.n) FROM unnest(con.conkey) WITH ORDINALITY k(num, n)
                  JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num) AS colonnes,
               (SELECT array_agg(a.attname::text ORDER BY k.n) FROM unnest(con.confkey) WITH ORDINALITY k(num, n)
                  JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num) AS visees
        FROM pg_constraint con
        WHERE con.contype = 'f' AND con.confrelid = %s::regclass AND con.confdeltype IN ('c', 'n')
        ORDER BY 1, 3""", (table,)).fetchall()


def _cle_primaire(c, table: str) -> list[str]:
    return [r["attname"] for r in c.execute("""
        SELECT a.attname::text AS attname FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY a.attnum""", (table,)).fetchall()]


def _colonnes(c, table: str) -> list[str]:
    """Colonnes qu'on peut réécrire (pas les colonnes calculées par la base)."""
    return [r["attname"] for r in c.execute("""
        SELECT attname::text AS attname FROM pg_attribute
        WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND attgenerated = ''
        ORDER BY attnum""", (table,)).fetchall()]


def _photographier(c, table: str, filtre: dict, lignes: list, liens: list, vues: set, compte: int | None = None):
    """Ajoute à `lignes` les lignes de `table` qui vérifient `filtre`, puis ce qui partirait avec elles. `compte` : le
    propriétaire de l'élément ; les lignes d'un autre compte (réponses de l'admin à ce quiz en « Tout voir ») ne sont
    pas gardées, le propriétaire n'a ni à les lire ni à les remettre."""
    cles = list(filtre)
    requete = sql.SQL("SELECT to_jsonb(t.*) AS ligne FROM {} t WHERE ({}) = ({})").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, cles)),
        sql.SQL(", ").join(sql.Placeholder() * len(cles)))
    trouvees = [r["ligne"] for r in c.execute(requete, [filtre[k] for k in cles]).fetchall()]
    if not trouvees:
        return
    pk = _cle_primaire(c, table)
    fks = _cles_etrangeres(c, table)
    for ligne in trouvees:
        if compte is not None and ligne.get("compte_id") not in (None, compte):
            continue
        repere = (table, tuple(ligne.get(k) for k in pk) if pk else repr(sorted(ligne.items())))
        if repere in vues:
            continue
        vues.add(repere)
        lignes.append({"table": table, "ligne": ligne})
        for fk in fks:
            valeurs = [ligne.get(v) for v in fk["visees"]]
            if any(v is None for v in valeurs):
                continue
            sous_filtre = dict(zip(fk["colonnes"], valeurs))
            if fk["mode"] == "c":
                _photographier(c, fk["enfant"], sous_filtre, lignes, liens, vues, compte or ligne.get("compte_id"))
            else:   # ON DELETE SET NULL : on note quelles lignes reprendront la référence
                pk_enfant = _cle_primaire(c, fk["enfant"])
                if not pk_enfant:
                    continue
                requete = sql.SQL("SELECT {} FROM {} WHERE ({}) = ({})").format(
                    sql.SQL(", ").join(map(sql.Identifier, pk_enfant)), sql.Identifier(fk["enfant"]),
                    sql.SQL(", ").join(map(sql.Identifier, fk["colonnes"])),
                    sql.SQL(", ").join(sql.Placeholder() * len(valeurs)))
                for r in c.execute(requete, valeurs).fetchall():
                    liens.append({"table": fk["enfant"], "pk": dict(r), "valeurs": sous_filtre})


def mettre_de_cote(genre: str, titre: str, ids: list[tuple[str, int | str]]) -> int:
    """Garde puis supprime, dans l'ordre donné, les lignes (table, id) : l'élément et, pour une campagne, ses fiches.
    Le tout dans une seule transaction : soit c'est gardé ET supprimé, soit rien ne change. Rend l'id à restaurer."""
    # Au nom du compte : ce qu'il ne voit pas, il ne le supprime pas
    with db.connect() as c:
        for table, i in ids:
            if not c.execute(sql.SQL("SELECT 1 FROM {} WHERE id = %s").format(sql.Identifier(table)), (i,)).fetchone():
                raise LookupError("rien à supprimer")
    # La photo, elle, prend tout ce qui partira avec (aussi les lignes qu'un compte ne lit pas lui-même : duels,
    # versions de note…), sinon la restauration les perdrait. Elle n'est jamais montrée telle quelle.
    with db.sans_compte(), db.connect() as c:
        lignes, liens, vues = [], [], set()
        for table, i in ids:
            _photographier(c, table, {"id": i}, lignes, liens, vues)
    with db.connect() as c, c.transaction():
        if not lignes:
            raise LookupError("rien à supprimer")
        # Les liens vers des lignes qui partent aussi n'ont rien à reposer (la ligne revient avec sa valeur)
        parties = {(x["table"], x["ligne"].get("id")) for x in lignes}
        liens = [l for l in liens if (l["table"], l["pk"].get("id")) not in parties]
        kdrive = sorted({int(x["ligne"]["kdrive_id"]) for x in lignes
                         if x["table"] in ("notes", "pieces_jointes") and x["ligne"].get("kdrive_id")})
        compte = lignes[0]["ligne"].get("compte_id")
        sid = c.execute(
            "INSERT INTO supprimes (compte_id, genre, titre, lignes, liens, kdrive) "
            "VALUES (coalesce(%s, claunote_compte(), 1), %s, %s, %s, %s, %s) RETURNING id",
            (compte, genre, (titre or "").strip()[:200], Jsonb(lignes), Jsonb(liens), kdrive)).fetchone()["id"]
        for table, i in ids:
            c.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(sql.Identifier(table)), (i,))
        if kdrive:   # posés par le déclencheur de suppression : retenus jusqu'à la fin de la garde
            c.execute("UPDATE kdrive_corbeille SET le = now() + make_interval(days => %s) WHERE kdrive_id = ANY(%s)",
                      (GARDE_JOURS, kdrive))
        return sid


class RestaurationImpossible(Exception):
    pass


def _tables_permises(c, genre: str) -> set[str]:
    """Les seules tables qu'une restauration de ce genre peut remplir : la table de l'élément et celles qui partent
    avec lui (même parcours du catalogue qu'à la suppression)."""
    a_voir = [TABLES[genre]] + (["revisions"] if genre == "campagne" else [])
    permises = set()
    while a_voir:
        t = a_voir.pop()
        if t in permises:
            continue
        permises.add(t)
        a_voir += [fk["enfant"] for fk in _cles_etrangeres(c, t) if fk["mode"] == "c"]
    return permises


def restaurer(sid: int) -> str:
    """Remet tout comme avant la suppression ; rend l'adresse de l'élément retrouvé.

    L'élément est d'abord lu au nom du compte (la base ne montre que les siens), puis remis sans les limites du compte :
    certaines lignes (versions d'une note) ne peuvent pas être écrites par un compte, exprès (historique infalsifiable).
    D'où les vérifications : seulement les tables de ce genre d'élément, seulement des lignes de ce compte."""
    if db.en_lecture_seule():   # « Voir en tant que » : on regarde, on ne remet rien
        raise RestaurationImpossible("lecture seule")
    with db.connect() as c:
        a_moi = c.execute("SELECT id FROM supprimes WHERE id = %s", (sid,)).fetchone()
    if a_moi is None:
        raise LookupError("déjà restauré ou plus gardé")
    with db.sans_compte(), db.connect() as c, c.transaction():
        s = c.execute("SELECT * FROM supprimes WHERE id = %s FOR UPDATE", (sid,)).fetchone()
        if s is None or s["genre"] not in TABLES:
            raise LookupError("déjà restauré ou plus gardé")
        permises = _tables_permises(c, s["genre"])
        restantes = [x for x in s["lignes"] if x["ligne"].get("compte_id", s["compte_id"]) == s["compte_id"]]
        # Une ligne d'un autre compte (gardée avant décembre 2026) est laissée de côté ; l'élément lui-même, jamais
        if restantes[:1] != s["lignes"][:1] or any(x["table"] not in permises for x in restantes):
            raise RestaurationImpossible("contenu inattendu")
        colonnes = {}
        # Les lignes se remettent parent d'abord ; une ligne qui pointe vers une autre pas encore remise (pièce
        # jointe d'une fiche ET de sa campagne…) attend le tour suivant
        while restantes:
            echecs = []
            for x in restantes:
                table = x["table"]
                if table not in colonnes:
                    colonnes[table] = _colonnes(c, table)
                cols = [k for k in colonnes[table] if k in x["ligne"]]
                requete = sql.SQL("INSERT INTO {t} ({c}) OVERRIDING SYSTEM VALUE SELECT {c} FROM "
                                  "jsonb_populate_record(NULL::{t}, %s) ON CONFLICT DO NOTHING").format(
                    t=sql.Identifier(table), c=sql.SQL(", ").join(map(sql.Identifier, cols)))
                try:
                    with c.transaction():
                        c.execute(requete, (Jsonb(x["ligne"]),))
                except errors.ForeignKeyViolation as e:
                    echecs.append((x, e))
            if len(echecs) == len(restantes) and any(x["ligne"].get(k) for x, _ in echecs for k in LIENS_FACULTATIFS.get(x["table"], ())):
                for x, _ in echecs:   # sa fiche a été supprimée entre-temps : l'échéance revient sans elle
                    x["ligne"] |= dict.fromkeys(LIENS_FACULTATIFS.get(x["table"], ()))
            elif len(echecs) == len(restantes):
                raise RestaurationImpossible(
                    "ce à quoi il était relié n'existe plus" if echecs else "rien à remettre")
            restantes = [x for x, _ in echecs]
        for lien in s["liens"]:
            pk = lien["pk"]
            requete = sql.SQL("UPDATE {} SET ({}) = ROW({}) WHERE ({}) = ({}) AND ({}) IS NULL").format(
                sql.Identifier(lien["table"]),
                sql.SQL(", ").join(map(sql.Identifier, lien["valeurs"])),
                sql.SQL(", ").join(sql.Placeholder() * len(lien["valeurs"])),
                sql.SQL(", ").join(map(sql.Identifier, pk)), sql.SQL(", ").join(sql.Placeholder() * len(pk)),
                sql.SQL(", ").join(map(sql.Identifier, lien["valeurs"])))   # reliée à autre chose depuis : on n'y touche pas
            try:
                with c.transaction():
                    c.execute(requete, [*lien["valeurs"].values(), *pk.values()])
            except errors.ForeignKeyViolation:
                pass   # la ligne liée a disparu entre-temps : rien à reposer
        if s["kdrive"]:
            c.execute("DELETE FROM kdrive_corbeille WHERE kdrive_id = ANY(%s)", (s["kdrive"],))
        c.execute("DELETE FROM supprimes WHERE id = %s", (sid,))
        ligne = s["lignes"][0]["ligne"]
    if s["genre"] == "carte":   # le paquet la montre de nouveau à la recherche et hors ligne
        db.recopier_cartes(ligne["revision_id"])
    return LIENS.get(s["genre"], "/").format(id=ligne.get("id"))


def effacer(sid: int) -> bool:
    """Supprimer pour de bon : ses fichiers kDrive partent tout de suite à la corbeille kDrive."""
    with db.connect() as c, c.transaction():
        s = c.execute("DELETE FROM supprimes WHERE id = %s RETURNING kdrive", (sid,)).fetchone()
        if s is None:
            return False
        if s["kdrive"]:
            c.execute("UPDATE kdrive_corbeille SET le = now() WHERE kdrive_id = ANY(%s)", (s["kdrive"],))
        return True


def liste() -> list[dict]:
    """Les éléments gardés du compte, les plus récents d'abord, avec le nombre de jours qu'il leur reste."""
    with db.connect() as c:
        lignes = c.execute(
            "SELECT id, genre, titre, le, jsonb_array_length(lignes) AS nb FROM supprimes ORDER BY le DESC, id DESC"
        ).fetchall()
    maintenant = dt.datetime.now(dt.timezone.utc)
    for x in lignes:
        x["jours_restants"] = max(0, GARDE_JOURS - (maintenant - x["le"]).days)
        x["genre_affiche"] = GENRES.get(x["genre"], x["genre"].capitalize())
    return lignes


def nombre() -> int:
    with db.connect() as c:
        return c.execute("SELECT count(*) AS n FROM supprimes").fetchone()["n"]


def purger() -> int:
    """Worker : ce qui est gardé depuis plus de 30 jours part pour de bon (ses fichiers kDrive sont déjà dus)."""
    with db.connect() as c:
        return c.execute("DELETE FROM supprimes WHERE le < now() - make_interval(days => %s)",
                         (GARDE_JOURS,)).rowcount
