"""Temps, poids et nombre de requêtes de chaque page, sur la copie de démonstration.

    DATABASE_URL=postgresql://…/claunote_demo python -m tests.demo.mesurer sortie.json [--garder] [--contre avant.json]

`--contre` compare avec une mesure précédente et sort en erreur si une page a ralenti de plus de 30 % (et de 15 ms).
"""
import argparse
import gzip
import json
import os
import statistics
import sys
import time

from tests.demo import lancer

EXCLUES = ("/evenements", "/raccourci/jour", "/certificat.crt", "/inbox", "/deconnexion", "/openapi.json", "/docs", "/redoc")
FOIS = 5


def mesurer() -> dict[str, dict]:
    import psycopg

    from tests.demo import parcours
    requetes = 0
    origine = psycopg.Cursor.execute

    def compter(self, *a, **k):
        nonlocal requetes
        requetes += 1
        return origine(self, *a, **k)

    psycopg.Cursor.execute = compter
    resultats = {}
    try:
        with parcours.client("admin") as c:
            for methode, chemin in parcours.routes():
                if methode != "GET" or chemin.startswith(EXCLUES):
                    continue
                adresse = parcours.remplir(chemin, parcours.proprietaire(chemin, 1, 2))
                if not adresse:
                    continue
                durees = []
                premiere = c.get(adresse)   # caches chauds : on mesure une visite ordinaire
                for _ in range(FOIS):
                    requetes, debut = 0, time.perf_counter()
                    r = c.get(adresse)
                    durees.append((time.perf_counter() - debut) * 1000)
                resultats[chemin] = {"statut": premiere.status_code, "ms": round(statistics.median(durees), 1),
                                     "requetes": requetes, "octets": len(r.content),
                                     "compresse": len(gzip.compress(r.content, 5))}
    finally:
        psycopg.Cursor.execute = origine
    return resultats


def comparer(avant: dict, apres: dict) -> list[str]:
    return [f"{k} : {avant[k]['ms']} → {v['ms']} ms" for k, v in apres.items()
            if k in avant and v["ms"] > avant[k]["ms"] * 1.3 and v["ms"] - avant[k]["ms"] > 15]


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("sortie")
    a.add_argument("--garder", action="store_true")
    a.add_argument("--contre")
    a = a.parse_args()
    lancer.preparer()
    from tests.demo import graine
    if not a.garder:
        graine.vider(os.environ["DATABASE_URL"])
        graine.semer()
    lancer.application()
    r = mesurer()
    with open(a.sortie, "w") as f:
        json.dump(r, f, indent=1, ensure_ascii=False)
    for chemin, v in sorted(r.items(), key=lambda x: -x[1]["ms"])[:25]:
        print(f"{v['ms']:8.1f} ms  {v['requetes']:4} req.  {v['octets'] / 1024:7.0f} Ko  {v['compresse'] / 1024:6.0f} Ko gz  "
              f"{v['statut']}  {chemin}")
    if a.contre:
        with open(a.contre) as f:
            lentes = comparer(json.load(f), r)
        print("\n".join(lentes) or "Aucune page plus lente.")
        sys.exit(bool(lentes))
