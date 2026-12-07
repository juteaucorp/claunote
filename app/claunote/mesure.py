"""Profileur de pages (pyinstrument), pour l'admin : ajouter `?profil=1` à l'adresse d'une page.

Au lieu de la page, le site renvoie le rapport de pyinstrument : l'arbre des fonctions appelées et le temps
passé dans chacune (requêtes SQL, rendu Jinja, appels kDrive…). Sert à trouver pourquoi une page est lente
sur la VM (Actualités) sans rien installer.

    navigateur ──GET /actualites?profil=1──► middleware (admin ?) ──► page normale, mesurée
                                                    │
                                    rapport HTML ◄──┘  (rien n'est gardé sur le disque)

Les pages FastAPI écrites en `def` tournent dans un fil à part (threadpool), que pyinstrument ne suit pas
depuis le middleware : la mesure démarre donc aussi DANS ce fil (voir _mesurer_page_sync).
Réservé à l'admin connecté lui-même (pas en « Voir en tant que »), en GET seulement.
"""
import contextvars

import fastapi.routing
from pyinstrument import Profiler

# Le profileur du fil de la page, posé par le middleware et lu dans le fil de la page (le contexte suit)
_en_cours: contextvars.ContextVar[dict | None] = contextvars.ContextVar("claunote_profil", default=None)
_page_sync_d_origine = fastapi.routing._run_sync_endpoint


def _mesurer_page_sync(*, function, arguments):
    mesure = _en_cours.get()
    if mesure is None:
        return _page_sync_d_origine(function=function, arguments=arguments)
    p = Profiler(interval=0.0005, async_mode="disabled")   # le contexte copié porte déjà celui du middleware
    p.start()
    try:
        return _page_sync_d_origine(function=function, arguments=arguments)
    finally:
        p.stop()
        mesure["fil"] = p


fastapi.routing._run_sync_endpoint = _mesurer_page_sync


def demande(request) -> bool:
    return request.method == "GET" and request.query_params.get("profil") == "1"


async def mesurer(request, call_next) -> str:
    """Sert la page en la mesurant ; renvoie le rapport HTML (page `def` : son fil ; `async def` : la boucle)."""
    mesure = {}
    jeton = _en_cours.set(mesure)
    p = Profiler(interval=0.0005, async_mode="enabled")
    p.start()
    try:
        reponse = await call_next(request)
        async for _ in reponse.body_iterator:   # la page entière est produite (et mesurée), puis jetée
            pass
    finally:
        p.stop()
        _en_cours.reset(jeton)
    return (mesure.get("fil") or p).output_html()
