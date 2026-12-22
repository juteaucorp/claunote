"""Garde-fou (A3) : aucune requête SQL fabriquée avec du texte.

Une requête est soit un texte écrit tel quel dans le code, soit un gabarit composé avec psycopg.sql (db._q,
sql.SQL(...).format, sql.Identifier, sql.Literal). Interdit, partout dans claunote/ : f-string, concaténation,
`%` ou `.format`/`.replace` d'un texte, passés à execute() ou à sql.SQL()/db._q(). Une injection SQL contournerait
la séparation des comptes (row-level security) : on ferme la porte à la forme, pas seulement au cas par cas.
"""
import ast
import pathlib

import pytest

DOSSIER = pathlib.Path(__file__).resolve().parent.parent / "claunote"


def _fichiers():
    return sorted(DOSSIER.rglob("*.py"))   # pages/ compris


def _texte_fabrique(n: ast.AST) -> bool:
    """Texte construit à l'exécution : f-string, + avec un texte, % ou .format/.replace/.join d'un texte."""
    if isinstance(n, ast.JoinedStr):
        return True
    if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Mod)):
        return any(isinstance(x, (ast.JoinedStr, ast.Constant, ast.BinOp, ast.Call)) for x in (n.left, n.right)) \
            and not (_constant(n.left) and _constant(n.right))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("format", "replace", "join") \
            and isinstance(n.func.value, (ast.Constant, ast.JoinedStr)) and isinstance(getattr(n.func.value, "value", ""), str):
        return True
    if isinstance(n, ast.IfExp):
        return not _constant(n) and (_texte_fabrique(n.body) or _texte_fabrique(n.orelse))
    return False


def _constant(n: ast.AST) -> bool:
    """Texte connu à l'écriture du code : littéral, constante du module (MAJUSCULES), et leurs + ou choix (x if … else y)."""
    if isinstance(n, ast.Constant):
        return True
    if isinstance(n, ast.Name):
        return n.id.lstrip("_").isupper()
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        return _constant(n.left) and _constant(n.right)
    if isinstance(n, ast.IfExp):
        return _constant(n.body) and _constant(n.orelse)
    return False


def _parents(arbre):
    for n in ast.walk(arbre):
        for e in ast.iter_child_nodes(n):
            e.parent = n


def _fonction(n):
    while n is not None and not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        n = getattr(n, "parent", None)
    return n


def _appel_inconnu(n: ast.AST) -> bool:
    """execute(construire(x)) : ce que rend la fonction échappe au garde-fou. Permis : _q(…), sql.SQL(…) et leurs
    .format()/.join() (un texte y est déjà refusé), et un fichier du code lu tel quel."""
    if not isinstance(n, ast.Call):
        return False
    if isinstance(n.func, ast.Attribute):
        return n.func.attr not in ("format", "join", "SQL", "read_text")
    return getattr(n.func, "id", "") != "_q"


def _affectations(portee, nom: str):
    for n in ast.walk(portee):
        if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id == nom:
            if any(isinstance(v, (ast.Constant, ast.JoinedStr)) for v in _affectations_simples(portee, nom)):
                yield ast.BinOp(ast.Constant(""), n.op, n.value)   # texte += x : comme texte + x
    yield from _affectations_simples(portee, nom)


def _affectations_simples(portee, nom: str):
    for n in ast.walk(portee):
        if isinstance(n, ast.Assign):
            for cible in n.targets:
                noms = [cible] if isinstance(cible, ast.Name) else \
                    [e for e in getattr(cible, "elts", []) if isinstance(e, ast.Name)]
                for i, c in enumerate(noms):
                    if c.id == nom:
                        valeur = n.value
                        if isinstance(cible, ast.Tuple) and isinstance(valeur, ast.Tuple) and len(valeur.elts) == len(noms):
                            valeur = valeur.elts[i]
                        yield valeur


def _fautes(chemin: pathlib.Path) -> list[str]:
    arbre = ast.parse(chemin.read_text())
    _parents(arbre)
    fautes = []
    for n in ast.walk(arbre):
        if not isinstance(n, ast.Call) or not n.args:
            continue
        f, a = n.func, n.args[0]
        lieu = f"{chemin.name}:{n.lineno}"
        nom_f = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if nom_f in ("execute", "executemany"):
            if _texte_fabrique(a) or _appel_inconnu(a):
                fautes.append(f"{lieu} execute() reçoit un texte fabriqué")
            elif isinstance(a, ast.Name) and not _constant(a):
                if any(_texte_fabrique(v) for v in _affectations(_fonction(n), a.id)):
                    fautes.append(f"{lieu} execute({a.id}) : {a.id} est un texte fabriqué")
        elif nom_f in ("_q",) or (isinstance(f, ast.Attribute) and f.attr == "SQL"
                                  and getattr(f.value, "id", "") == "sql"):
            if _texte_fabrique(a):
                fautes.append(f"{lieu} {nom_f}() reçoit un texte fabriqué")
            elif isinstance(a, ast.Name) and not a.id.isupper() and not a.id.lstrip("_").isupper():
                for v in _affectations(_fonction(n), a.id):
                    if _texte_fabrique(v):
                        fautes.append(f"{lieu} {nom_f}({a.id}) : {a.id} est un texte fabriqué")
    return fautes


@pytest.mark.parametrize("chemin", _fichiers(), ids=lambda p: p.name)
def test_aucune_requete_fabriquee(chemin):
    assert _fautes(chemin) == []


def test_le_garde_fou_voit_les_formes_interdites(tmp_path):
    p = tmp_path / "mauvais.py"
    p.write_text('''
def a(c, x):
    c.execute(f"SELECT * FROM t WHERE nom = '{x}'")
def b(c, x):
    c.execute("SELECT * FROM t WHERE " + x)
def d(c, x):
    requete = "DELETE FROM t WHERE id = {}".format(x)
    c.execute(requete)
def e(c, x):
    c.execute(_q(f"SELECT {x}"))
def f(c, x):
    c.execute(sql.SQL("SELECT * FROM t WHERE %s" % x))
def g(c, x):
    requete = "SELECT * FROM t WHERE nom = "
    requete += x
    c.execute(requete)
def h(c, x):
    c.execute(construire(x))
def bon(c, x):
    c.execute(_q("SELECT * FROM {t} WHERE id = %s", t=sql.Identifier(x)), (1,))
    c.execute("SELECT 1")
''')
    lignes = sorted(int(f.split(" ", 1)[0].removeprefix("mauvais.py:")) for f in _fautes(p))
    assert lignes == [3, 5, 8, 10, 12, 16, 18]


def test_chaque_morceau_du_gabarit_est_fourni():
    """Un gabarit _q("… {x} …", x=…) : chaque {champ} a son morceau, et aucun morceau en trop. Sans ce test, un
    « {} » oublié (tableau PostgreSQL '{}', JSON) ne casserait la requête qu'à l'exécution, dans un cas jamais testé."""
    import string
    fautes = []
    for chemin in _fichiers():
        for n in ast.walk(ast.parse(chemin.read_text())):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_q" and n.args and _constant(n.args[0]) \
                    and not any(k.arg is None for k in n.keywords):
                gabarit = ast.literal_eval(n.args[0]) if isinstance(n.args[0], ast.Constant) else None
                if gabarit is None:
                    continue
                champs = {f for _, f, _, _ in string.Formatter().parse(gabarit) if f is not None}
                fournis = {k.arg for k in n.keywords}
                if champs != fournis:
                    fautes.append(f"{chemin.name}:{n.lineno} champs {sorted(champs)} ≠ morceaux {sorted(fournis)}")
    assert fautes == []
