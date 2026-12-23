"""Espace disque de la machine : assez pour installer et faire tourner Claunote ?

    disque de la VM ──► libre ≥ 15 Go ................ ok
                        libre < 15 Go ................ juste : l'installation complète ne tient pas
                        libre < 5 Go ou < 10 % ....... attention (bandeau admin, notification)
                        libre < 2 Go ................. critique : la base et Docker peuvent planter

Le conteneur voit le disque de Docker (images, volumes : base, modèles, cache des scans), le même que
celui de la VM dans une installation standard. Seuils réglables : DISQUE_ATTENTION_GO, DISQUE_CRITIQUE_GO.
"""
import os
import shutil
import time

GO = 1024 ** 3
# Ce que prend une installation complète, hors documents (à peu près, mesuré sur une VM réelle)
BESOINS = [
    ("Images Docker (site, worker, lecture, Pronote, Caddy)", 6.0),
    ("Modèles locaux Ollama (qwen2.5:3b + recherche par le sens)", 2.5),
    ("Modèles du service lecture (tableaux, formules)", 1.5),
    ("Base de données (transcriptions, index, fiches)", 1.0),
    ("Cache des scans en cours et marge de mise à jour", 4.0),
]
BESOIN_INSTALLATION = sum(go for _, go in BESOINS)   # ~15 Go
ATTENTION_GO = float(os.environ.get("DISQUE_ATTENTION_GO") or 5)
CRITIQUE_GO = float(os.environ.get("DISQUE_CRITIQUE_GO") or 2)
CHEMIN = os.environ.get("DISQUE_CHEMIN") or "/"

_cache = {"le": float("-inf"), "valeur": None}


def mesurer(chemin: str = CHEMIN) -> dict | None:
    try:
        u = shutil.disk_usage(chemin)
    except OSError:
        return None
    return {"total": u.total, "utilise": u.used, "libre": u.free}


def etat(chemin: str = CHEMIN, stockage_local_go: float = 0.0) -> dict | None:
    """{total_go, libre_go, part_libre, niveau (ok, juste, attention, critique), phrase} ; mis en cache 60 s.

    `stockage_local_go` : documents gardés sur la VM (stockage local) en plus du reste."""
    if chemin == CHEMIN and not stockage_local_go and time.monotonic() - _cache["le"] < 60:
        return _cache["valeur"]
    m = mesurer(chemin)
    if m is None:
        return None
    libre, total = m["libre"] / GO, m["total"] / GO
    part = m["libre"] / m["total"] if m["total"] else 0.0
    besoin = BESOIN_INSTALLATION + stockage_local_go
    if libre < CRITIQUE_GO:
        niveau, phrase = "critique", (f"Disque presque plein : {libre:.1f} Go libres. La base et Docker risquent de "
                                      "planter : libère de la place ou agrandis le disque de la VM.")
    elif libre < ATTENTION_GO or part < 0.10:
        niveau, phrase = "attention", (f"Peu de place sur le disque : {libre:.1f} Go libres ({part:.0%}). "
                                       "Pense à agrandir le disque ou à nettoyer (Réglages → Serveur → Libérer de la place).")
    elif libre < besoin:
        niveau, phrase = "juste", (f"{libre:.1f} Go libres : une installation complète demande environ {besoin:.0f} Go. "
                                   "Ça peut marcher sans les modèles locaux, mais c'est juste.")
    else:
        niveau, phrase = "ok", f"{libre:.0f} Go libres sur {total:.0f} Go : assez de place."
    valeur = {"total_go": round(total, 1), "libre_go": round(libre, 1), "utilise_go": round(m["utilise"] / GO, 1),
              "part_libre": part, "niveau": niveau, "phrase": phrase, "besoin_go": round(besoin, 1)}
    if chemin == CHEMIN and not stockage_local_go:
        _cache.update(le=time.monotonic(), valeur=valeur)
    return valeur


def a_signaler(e: dict | None) -> bool:
    return bool(e) and e["niveau"] in ("attention", "critique")


# --- Répartition : qui prend la place ? ---------------------------------------------------------------
#
#   service maj (au plus 1 fois/heure, et après « Libérer de la place ») ── docker system df ──► /maj/disque.json
#   site ── repartition() ──► Images · Cache de construction · Base · Modèles · Cache · Système et autres
#
# « Système et autres » = utilisé sur le disque − tout ce que Docker déclare : Ubuntu, journaux système (journald),
# paquets, snap… hors de portée du site (commandes à lancer sur la VM : docs/installation.md, « Disque plein »).

import datetime as dt
import json
import re
from pathlib import Path

REPARTITION_FICHIER = Path(os.environ.get("MAJ_DIR", "/maj")) / "disque.json"
_UNITES = {"": 1, "b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12,
           "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4}
# Volumes de docker-compose.yml (préfixés du nom du projet Compose) : libellé et si « Libérer de la place » y touche
VOLUMES = {
    "pgdata19": "Base de données",
    "pgdata": "Ancienne base (PostgreSQL 16, à effacer un jour : docs/installation.md)",
    "ollama": "Modèles Ollama",
    "lecture": "Modèles du service lecture",
    "cache": "Cache (scans en cours, fichiers kDrive ouverts)",
    "fichiers": "Fichiers sur la VM",
}


def octets(texte) -> float:
    """« 12.3GB », « 512MB », « 1.2GB (40%) », « 0B » (format de docker system df) → octets ; 0 si illisible."""
    m = re.match(r"\s*([\d.]+)\s*([kKmMgGtT]?i?[bB]?)", str(texte or ""))
    if not m:
        return 0.0
    try:
        return float(m.group(1)) * _UNITES.get(m.group(2).lower(), 1)
    except ValueError:
        return 0.0


def repartition(fichier: Path | None = None, utilise_go: float | None = None) -> dict | None:
    """{le, parts: [{nom, go, liberable_go, detail}], liberable_go} triées par taille ; None sans mesure du service maj."""
    try:
        brut = json.loads((fichier or REPARTITION_FICHIER).read_text())
    except (OSError, ValueError):
        return None
    totaux = {str(t.get("Type", "")).lower(): t for t in brut.get("totaux") or [] if isinstance(t, dict)}
    detail = brut.get("detail") or {}
    g = lambda o: round(o / GO, 1)   # même unité que la jauge (Go de 1024³ octets)
    parts = []
    images = totaux.get("images") or {}
    noms_images = sorted(((octets(i.get("Size")), f"{i.get('Repository')}:{i.get('Tag')}", i.get("Containers"))
                          for i in detail.get("Images") or [] if isinstance(i, dict)), reverse=True)
    inutilisees = [n for _, n, c in noms_images if str(c) in ("0", "")]
    parts.append({"nom": "Images Docker", "octets": octets(images.get("Size")), "liberable": octets(images.get("Reclaimable")),
                  "detail": ", ".join(f"{n.split('/')[-1]} {g(o)} Go" for o, n, _ in noms_images[:4])
                            + (f" · {len(inutilisees)} inutilisée(s)" if inutilisees else "")})
    cache = totaux.get("build cache") or {}
    parts.append({"nom": "Cache de construction", "octets": octets(cache.get("Size")),
                  "liberable": octets(cache.get("Reclaimable")),
                  "detail": "couches gardées pour reconstruire vite (PyTorch, Docling, pip, apt)"})
    conteneurs = totaux.get("containers") or {}
    parts.append({"nom": "Conteneurs (fichiers écrits dedans)", "octets": octets(conteneurs.get("Size")),
                  "liberable": 0.0, "detail": ""})
    autres_volumes = 0.0
    for v in detail.get("Volumes") or []:
        nom, taille = str(v.get("Name", "")), octets(v.get("Size"))
        cle = next((c for c in VOLUMES if nom == c or nom.endswith("_" + c)), None)
        if cle:
            parts.append({"nom": VOLUMES[cle], "octets": taille, "liberable": 0.0, "detail": ""})
        else:
            autres_volumes += taille
    vol_total = octets((totaux.get("local volumes") or {}).get("Size"))
    if not detail.get("Volumes"):
        autres_volumes = vol_total
    if autres_volumes:
        parts.append({"nom": "Autres volumes (secrets, Caddy, Pronote…)" if detail.get("Volumes")
                      else "Volumes (base, modèles, cache…)", "octets": autres_volumes, "liberable": 0.0,
                      "detail": ""})
    docker = sum(p["octets"] for p in parts)
    if utilise_go is not None:
        reste = utilise_go * GO - docker
        if reste > 0:
            parts.append({"nom": "Système et autres (Ubuntu, journaux, paquets)", "octets": reste, "liberable": 0.0,
                          "detail": "hors Docker : voir les commandes de la doc"})
    parts = [p for p in parts if p["octets"] >= 5e7]   # < 50 Mo : bruit
    parts.sort(key=lambda p: p["octets"], reverse=True)
    total = sum(p["octets"] for p in parts) or 1
    try:
        le = dt.datetime.fromisoformat(str(brut.get("le")))
    except ValueError:
        le = None
    return {"le": le, "liberable_go": g(sum(p["liberable"] for p in parts)),
            "parts": [{"nom": p["nom"], "go": g(p["octets"]), "liberable_go": g(p["liberable"]),
                       "part": p["octets"] / total, "detail": p["detail"]} for p in parts]}
