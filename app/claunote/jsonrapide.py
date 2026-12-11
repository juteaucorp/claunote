"""JSON des colonnes jsonb et des réponses JSON, par le module json de Python.

    PostgreSQL ── colonnes jsonb (articles, révisions, réglages…) ──► psycopg ──► loads/dumps
    pages ──────── réponses JSON (hors ligne, Actualités, HTMX…) ──► ReponseJSON

orjson (ajouté en #191-#193) est RETIRÉ le 2026-12-11 : quatre failles publiées sans version corrigée
(CVE-2026-111182, -111186, -111189, -120506 : débordement de tampon dans dumps() sur des chaînes choisies
par un attaquant, clés confondues dans loads()). Ici passent des articles RSS et des textes d'autres comptes :
le module json, plus lent mais sûr, le remplace. Même sortie qu'avant : UTF-8 sans \\uXXXX, compact,
clés non textuelles converties en texte, dates en ISO (« 2026-12-11T09:00:00+00:00 »).
"""
import datetime as dt
import json
import uuid

from fastapi.responses import JSONResponse


def _autre(obj):
    """Ce que json ne sait pas écrire : dates en ISO (comme orjson), UUID et le reste en texte."""
    if isinstance(obj, (dt.datetime, dt.date, dt.time)):
        return obj.isoformat()
    if isinstance(obj, uuid.UUID):
        return str(obj)
    return str(obj)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=_autre)


def loads(texte):
    return json.loads(texte)


class ReponseJSON(JSONResponse):
    """JSONResponse de FastAPI, qui écrit aussi les dates (en ISO)."""
    def render(self, content) -> bytes:
        return dumps(content).encode()


def installer_psycopg():
    """Colonnes json/jsonb lues et écrites par ce module (pour toutes les connexions, appelé à l'import de db)."""
    from psycopg.types.json import set_json_dumps, set_json_loads
    set_json_dumps(dumps)
    set_json_loads(loads)
