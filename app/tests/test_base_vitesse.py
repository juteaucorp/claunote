"""Vitesse, sur une vraie base (CLAUNOTE_TEST_DB) : les pastilles du menu lues ensemble disent la même chose que lues une
à une, pour chaque compte, et une action se voit dès la page suivante."""
import re

import pytest

from claunote import db
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def _une_a_une(k: int, nouvelles: int | None) -> dict:
    return {"cartes": db.nb_cartes_a_revoir(nouvelles_max=nouvelles), "cours": db.nb_documents(),
            "verifier": db.nb_a_verifier(), "imports": db.nb_import_a_confirmer(), "plusieurs": db.plusieurs_comptes(),
            "generations": db.generations(k), "alertes": db.alertes_a_montrer(),
            "duels": db.nb_duels_a_jouer(k), "securite": db.securite_nb_alertes_depuis(None), "demandes": db.nb_demandes_ia()}


def _semer_des_ecarts():
    """De quoi rendre chaque compteur différent d'un compte à l'autre, et non nul (la démonstration a déjà des alertes)."""
    with db.connect() as c:
        c.execute("UPDATE documents SET statut = 'a_verifier' WHERE id IN (SELECT id FROM documents WHERE compte_id = 1 ORDER BY id LIMIT 3)")
        c.execute("UPDATE documents SET statut = 'erreur' WHERE id IN (SELECT id FROM documents WHERE compte_id = 2 ORDER BY id LIMIT 1)")
        c.execute("UPDATE revisions SET statut = 'en_attente' WHERE id IN (SELECT id FROM revisions WHERE compte_id = 1 ORDER BY id LIMIT 2)")
        c.execute("UPDATE revisions SET statut = 'en_attente', validation = 'attente' WHERE id IN "
                  "(SELECT id FROM revisions WHERE compte_id = 2 ORDER BY id LIMIT 1)")
        c.execute("UPDATE articles SET alerte = true, alerte_vue = false, lu = false, publie_le = now() WHERE id IN "
                  "(SELECT id FROM articles WHERE compte_id = 1 ORDER BY id LIMIT 2)")
        c.execute("INSERT INTO securite (type, gravite, detail) VALUES ('test', 'alerte', 'x')")


@pytest.mark.parametrize("nouvelles", [None, 0, 1, 20])
@pytest.mark.parametrize("tout_voir", [False, True])
def test_pastilles_ensemble_comme_une_a_une(demo, nouvelles, tout_voir):  # noqa: F811
    _semer_des_ecarts()
    with db.connect() as c:
        alertes = c.execute("SELECT count(*) AS n FROM articles WHERE compte_id = 1 AND alerte AND NOT alerte_vue AND NOT lu "
                            "AND publie_le > now() - interval '48 hours'").fetchone()["n"]
    assert alertes >= 2
    vues = []
    for k in demo.values():
        with db.pour_compte(k, tout_voir):
            attendu = _une_a_une(k, nouvelles)
            with db.memoire_requete():
                db.precharger_pastilles(k, nouvelles, True, None)
                posees = {c[0] for c in db._memoire.get() if c}
                assert _une_a_une(k, nouvelles) == attendu
            assert {"nb_cartes_a_revoir", "nb_documents", "nb_a_verifier", "nb_demandes_ia", "generations"} <= posees
            vues.append(attendu)
            with db.partages():   # pages « Partagés » : le contexte change les compteurs, ensemble comme un par un
                attendu = _une_a_une(k, nouvelles)
                with db.memoire_requete():
                    db.precharger_pastilles(k, nouvelles, True, None)
                    assert _une_a_une(k, nouvelles) == attendu
    assert vues[0]["verifier"] >= 3 and vues[1]["verifier"] not in (0, vues[0]["verifier"]) and vues[0]["generations"]["actives"]
    assert len(vues[0]["alertes"]) == (0 if tout_voir else alertes) and vues[0]["demandes"] and vues[0]["securite"]


def test_invite_ne_lit_pas_les_compteurs_de_l_admin(demo):  # noqa: F811
    with db.pour_compte(demo["camille"]), db.memoire_requete():
        db.precharger_pastilles(demo["camille"], 20)
        assert not {"nb_demandes_ia", "securite_nb_alertes_depuis"} & {c[0] for c in db._memoire.get() if c}


def test_memoire_videe_par_une_ecriture(demo):  # noqa: F811
    with db.pour_compte(1), db.memoire_requete():
        db.precharger_pastilles(1, None)
        avant = db.nb_a_verifier()
        with db.connect() as c:
            c.execute("UPDATE documents SET statut = 'a_verifier' WHERE id = (SELECT min(id) FROM documents WHERE statut = 'classe')")
        assert db.nb_a_verifier() == avant + 1


def test_controles_pris_dans_une_lecture_plus_large(demo):  # noqa: F811
    with db.pour_compte(1):
        appels = [(g, j, f) for g in ("evaluation", "devoir", None) for j in (60, 7, 1) for f in (True, False)]
        attendu = [db.evenements_a_venir(g, j, a_faire=f) for g, j, f in appels]
        assert any(attendu)
        for ordre in (appels, appels[::-1]):
            with db.memoire_requete():
                for g, j, f in ordre:
                    lu = db.evenements_a_venir(g, j, a_faire=f)
                    assert lu == attendu[appels.index((g, j, f))], (g, j, f)
                    for e in lu:
                        e["matiere"] = "changée par une page"   # ne doit pas passer à la suivante


def _pastille_ranger(page: str) -> str:
    return re.search(r'href="/a-verifier">.*?</a>', page, re.S).group(0)


def test_une_action_se_voit_des_la_page_suivante(demo):  # noqa: F811
    """Aucun compteur gardé d'une page à l'autre : la pastille suit tout de suite, et seulement chez le bon compte."""
    with parcours.client("admin") as c:
        avant = c.get("/recherche").text
        with db.connect() as b:
            b.execute("UPDATE documents SET statut = 'a_verifier' WHERE id IN (SELECT id FROM documents "
                      "WHERE compte_id = 1 AND statut = 'classe' ORDER BY id LIMIT 7)")
        apres = c.get("/recherche").text
        with db.pour_compte(1):
            n = db.nb_a_verifier()
        assert _pastille_ranger(apres) != _pastille_ranger(avant) and f">{n}<" in _pastille_ranger(apres)


def test_total_de_l_historique(demo):  # noqa: F811
    """Le total n'est plus compté quand la dernière page le donne : mêmes chiffres à toutes les pages."""
    with db.pour_compte(1):
        tout, total = db.historique(limite=1000)
        assert len(tout) == total > 3
        for limite in (2, 3, total, total + 1):
            for decalage in range(0, total + 2 * limite, limite):
                lignes, n = db.historique(limite=limite, decalage=decalage)
                assert n == total and lignes == tout[decalage:decalage + limite], (limite, decalage)
        assert db.historique(matiere="aucune de ce nom") == ([], 0)


def test_demandes_d_arret_lues_a_l_instant(demo):  # noqa: F811
    assert "analyses_pause" not in db.demandes_analyses()
    db.etat_valeur("analyses_pause")   # le cache de 2 s de l'état ne retarde pas l'arrêt
    db.etat_ecrire("analyses_pause", "oui")
    db.etat_ecrire("analyses_arreter", "oui")
    assert db.demandes_analyses() == {"analyses_pause": "oui", "analyses_arreter": "oui"}
    assert db.etat_consommer("analyses_arreter") and "analyses_arreter" not in db.demandes_analyses()


def test_passages_a_vectoriser_deduits(demo):  # noqa: F811
    with db.connect() as c:
        r = c.execute("SELECT count(*) AS n, count(vecteur) AS v FROM passages").fetchone()
    b = db.bilan_index()
    assert b["passages"] == r["n"] and b["vecteurs"] == (r["v"] if db.vecteurs_possibles() else None)


def test_reviser_compte_comme_avant(demo):  # noqa: F811
    """Filtres, compteurs et total de Réviser, tirés d'une seule lecture, égaux au calcul direct."""
    with db.pour_compte(1):
        with db.connect() as c:
            genres = {r["genre"]: r["n"] for r in c.execute(
                "SELECT genre, count(*) AS n FROM revisions WHERE archive_le IS NULL GROUP BY genre").fetchall()}
            matieres = [r["matiere"] for r in c.execute(
                "SELECT DISTINCT matiere FROM revisions WHERE matiere IS NOT NULL ORDER BY matiere").fetchall()]
        k = db.compte_revisions()
        assert k["genres"] == genres and k["total"] == sum(genres.values()) and db.matieres_revisions() == matieres
        premiers, total = db.historique(limite=3)
        assert total == k["total"] and len(premiers) == 3 and "total_" not in premiers[0]
        assert db.historique(limite=3, decalage=total + 5) == ([], total)


def test_evenements_a_la_meme_heure_toujours_dans_le_meme_ordre(demo):  # noqa: F811
    with db.pour_compte(1):
        evs = [(e["le"], e["matiere"], e["id"]) for e in db._evenements_lus(None, 60)]
        with db.connect() as c:
            c.execute("SET enable_seqscan = off")
        autre = [(e["le"], e["matiere"], e["id"]) for e in db._evenements_lus(None, 60)]
        with db.connect() as c:
            c.execute("RESET enable_seqscan")
    assert evs and evs == autre


def test_nom_de_matiere_demesure(demo):  # noqa: F811
    """L'index des cours (0010) refuse un nom de plusieurs Ko : le classement à la main le coupe au lieu d'échouer, et une
    base qui en contiendrait déjà un démarre quand même, sans cet index."""
    import random
    long = "".join(random.Random(1).choices("abcdefghijklmnopqrstuvwxyz0123456789", k=6000))
    with db.connect() as b:
        d = b.execute("SELECT id, niveau, type FROM documents WHERE compte_id = 1 AND statut = 'classe' ORDER BY id LIMIT 1").fetchone()
        b.execute("UPDATE documents SET tags_le = now() WHERE id = %s", (d["id"],))   # hors de l'index des cours sans tags
    with parcours.client("admin") as c:
        r = c.post(f"/doc/{d['id']}/classer", data={"niveau": d["niveau"], "matiere": long, "type": d["type"]},
                   headers={"origin": "http://localhost"})
        assert r.status_code == 303
    assert db.document(d["id"])["matiere"] == long[:120]
    with db.sans_compte(), db.connect() as b:
        b.execute("DROP INDEX documents_apercu")
        b.execute("UPDATE documents SET matiere = %s WHERE id = %s", (long, d["id"]))
        b.execute("DELETE FROM schema_migrations WHERE version = 10")
        assert db.init() == ["0010_index_vitesse.sql"]
        assert not b.execute("SELECT 1 FROM pg_indexes WHERE indexname = 'documents_apercu'").fetchone()
        assert b.execute("SELECT 1 FROM pg_indexes WHERE indexname = 'revues_cartes_carte'").fetchone()
