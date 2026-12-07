"""JSON rapide (orjson, 5 à 10 fois plus rapide que le module json) aux deux endroits où il en passe beaucoup :

    PostgreSQL ── colonnes jsonb (articles, révisions, réglages…) ──► psycopg ──► loads/dumps orjson
    pages ──────── réponses JSON (hors ligne, Actualités, HTMX…) ──► ReponseJSON

Même résultat qu'avant : UTF-8 sans \\uXXXX, clés non textuelles (ex. {1: …}) converties en texte comme json,
dates écrites en ISO. Repli sur le module json pour ce qu'orjson refuse (entiers géants, sous-classes exotiques).
"""
import json

import orjson
from fastapi.responses import JSONResponse

OPTIONS = orjson.OPT_NON_STR_KEYS


def dumps(obj) -> str:
    try:
        return orjson.dumps(obj, option=OPTIONS).decode()
    except TypeError:
        return json.dumps(obj, ensure_ascii=False, default=str)


def loads(texte):
    return orjson.loads(texte)


class ReponseJSON(JSONResponse):
    """JSONResponse de FastAPI, sérialisé par orjson."""
    def render(self, content) -> bytes:
        try:
            return orjson.dumps(content, option=OPTIONS)
        except TypeError:
            return super().render(content)


def installer_psycopg():
    """Colonnes json/jsonb lues et écrites par orjson (pour toutes les connexions, appelé à l'import de db)."""
    from psycopg.types.json import set_json_dumps, set_json_loads
    set_json_dumps(dumps)
    set_json_loads(loads)
