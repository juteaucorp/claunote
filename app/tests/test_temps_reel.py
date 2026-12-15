"""Temps réel (B8) et scripts communs sortis de base.html (A6)."""
import asyncio
import re
import threading
from pathlib import Path

import pytest

from claunote import db, temps_reel
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)

STATIC = Path(__file__).resolve().parents[1] / "claunote" / "static"


def _lancer(scenario):
    """asyncio.run dans un fil à part : un autre test du même processus peut avoir laissé une boucle en marche ici."""
    resultat = {}

    def fil():
        resultat["r"] = asyncio.run(scenario())
    t = threading.Thread(target=fil)
    t.start()
    t.join(30)
    return resultat["r"]


def _jamais_parti():
    async def non():
        return False
    return non


def test_diffuseur_par_compte():
    async def scenario():
        d = temps_reel.Diffuseur()
        d._tache = asyncio.get_running_loop().create_future()   # pas de vraie écoute ici
        d._boucle = asyncio.get_running_loop()
        a, b = d.abonner(3), d.abonner(4)
        d.diffuser("3")
        d.diffuser("3")   # deux changements d'affilée : une seule mise à jour en file
        assert a.qsize() == 1 and b.empty()
        d.diffuser("*")   # ligne sans compte : tout le monde
        assert b.qsize() == 1
        d.desabonner(a)
        assert d.nombre() == 1
    _lancer(scenario)


def test_flux_maj_battement_et_fin(monkeypatch):
    async def scenario():
        d = temps_reel.Diffuseur()
        d._tache = asyncio.get_running_loop().create_future()
        d._boucle = asyncio.get_running_loop()
        monkeypatch.setattr(temps_reel, "DIFFUSEUR", d)
        recu = []
        flux = temps_reel.flux(7, _jamais_parti(), duree=0.6, battement=0.2)
        recu.append(await flux.__anext__())
        d.diffuser("7")
        recu.append(await flux.__anext__())
        async for morceau in flux:
            recu.append(morceau)
        return recu, d
    recu, d = _lancer(scenario)
    assert recu[0].startswith("retry: ") and recu[1] == "data: maj\n\n"
    assert ": battement\n\n" in recu[2:]
    assert d.nombre() == 0   # flux fini : plus abonné


def test_flux_s_arrete_si_le_navigateur_part(monkeypatch):
    async def parti():
        return True

    async def scenario():
        d = temps_reel.Diffuseur()
        d._tache = asyncio.get_running_loop().create_future()
        d._boucle = asyncio.get_running_loop()
        monkeypatch.setattr(temps_reel, "DIFFUSEUR", d)
        return [m async for m in temps_reel.flux(7, parti, duree=30, battement=0.05)], d
    recu, d = _lancer(scenario)
    assert len(recu) == 1 and d.nombre() == 0


@pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")
def test_la_base_previent_quand_une_creation_change(base, monkeypatch):
    """Déclencheurs de migrations/0002 : un changement d'état part au compte de la ligne, une frappe ne part pas."""
    compte = db.creer_compte("camille", "h", "invite", ["reviser"])
    with db.connect() as c:
        rev = c.execute("INSERT INTO revisions (genre, sujet, doc_ids, compte_id) VALUES ('fiche', 'VLAN', '{}', %s) "
                        "RETURNING id", (compte,)).fetchone()["id"]

    async def scenario():
        d = temps_reel.Diffuseur()
        monkeypatch.setattr(temps_reel, "DIFFUSEUR", d)
        q = d.abonner(compte)
        await asyncio.sleep(0.5)   # l'écoute s'ouvre
        await asyncio.to_thread(_changer, "UPDATE revisions SET consigne = 'court' WHERE id = %s", rev)
        await asyncio.sleep(0.3)
        assert q.empty()   # pas un changement d'état
        await asyncio.to_thread(_changer, "UPDATE revisions SET statut = 'pret' WHERE id = %s", rev)
        await asyncio.wait_for(q.get(), 5)
        d.desabonner(q)
        d._tache.cancel()
    _lancer(scenario)


def _changer(requete, *args):
    with db.connect() as c:
        c.execute(requete, args)


def test_route_evenements(client, monkeypatch):
    monkeypatch.setattr(temps_reel, "DUREE_FLUX", 0.3)
    monkeypatch.setattr(temps_reel, "BATTEMENT", 0.1)

    class SansEcoute(temps_reel.Diffuseur):
        def abonner(self, compte_id):
            q = asyncio.Queue(maxsize=1)
            self._abonnes[q] = compte_id
            return q
    monkeypatch.setattr(temps_reel, "DIFFUSEUR", SansEcoute())
    with client.stream("GET", "/evenements") as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert "no-store" in r.headers["cache-control"] and "content-encoding" not in r.headers
        texte = "".join(r.iter_text())
    assert texte.startswith("retry: ")


def test_evenements_sans_connexion(anonyme):
    assert anonyme.get("/evenements", follow_redirects=False).status_code in (204, 303)


def test_scripts_sortis_de_la_page(client):
    """A6 : la page ne porte plus que de petits scripts de tête ; le reste est dans des fichiers versionnés."""
    html = client.get("/bibliotheque").text
    assert re.search(r'<script src="/static/site\.js\?v=\w+"></script>', html)
    assert re.search(r'<script src="/static/formules\.js\?v=\w+"></script>', html)
    en_ligne = [morceau.split("</script>")[0] for morceau in html.split("<script>")[1:]]   # scripts sans src
    assert sum(len(s.splitlines()) for s in en_ligne) < 25, en_ligne   # thème retenu + animation d'arrivée
    donnees = re.search(r'<script type="application/json" id="donnees-page">(.*?)</script>', html, re.S).group(1)
    assert '"nav": true' in donnees and '"verrou"' in donnees
    js = (STATIC / "site.js").read_text()
    assert "{{" not in js and "{%" not in js   # aucune valeur du serveur dans le fichier mis en cache
    assert 'new EventSource("/evenements")' in js
