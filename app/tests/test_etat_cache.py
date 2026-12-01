"""Cache de 2 s des réglages (table etat) : une relecture partie pendant une écriture ne doit pas garder l'ancienne
valeur. Bug vu par Anto : choisir le style Vigie et enregistrer remettait la page en Claunote (requêtes en parallèle
du site : rafraîchissement, logo, alertes)."""
import contextlib

from claunote import db

_FRAIS = db.etat_frais   # la vraie (conftest la remplace par etat_valeur pour les autres tests)


class FausseBase:
    def __init__(self, monkeypatch):
        self.table = {"apparence:1": '{"style": "claunote"}'}
        self.pendant_lecture = None   # écriture d'une autre requête, glissée au milieu d'une relecture
        monkeypatch.setattr(db, "connect", self.connect)
        monkeypatch.setattr(db, "etat_frais", _FRAIS)
        monkeypatch.setattr(db, "_etat", {"le": float("-inf"), "valeurs": {}, "version": 0})

    @contextlib.contextmanager
    def connect(self):
        yield self

    def execute(self, sql, params=()):
        base = self

        class R:
            def __init__(self, lignes): self.lignes = lignes
            def fetchall(self): return self.lignes
            def fetchone(self): return self.lignes[0] if self.lignes else None

        if sql.startswith("SELECT cle, valeur FROM etat"):
            lignes = [{"cle": k, "valeur": v} for k, v in base.table.items()]   # photo d'avant l'écriture
            if base.pendant_lecture:
                ecrire, base.pendant_lecture = base.pendant_lecture, None
                ecrire()
            return R(lignes)
        if sql.startswith("SELECT valeur FROM etat"):
            v = base.table.get(params[0])
            return R([{"valeur": v}] if v is not None else [])
        if sql.startswith("INSERT INTO etat"):
            base.table[params[0]] = params[1]
            return R([])
        raise AssertionError(sql)


def test_relecture_pendant_une_ecriture_pas_gardee(monkeypatch):
    base = FausseBase(monkeypatch)
    base.pendant_lecture = lambda: db.etat_ecrire("apparence:1", '{"style": "vigie"}')
    db.etat_valeur("apparence:1")   # cette relecture a vu l'ancienne valeur : elle ne doit pas rester en cache
    assert db.etat_valeur("apparence:1") == '{"style": "vigie"}'


def test_cache_garde_sans_ecriture(monkeypatch):
    base = FausseBase(monkeypatch)
    assert db.etat_valeur("apparence:1") == '{"style": "claunote"}'
    base.table["apparence:1"] = "changé par un autre processus"
    assert db.etat_valeur("apparence:1") == '{"style": "claunote"}'   # 2 s de cache : une seule requête par page


def test_ecriture_de_ce_processus_relue_aussitot(monkeypatch):
    FausseBase(monkeypatch)
    db.etat_valeur("apparence:1")
    db.etat_ecrire("apparence:1", '{"style": "vigie"}')
    assert db.etat_valeur("apparence:1") == '{"style": "vigie"}'


def test_enregistrer_vigie_lit_la_base_a_l_instant(monkeypatch):
    """Lire-modifier-écrire : le cache (peut-être vieux de 2 s) ne doit pas effacer le Vigie débloqué entre-temps."""
    from claunote import apparence
    base = FausseBase(monkeypatch)
    base.table["apparence:1"] = '{"style": "claunote", "vigie": false}'
    db.etat_valeur("apparence:1")                                       # cache : pas encore débloqué
    base.table["apparence:1"] = '{"style": "claunote", "vigie": true}'   # débloqué par une autre requête
    p = apparence.enregistrer({"id": 1}, "auto", "vigie")
    assert p["style"] == "vigie" and p["theme"] == "sombre"
