"""Journaux lisibles et filtrables (structlog) : chaque ligne dit d'où elle vient, pour quel compte et quelle tâche.

    journal.ecrire("actualites", "12 nouveaux articles")
      └─► 2026-12-07 17:31:02 actualites   12 nouveaux articles   compte=3 tache=fiche revision=88

    docker compose logs worker | grep 'compte=3'          ← tout ce qui touche un compte
    docker compose logs worker | grep 'tache=fiche'       ← une sorte de travail IA
    CLAUNOTE_JOURNAL=json : une ligne JSON par événement (pour jq), au lieu du texte

Le compte vient tout seul de la base (db.compte_actuel, posé par comptes.pour ou la connexion) ; la tâche se pose
avec `with journal.contexte(tache=..., revision=...)` autour d'un travail du worker.
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager

import datetime as dt
from zoneinfo import ZoneInfo

import structlog

_pret = False
PARIS = ZoneInfo("Europe/Paris")


def _heure(_logger, _nom, evenement: dict) -> dict:
    evenement["timestamp"] = dt.datetime.now(PARIS).strftime("%Y-%m-%d %H:%M:%S")   # heure de Paris, pas du conteneur
    return evenement


def _ajouter_compte(_logger, _nom, evenement: dict) -> dict:
    if "compte" not in evenement:
        try:
            from claunote import db
            c = db.compte_actuel()
        except Exception:   # pas de base (outils en ligne de commande, tests) : sans compte
            c = None
        if c is not None:
            evenement["compte"] = c
    return evenement


def _texte(_logger, _nom, evenement: dict) -> str:
    """« 2026-12-07 17:31:02 actualites   message   clé=valeur … » : lisible dans `docker compose logs`."""
    quand = evenement.pop("timestamp", "")
    module = evenement.pop("module", "")
    message = evenement.pop("event", "")
    evenement.pop("level", None)
    reste = " ".join(f"{k}={v}" for k, v in sorted(evenement.items(), key=lambda kv: (kv[0] != "compte", kv[0])))
    return f"{quand} {module:<13} {message}" + (f"   {reste}" if reste else "")


def configurer(json_: bool | None = None):
    global _pret
    json_ = (os.environ.get("CLAUNOTE_JOURNAL", "").lower() == "json") if json_ is None else json_
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _ajouter_compte,
            structlog.processors.add_log_level,
            _heure,
            structlog.processors.JSONRenderer(ensure_ascii=False) if json_ else _texte,
        ],
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )
    _pret = True


def ecrire(module: str, message: str, **champs):
    """Une ligne de journal ; `champs` s'ajoutent au compte et à la tâche en cours."""
    if not _pret:
        configurer()
    try:
        structlog.get_logger().info(message, module=module, **champs)
        sys.stdout.flush()
    except Exception:   # un journal ne doit jamais faire tomber un travail
        print(f"{module} : {message}", flush=True)


@contextmanager
def contexte(**champs):
    """Le temps du bloc, toutes les lignes de ce fil portent ces champs (tache=fiche, revision=88…)."""
    with structlog.contextvars.bound_contextvars(**{k: v for k, v in champs.items() if v is not None}):
        yield
