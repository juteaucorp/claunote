"""Copie de démonstration de Claunote : vraies pages, vraie base, données fictives, aucun envoi vers l'extérieur.

    createdb claunote_demo
    DATABASE_URL=postgresql://…/claunote_demo python -m tests.demo.lancer [--garder] [--port 8123]

Comptes : admin, camille, dominique (mot de passe : voir graine.MOT_DE_PASSE). Le worker ne tourne pas : ni kDrive, ni
Pronote, ni Claude, ni notifications. La double authentification est coupée ICI seulement, pour pouvoir tout parcourir.
"""
import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

# Tout ce qui n'est pas ici est retiré de l'environnement : aucun jeton réel ne peut suivre, même un nouveau
GARDEES = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "DATABASE_URL", "PYTHONPATH", "VIRTUAL_ENV",
           "PLAYWRIGHT_BROWSERS_PATH")


def _sans_internet(evenement: str, arguments: tuple):
    """Dernier filet : rien ne part ailleurs que sur cette machine (flux RSS saisi à la main, webhook, recherche DNS…),
    et le vrai Claude Code, s'il est installé ici, n'est jamais lancé."""
    if evenement == "subprocess.Popen":
        commande = arguments[1] if isinstance(arguments[1], (list, tuple)) else str(arguments[1]).split()
        if any(os.path.basename(os.fsdecode(a)) == "claude" for a in (arguments[0] or "", *commande[:4])):
            raise OSError("copie de démonstration : Claude n'est pas appelé")
        return
    if evenement in ("socket.connect", "socket.sendto") and isinstance(arguments[1], tuple):
        hote = arguments[1][0]
    elif evenement in ("socket.getaddrinfo", "socket.gethostbyname"):
        hote = arguments[0]
    else:
        return
    if not sur_cette_machine(hote):
        raise OSError(f"copie de démonstration : connexion à {hote} refusée")


def sur_cette_machine(hote) -> bool:
    hote = hote.decode() if isinstance(hote, bytes) else str(hote or "")
    # L'adresse entière : « 127.exemple.fr » est un nom de domaine, pas cette machine
    return hote in ("localhost", "::1", "") or hote.startswith("/") or bool(re.fullmatch(r"127(\.\d{1,3}){3}", hote))


def preparer():
    """Environnement sans aucun accès réel, avant tout import de claunote qui le lirait."""
    for cle in set(os.environ) - set(GARDEES):
        os.environ.pop(cle)
    os.environ["CLAUNOTE_SANS_REGLAGES"] = "1"   # jamais les réglages (jetons) enregistrés dans la base
    dossier = Path(tempfile.gettempdir()) / "claunote-demo"
    for nom in ("cache", "fichiers/Inbox", "fichiers/Etudes", "maj"):
        (dossier / nom).mkdir(parents=True, exist_ok=True)
    os.environ.update(HOME=str(dossier), CACHE_DIR=str(dossier / "cache"), FICHIERS_DIR=str(dossier / "fichiers"), STOCKAGE="local",
                      CLAUNOTE_CLE=str(dossier / "claunote.key"), CLAUNOTE_JETON_TUNNEL=str(dossier / "token"),
                      MAJ_DIR=str(dossier / "maj"), CLAUNOTE_SECRET="demonstration-seulement")
    sys.addaudithook(_sans_internet)
    from tests.demo import graine
    graine.verifier(os.environ["DATABASE_URL"])   # même avec --garder : la double authentification sera coupée


def application():
    from claunote import main, verrou
    verrou.ACTIF = verrou.CONNEXION = False
    return main.app


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--garder", action="store_true", help="réutiliser les données déjà semées")
    a.add_argument("--port", type=int, default=8123)
    a = a.parse_args()
    preparer()
    import uvicorn

    from tests.demo import graine
    if not a.garder:
        graine.vider(os.environ["DATABASE_URL"])
        graine.semer()
    uvicorn.run(application(), host="127.0.0.1", port=a.port, log_level="warning")
