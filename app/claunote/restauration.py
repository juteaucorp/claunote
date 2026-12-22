"""Test de restauration : une fois par mois, la dernière sauvegarde kDrive est vraiment restaurée, pour prouver
qu'elle marche le jour où il en faudra une.

    kDrive : Claunote/Sauvegardes/claunote-AAAA-MM-JJ.dump.chiffre
        │ téléchargée dans le cache de la VM
        ▼
    déchiffrée avec la clé du volume secrets ──► mauvaise clé, fichier abîmé ? ─► échec
        ▼
    pg_restore dans une base JETABLE (claunote_test_restauration), jamais dans la vraie
        ▼
    vérifiée : mêmes tables que la vraie base, comptes et documents présents
        ▼
    base jetable et fichiers effacés ──► journal Sécurité + notification (réussite ou échec) + carte sur État

Quand : le 1er essai après 4 h (Paris, la sauvegarde part à 3 h), si le dernier test réussi a plus de 30 jours ;
raté : nouvel essai le lendemain. Bouton « Tester maintenant » sur État → Sauvegardes. Seulement en stockage
« kDrive seul » : c'est le seul mode qui sauvegarde la base (kdrive_seul.sauvegarder_base).

Restaurer pour de vrai (site et worker arrêtés, voir docs/installation.md) : python -m claunote.restauration < sauvegarde
(remettre, plus bas).
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import psycopg
from psycopg import sql

from claunote import db, disque, kdrive_seul, reglages
from claunote.kdrive import KDriveIndisponible

BASE_TEST = "claunote_test_restauration"   # jamais la vraie base : effacée avant et après chaque test
HEURE = 4                                  # heure de Paris, après la sauvegarde de 3 h
INTERVALLE = dt.timedelta(days=int(os.environ.get("RESTAURATION_JOURS") or 30))
REESSAI = dt.timedelta(hours=23)
SAUVEGARDE_VIEILLE = dt.timedelta(days=2)  # plus vieille : la sauvegarde de la nuit ne part plus
MARGE_DISQUE = 6                           # une base restaurée prend jusqu'à ~5 fois la taille du fichier compressé
TABLES_CLES = ("comptes", "documents", "revisions", "notes", "cartes", "articles")
DEMANDE = "restauration_demandee"
ETAT = "restauration_test"


def etat() -> dict | None:
    try:
        return json.loads(db.etat_valeur(ETAT) or "null")
    except ValueError:
        return None


def _instant(texte) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(texte) if texte else None
    except (TypeError, ValueError):
        return None


def du(maintenant: dt.datetime | None = None, e: dict | None = None, demande: bool | None = None) -> bool:
    """Demandé depuis le site, ou une fois par mois (à partir de 4 h, Paris) ; raté : le lendemain."""
    if demande if demande is not None else db.etat_valeur(DEMANDE) is not None:
        return True
    ici = kdrive_seul._paris(maintenant)
    if ici.hour < HEURE:
        return False
    e = etat() if e is None else e
    if not e:
        return True
    essai, reussi = _instant(e.get("le")), _instant(e.get("dernier_ok"))
    if essai and ici - essai < REESSAI:
        return False
    return reussi is None or ici - reussi >= INTERVALLE


def _env(base: str) -> dict:
    return {**kdrive_seul._env_pg(os.environ["DATABASE_URL"]), "PGDATABASE": base}


def _sql_base_test(requete: sql.Composable):
    """CREATE / DROP DATABASE (hors transaction : connexions du pool en autocommit), en propriétaire."""
    with db.sans_compte(), db.connect() as c:
        c.execute(requete)


def _connexion(base: str):
    """Connexion directe (hors du pool) à une autre base du même serveur."""
    return psycopg.connect(urlparse(os.environ["DATABASE_URL"])._replace(path="/" + base).geturl(), autocommit=True,
                           row_factory=psycopg.rows.dict_row, options="-c jit=off")


def _compter(base: str | None) -> dict:
    """Tables du schéma public et lignes des tables clés, dans la vraie base (None) ou la base jetable."""
    if base is None:
        ctx = db.connect()
    else:
        ctx = _connexion(base)
    with db.sans_compte(), ctx as c:
        tables = {r["table_name"] for r in c.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
            "AND table_type = 'BASE TABLE'").fetchall()}
        lignes = {}
        for t in TABLES_CLES:
            if t in tables:   # noms fixes de TABLES_CLES : jamais de texte venu de l'extérieur
                lignes[t] = c.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(t))).fetchone()["n"]
    return {"tables": tables, "lignes": lignes}


def verifier(restauree: dict, vraie: dict) -> str | None:
    """Raison de l'échec, ou None si la base restaurée tient la route.

    Tolérant à ce qui change depuis 3 h du matin (nouveaux documents, table ajoutée par une mise à jour) ;
    strict sur ce qui prouve que la sauvegarde est vide ou tronquée."""
    manquantes = vraie["tables"] - restauree["tables"]
    if len(manquantes) > max(2, len(vraie["tables"]) // 10):
        return f"{len(manquantes)} tables manquent dans la sauvegarde ({', '.join(sorted(manquantes)[:5])}…)"
    if not restauree["lignes"].get("comptes"):
        return "aucun compte dans la sauvegarde"
    for t in ("documents", "revisions", "notes"):
        if vraie["lignes"].get(t, 0) >= 10 and restauree["lignes"].get(t, 0) < vraie["lignes"][t] // 2:
            return (f"{t} : {restauree['lignes'].get(t, 0)} dans la sauvegarde contre {vraie['lignes'][t]} "
                    "dans la vraie base")
    return None


_SANS_EFFET = ("transaction_timeout",)   # réglages de session inconnus d'une base plus ancienne que pg_restore


def erreurs_restauration(sortie: str) -> list[str]:
    """Erreurs de pg_restore qui comptent (chacune avec sa commande), sans celles _SANS_EFFET."""
    lignes, erreurs = sortie.splitlines(), []
    for i, ligne in enumerate(lignes):
        if "error:" not in ligne:
            continue
        commande = lignes[i + 1] if i + 1 < len(lignes) and lignes[i + 1].startswith("Command was:") else ""
        if not any(m in ligne or m in commande for m in _SANS_EFFET):
            erreurs.append(f"{ligne.split('error:', 1)[1].strip()} ({commande})" if commande else ligne.strip())
    return erreurs


def tester(kd, etudes_id: int, maintenant: dt.datetime | None = None, executer=subprocess.run) -> dict:
    """Restaure la dernière sauvegarde dans une base jetable et la vérifie. Ne touche jamais la vraie base."""
    ici = kdrive_seul._paris(maintenant)
    debut = time.monotonic()
    avant = etat() or {}
    e = {"le": ici.isoformat(timespec="seconds"), "ok": False, "erreur": None,
         "dernier_ok": avant.get("dernier_ok")}
    dossier_test = kdrive_seul.cache_dir().parent / "restauration-test"
    base_creee = False
    try:
        dossier = kd.ensure_path(etudes_id, [kdrive_seul.DOSSIER, "Sauvegardes"])
        fichiers = sorted((i for i in kd.list_dir(dossier) if i.get("type") == "file"
                           and kdrive_seul.NOM_SAUVEGARDE.fullmatch(i.get("name") or "")),
                          key=lambda i: i["name"], reverse=True)
        if not fichiers:
            raise RuntimeError("aucune sauvegarde dans kDrive (Claunote/Sauvegardes) : celle de 3 h ne part pas ?")
        f = fichiers[0]
        e.update(sauvegarde=f["name"], jour=f["name"][9:19], taille=int(f.get("size") or 0))
        place = disque.mesurer(str(dossier_test.parent))
        besoin = e["taille"] * MARGE_DISQUE + disque.GO
        if place and place["libre"] < besoin:
            raise RuntimeError(f"pas assez de place sur la VM pour la restaurer ({place['libre'] / disque.GO:.1f} Go "
                               f"libres, {besoin / disque.GO:.1f} Go nécessaires)")
        shutil.rmtree(dossier_test, ignore_errors=True)
        dossier_test.mkdir(parents=True, exist_ok=True)
        chiffre = dossier_test / f["name"]
        kd.download(f["id"], chiffre)
        dump = dossier_test / "sauvegarde.dump"
        if f["name"].endswith(".chiffre"):
            reglages.dechiffrer_fichier(chiffre, dump)
            chiffre.unlink(missing_ok=True)
        else:
            chiffre.rename(dump)
        # Table des matières lisible : un fichier abîmé est refusé avant de créer quoi que ce soit
        executer(["pg_restore", "--list", str(dump)], check=True, capture_output=True, timeout=600)
        _sql_base_test(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(BASE_TEST)))
        _sql_base_test(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(BASE_TEST)))
        base_creee = True
        # Sans --exit-on-error : un pg_restore plus récent que la base (client 17+, base d'avant : PostgreSQL 16) envoie
        # « SET transaction_timeout » qu'elle ne connaît pas. Cette erreur-là est sans effet ; toute autre fait rater.
        p = executer(["pg_restore", "--no-owner", "--no-privileges", "--dbname", BASE_TEST, str(dump)],
                     env=_env(BASE_TEST), capture_output=True, timeout=3600)
        if p.returncode:
            erreurs = erreurs_restauration((p.stderr or b"").decode(errors="replace"))
            if erreurs or not (p.stderr or b"").strip():
                raise RuntimeError(f"pg_restore : {erreurs[0] if erreurs else f'code {p.returncode}'}"[:300])
        restauree, vraie = _compter(BASE_TEST), _compter(None)
        e.update(tables=len(restauree["tables"]), lignes=restauree["lignes"])
        raison = verifier(restauree, vraie)
        if raison:
            raise RuntimeError(raison)
        if ici.date() - dt.date.fromisoformat(e["jour"]) > SAUVEGARDE_VIEILLE:
            raise RuntimeError(f"la restauration marche, mais la dernière sauvegarde date du {e['jour']} : "
                               "celle de chaque nuit ne part plus")
        e.update(ok=True, dernier_ok=e["le"])
    except subprocess.CalledProcessError as x:
        detail = (x.stderr or b"").decode(errors="replace").strip().splitlines()
        e["erreur"] = f"{x.cmd[0]} : {detail[-1] if detail else x.returncode}"[:300]
    except KDriveIndisponible:
        e["erreur"] = "kDrive indisponible"
    except (RuntimeError, ValueError, OSError, KeyError, httpx.HTTPError, subprocess.TimeoutExpired,
            reglages.CleIndisponible) as x:
        e["erreur"] = str(x)[:300] if isinstance(x, (RuntimeError, ValueError)) else f"{x.__class__.__name__} : {x}"[:300]
    except Exception as x:   # base jetable impossible à créer (droits), etc. : noté, jamais de plantage du worker
        e["erreur"] = f"{x.__class__.__name__} : {x}"[:300]
    finally:
        if base_creee:
            try:
                _sql_base_test(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(BASE_TEST)))
            except Exception as x:
                e["erreur"] = e["erreur"] or f"base jetable non effacée : {x}"[:300]
        shutil.rmtree(dossier_test, ignore_errors=True)   # la VM ne garde jamais la sauvegarde en clair
    e["duree"] = round(time.monotonic() - debut)
    db.etat_ecrire(ETAT, json.dumps(e))
    _prevenir(e)
    return e


def _prevenir(e: dict):
    from claunote import securite
    jour = e["le"][:10]
    if e["ok"]:
        securite.noter("restauration_ok", None, f"{e.get('sauvegarde')} restaurée en {e['duree']} s, "
                                               f"{e.get('tables')} tables, {e.get('lignes')}")
        db.notifier_compte(None, f"restauration:{jour}:ok", "✅ Sauvegarde vérifiée",
                           f"La sauvegarde du {e.get('jour')} a été restaurée sans erreur dans une base de test.",
                           "/etat/sauvegardes")
    else:
        securite.noter("restauration_echec", None, e["erreur"] or "")
        db.notifier_compte(None, f"restauration:{jour}:echec", "⚠️ Test de restauration raté",
                           f"{e['erreur']}. Nouvel essai demain ; détail sur État → Sauvegardes.",
                           "/etat/sauvegardes")


def entretien(kd, etudes_id: int, log=print, arret=None) -> None:
    """Appelé à chaque tour du worker (kDrive joignable). Rien hors « kDrive seul » (pas de sauvegarde de la base)."""
    from claunote.kdrive import KDrive
    if not kdrive_seul.actif():
        if db.etat_valeur(DEMANDE) is not None:
            db.etat_consommer(DEMANDE)   # bouton pressé dans un autre mode de stockage : rien à tester
        return
    if not isinstance(kd, KDrive) or (arret is not None and arret.is_set()):
        return
    if not du():
        return
    db.etat_consommer(DEMANDE)
    log("test de restauration de la dernière sauvegarde…")
    e = tester(kd, etudes_id)
    log(f"test de restauration : {'réussi' if e['ok'] else 'raté (' + str(e['erreur']) + ')'} en {e['duree']} s")


# --- Restaurer pour de vrai -------------------------------------------------------------------------------------

def remettre(source: Path) -> dict:
    """Remplace la vraie base par cette sauvegarde (.dump ou .dump.chiffre). Site et worker arrêtés.

        sauvegarde ──► base neuve <base>_restauree ──► vérifiée ──► échange des noms, en une fois
                                                                     └─► l'ancienne reste : <base>_avant_restauration

    Jamais « pg_restore --clean » sur la vraie base : il n'efface que ce que la sauvegarde contient. Une table ajoutée
    depuis retient les anciennes par ses liens, et leurs données restaient mélangées à celles de la sauvegarde.
    Un échec avant l'échange ne change rien. Le site refait ensuite les migrations manquantes à son démarrage."""
    nom = urlparse(os.environ["DATABASE_URL"]).path.lstrip("/")
    neuve, ancienne = f"{nom}_restauree", f"{nom}_avant_restauration"
    effacer = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
    db.fermer()   # nos propres connexions (réglages lus au chargement) empêcheraient l'échange
    with tempfile.TemporaryDirectory(dir=source.parent) as dossier, _connexion("postgres") as c:
        dump = source
        with open(source, "rb") as f:
            chiffree = f.read(len(reglages.ENTETE_CHIFFRE)) == reglages.ENTETE_CHIFFRE
        if chiffree:
            dump = Path(dossier) / "sauvegarde.dump"
            reglages.dechiffrer_fichier(source, dump)
        subprocess.run(["pg_restore", "--list", str(dump)], check=True, capture_output=True, timeout=600)
        if c.execute("SELECT 1 FROM pg_stat_activity WHERE datname = %s AND backend_type = 'client backend'",
                     (nom,)).fetchone():
            raise RuntimeError("la base sert encore : arrête d'abord le site et le worker (docker compose stop web worker)")
        # Rôle des comptes : commun au serveur, donc absent de la sauvegarde ; ses droits, eux, y sont
        c.execute("DO $$ BEGIN CREATE ROLE claunote_compte NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        c.execute("GRANT claunote_compte TO CURRENT_USER")
        c.execute(effacer.format(sql.Identifier(neuve)))
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(neuve)))
        try:
            p = subprocess.run(["pg_restore", "--no-owner", "--dbname", neuve, str(dump)], env=_env(neuve),
                               capture_output=True, timeout=3600)
            sortie = p.stderr.decode(errors="replace")
            erreurs = erreurs_restauration(sortie)
            if p.returncode and (erreurs or not sortie.strip()):
                raise RuntimeError(f"pg_restore : {erreurs[0] if erreurs else f'code {p.returncode}'}"[:300])
            bilan = _compter(neuve)
            if not bilan["lignes"].get("comptes"):
                raise RuntimeError("aucun compte dans la sauvegarde")
            c.execute(effacer.format(sql.Identifier(ancienne)))
            with c.transaction():
                renommer = sql.SQL("ALTER DATABASE {} RENAME TO {}")
                c.execute(renommer.format(sql.Identifier(nom), sql.Identifier(ancienne)))
                c.execute(renommer.format(sql.Identifier(neuve), sql.Identifier(nom)))
        except BaseException:
            c.execute(effacer.format(sql.Identifier(neuve)))
            raise
    return {"ancienne": ancienne, "lignes": bilan["lignes"]}


def _commande():
    dossier = kdrive_seul.cache_dir().parent
    dossier.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dossier) as d:
        source = Path(d) / "sauvegarde"
        with open(source, "wb") as f:
            shutil.copyfileobj(sys.stdin.buffer, f)
        try:
            r = remettre(source)
        except subprocess.CalledProcessError as e:
            sys.exit(f"Sauvegarde illisible, rien n'a changé : {(e.stderr or b'').decode(errors='replace').strip()[:300]}")
        except (RuntimeError, ValueError, OSError, psycopg.Error, subprocess.TimeoutExpired) as e:
            sys.exit(f"Rien n'a changé : {e}")
    print(f"Sauvegarde restaurée : {r['lignes']}. L'ancienne base est gardée sous le nom {r['ancienne']}.")


if __name__ == "__main__":
    _commande()
