"""Temps réel (B8) : la base prévient le site d'un changement, le site le pousse aux pages ouvertes du compte.

    worker : fiche prête ──UPDATE revisions──▶ déclencheur (migrations/0002) ──NOTIFY claunote_maj « 3 »──┐
                                                                                                      ▼
    page ouverte du compte 3 ◀──── « data: maj » ──── GET /evenements (flux SSE) ◀──── Diffuseur (une écoute par processus)
         └─ se met à jour tout de suite (static/site.js), au lieu d'attendre sa relecture de 20 s

Une seule connexion d'écoute par processus du site, ouverte au premier abonné. Un flux dure DUREE_FLUX puis le
navigateur se reconnecte tout seul (EventSource) : un redémarrage du site n'attend jamais un flux ouvert.
Si quoi que ce soit manque (base injoignable, proxy qui coupe), la page garde sa relecture régulière : rien de perdu.
"""
import asyncio
import os

import psycopg
from psycopg import sql

CANAL = "claunote_maj"
DUREE_FLUX = 300       # secondes ; puis le navigateur se reconnecte (« retry »)
BATTEMENT = 25         # un commentaire SSE régulier : Cloudflare et Caddy ne coupent pas un flux silencieux
RECONNEXION_MS = 3000  # délai de reconnexion annoncé au navigateur
ECOUTE_MAX = 60        # l'écoute vérifie au moins chaque minute qu'il reste des abonnés


class Diffuseur:
    """Abonnés par compte ; chacun a une file d'un seul élément : dix changements d'affilée = une mise à jour."""

    def __init__(self):
        self._abonnes: dict[asyncio.Queue, int] = {}
        self._tache: asyncio.Task | None = None
        self._boucle: asyncio.AbstractEventLoop | None = None

    def abonner(self, compte_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._abonnes[q] = compte_id
        boucle = asyncio.get_running_loop()
        if self._tache is None or self._tache.done() or self._boucle is not boucle:
            self._boucle, self._tache = boucle, boucle.create_task(self._ecouter())
        return q

    def desabonner(self, q: asyncio.Queue):
        self._abonnes.pop(q, None)

    def nombre(self) -> int:
        return len(self._abonnes)

    def diffuser(self, contenu: str):
        """« 3 » : les pages du compte 3 ; « * » : toutes (ligne sans compte)."""
        for q, compte in list(self._abonnes.items()):
            if (contenu == "*" or contenu == str(compte)) and q.empty():
                q.put_nowait("maj")

    async def _ecouter(self):
        while self._abonnes:
            try:
                async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"], autocommit=True,
                                                                 connect_timeout=10) as c:
                    await c.execute(sql.SQL("LISTEN {}").format(sql.Identifier(CANAL)))
                    while self._abonnes:
                        async for n in c.notifies(timeout=ECOUTE_MAX):
                            self.diffuser(n.payload)
            except asyncio.CancelledError:
                raise
            except Exception:   # noqa: BLE001 — base redémarrée : les pages gardent leur relecture, on réessaie
                await asyncio.sleep(5)


DIFFUSEUR = Diffuseur()


async def flux(compte_id: int, deconnecte, duree: float | None = None, battement: float | None = None):
    """Le flux SSE d'une page : « maj » à chaque changement du compte, un battement sinon, fin au bout de `duree`.
    `deconnecte` : coroutine qui dit si le navigateur est parti (request.is_disconnected)."""
    duree, battement = duree or DUREE_FLUX, battement or BATTEMENT
    q = DIFFUSEUR.abonner(compte_id)
    boucle = asyncio.get_running_loop()
    fin = boucle.time() + duree
    try:
        yield f"retry: {RECONNEXION_MS}\n: ouvert\n\n"
        while (reste := fin - boucle.time()) > 0:
            try:
                await asyncio.wait_for(q.get(), timeout=min(battement, reste))
                yield "data: maj\n\n"
            except TimeoutError:
                if await deconnecte():
                    return
                yield ": battement\n\n"
    finally:
        DIFFUSEUR.desabonner(q)
