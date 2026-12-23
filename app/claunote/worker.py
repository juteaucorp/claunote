"""Surveille l'inbox kDrive, trie puis analyse chaque nouveau fichier et le range.

Un dossier copié en entier dans l'inbox forme un « lot ». Une fois le lot complet (plus de
nouveau fichier pendant 90 s), il est trié sans IA (importation.py) : fichiers inutiles proposés
à la suppression sur le site, doublons PDF/Word, pages de scans à fusionner ; puis une seule
passe IA lit les noms de dossiers pour comprendre l'ancienne organisation.
Chaque document gardé : téléchargement → garde-fou des documents personnels (sans IA, sensible.py)
→ analyse Claude Code → base de données → déplacement dans archives/<niveau>/<matière>/<type>
(ou a-verifier/) + transcription .md à côté. Un très gros scan (une année entière) est d'abord
découpé en documents (decoupage.py), qui reviennent dans l'inbox et sont analysés un par un.
Un sous-dossier nommé avec l'année d'étude (« BTS1 », « Terminale »…) fixe le niveau.

Fiabilité (voir la page État du site) :
- Claude et kDrive ont chacun un disjoncteur (Garde) : après une panne ou la limite du forfait,
  les étapes qui en ont besoin attendent (jusqu'à l'heure de reprise annoncée par Claude Code),
  les autres continuent (Pronote, tri, rangement, notifications).
- Chaque travail est reprenable : l'analyse est enregistrée avant le déplacement dans kDrive,
  une révision reste « en attente » tant qu'elle n'est pas finie, un PDF non copié est recopié.
- À l'arrêt (mise à jour, redémarrage), le document en cours est terminé avant de quitter.
"""
import contextvars
import datetime as dt
import json
import os
import shutil
import signal
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path, PurePosixPath

import httpx
import psycopg
from psycopg import sql

from claunote import memoire as memoire_ia   # mémoire perso de l'IA (« memoire » ci-dessous = dossier de travail)
from claunote import (actualites, agent, erreurs, fonctions, supprimes, journal, autres_matieres, cloudflare, coherence, comptes, db, decoupage, demandes_ia, disque, emploi_du_temps, formations, importation, index, kdrive_seul, lecture, plafond, restauration, sante, local, modeles,
                      ical, notes, notifications, ocr, pdf, points, pronote, rangement, reglages, ressources, revision, sensible,
                      stockage_local, tags, version)
from claunote.agent import (NIVEAUX, ClaudeDeconnecte, ClaudeIndisponible, ErreurAgent, Interrompu, LimiteAtteinte,
                            SansForfait, analyser)
from claunote.kdrive import KDrive, KDriveIndisponible

# 0 tant que kDrive n'est pas configuré (installation neuve) : main() attend les réglages du site
INBOX_ID = int(os.environ.get("KDRIVE_INBOX_ID") or 0)
ETUDES_ID = int(os.environ.get("KDRIVE_ETUDES_ID") or 0)
CACHE_DIR = Path(os.environ.get("CACHE_DIR", "/cache"))
INTERVALLE = 60          # secondes entre deux vérifications de l'inbox
# Inbox inchangée depuis CALME secondes : on la regarde toutes les INTERVALLE_CALME secondes seulement.
# Le site réveille le worker tout de suite (dépôt, scan, révision…) : seul un fichier posé directement
# dans kDrive attend un peu plus.
CALME, INTERVALLE_CALME = 1800, 300
PARALLELE = agent.PARALLELE  # analyses menées en même temps (CLAUDE_PARALLELE, 3 par défaut)
# documents analysés par passage ; au moins 2 par fil (un ancien WORKER_LOT=5 briderait le parallélisme)
LOT = max(int(os.environ.get("WORKER_LOT") or 4 * PARALLELE), 2 * PARALLELE)
SYNCHRO_PRONOTE = int(os.environ.get("PRONOTE_INTERVALLE_H") or 3) * 3600
# La nuit (22 h-6 h) et le week-end, rien ne bouge sur Pronote : synchro complète toutes les 8 h seulement
SYNCHRO_PRONOTE_CREUSE = int(os.environ.get("PRONOTE_INTERVALLE_CREUX_H", "8") or 0) * 3600
REESSAI_PRONOTE = 15 * 60  # synchro Pronote ratée : nouvel essai dans 15 min, pas dans 3 h
NETTOYAGE = 10 * 60        # dossiers vides de l'inbox : vérifiés toutes les 10 min
ESSAIS_MAX = 3             # Claude plante 3 fois sur le même document : il passe en erreur
ARRET = threading.Event()  # finir le travail en cours puis quitter (SIGTERM, ou redémarrage pour les réglages)
ARRET_DOCKER = threading.Event()   # SIGTERM reçu : quitter pour de bon, même pendant un redémarrage pour les réglages
KDRIVE_VERROU = threading.Lock()  # rangements des analyses parallèles : un dossier n'est pas créé deux fois
PAUSE = threading.Event()  # analyses en pause (page Analyses du site) : révisions et rangements continuent
STOP = threading.Event()   # « Arrêter maintenant » : les analyses en cours abandonnent (elles restent dans la file)
EN_COURS: list[str] = []   # ce que font les fils d'analyse (local et Claude), publié sur la page Analyses
EN_COURS_VERROU = threading.Lock()


def log(msg: str):
    journal.ecrire("worker", msg)


def _iso(t: float | None) -> str | None:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="seconds") if t else None


class Garde:
    """Disjoncteur d'un service externe : après un échec, ses étapes attendent avant de réessayer.

    Pause croissante (1, 2, 4… min) pour une panne, jusqu'à l'heure annoncée pour une limite.
    """

    def __init__(self, nom: str, pause_max: int = 30 * 60):
        self.nom, self.pause_max = nom, pause_max
        self.etat, self.message, self.jusqu_a, self.echecs, self.depuis = "ok", "", 0.0, 0, None

    def disponible(self) -> bool:
        return time.time() >= self.jusqu_a

    def ok(self):
        if self.etat != "ok":
            log(f"{self.nom} : de nouveau disponible")
        self.etat, self.message, self.jusqu_a, self.echecs, self.depuis = "ok", "", 0.0, 0, None

    def echec(self, etat: str, message: str, jusqu_a: float | None = None):
        self.echecs += 1
        if jusqu_a is None:
            jusqu_a = time.time() + min(60 * 2 ** (self.echecs - 1), self.pause_max)
        self.etat, self.message, self.jusqu_a = etat, message[:300], jusqu_a
        self.depuis = self.depuis or time.time()
        log(f"{self.nom} : {etat}, nouvel essai à {dt.datetime.fromtimestamp(jusqu_a):%H:%M} : {message[:200]}")

    def limite(self, e: LimiteAtteinte):
        """Limite du forfait : jusqu'à l'heure annoncée (+1 min), sinon 20, 40 puis 60 min."""
        if e.reprise:
            jusqu_a = min(e.reprise.timestamp() + 60, time.time() + 7 * 86400)
        else:
            jusqu_a = time.time() + min(20 * 60 * 2 ** self.echecs, 3600)
        self.echec("limite", str(e), jusqu_a)

    def publier(self) -> dict:
        return {"etat": self.etat, "message": self.message, "jusqu_a": _iso(self.jusqu_a if self.etat != "ok" else None),
                "depuis": _iso(self.depuis)}

    def restaurer(self, d: dict | None):
        """Après un redémarrage pendant une limite : ne pas relancer Claude avant l'heure de reprise."""
        if d and d.get("etat") == "limite" and d.get("jusqu_a"):
            jusqu_a = dt.datetime.fromisoformat(d["jusqu_a"]).timestamp()
            if jusqu_a > time.time():
                self.etat, self.message, self.jusqu_a, self.echecs = "limite", d.get("message") or "", jusqu_a, 1
                self.depuis = dt.datetime.fromisoformat(d["depuis"]).timestamp() if d.get("depuis") else time.time()


CLAUDE = Garde("Claude", pause_max=30 * 60)
KDRIVE = Garde("kDrive", pause_max=15 * 60)
# publié toutes les 30 s ; « prioritaire » : ce que fait le fil prioritaire (fil_prioritaire), à côté du tour de fond
ETAT = {"demarre": None, "activite": None, "prioritaire": None, "reste": False, "en_cours": [], "local": {}}
SONDE = {"le": None, "resultat": None, "message": ""}  # dernier test de Claude demandé depuis le site
SONDE_ECART = 60  # boutons répétés : au plus un test par minute


def reglages_analyse() -> dict:
    return local.reglages()


def surveiller():
    """Toutes les 3 s : pause des analyses et bouton « Arrêter maintenant » du site."""
    while not ARRET.is_set():
        try:
            demandes = db.demandes_analyses()   # deux clés, une lecture : rien n'est écrit quand rien n'est demandé
            pause = demandes.get("analyses_pause") == "oui"
            arreter = "analyses_arreter" in demandes and db.etat_consommer("analyses_arreter")
            if pause and not PAUSE.is_set():
                log("analyses en pause (demandé depuis le site)")
            elif not pause and PAUSE.is_set():
                log("analyses reprises")
            (PAUSE.set if pause else PAUSE.clear)()
            if arreter and pause:  # « Reprendre » cliqué juste après : rien à arrêter
                STOP.set()
                n = agent.interrompre()
                log(f"arrêt des analyses demandé : {n} appel(s) à Claude arrêté(s), le reste s'arrête entre deux pages")
                publier()
            elif not pause:
                STOP.clear()
                agent.reprendre()
        except Exception as e:
            log(f"surveillance des demandes du site impossible : {e}")
        ARRET.wait(3)


_publie = {"le": float("-inf"), "etat": None}
_PUBLICATION = threading.RLock()   # fil de fond, fil prioritaire et battement : un état ancien n'écrase pas le suivant
PUBLIER_APRES = 20   # secondes : le même état n'est pas réécrit plus souvent (battement() le rafraîchit toutes les 30 s)


def publier(si_change: bool = False):
    """État du worker pour le site (bandeau, page État). `si_change` : rien n'est écrit si l'état publié à l'instant
    dit déjà la même chose (chaque tour publiait une vingtaine de fois « rien en cours »)."""
    with _PUBLICATION:
        etat = {
            "vu": _iso(time.time()), "demarre": ETAT["demarre"], "arret": ARRET.is_set(), "activite": ETAT["activite"],
            "prioritaire": ETAT["prioritaire"], "en_cours": ETAT["en_cours"], "pause": PAUSE.is_set(), "local": ETAT["local"],
            "claude": CLAUDE.publier(), "kdrive": KDRIVE.publier(), "modeles": modeles.indisponibles(), "sonde": SONDE,
            "processeur": ressources.publier(), "code": version.code()}
        fond = json.dumps({k: v for k, v in etat.items() if k not in ("vu", "processeur")}, sort_keys=True, default=str)
        if si_change and fond == _publie["etat"] and time.monotonic() - _publie["le"] < PUBLIER_APRES:
            return
        db.etat_ecrire("service", json.dumps(etat))
        _publie["etat"], _publie["le"] = fond, time.monotonic()


def activite(texte: str | None):
    ETAT["prioritaire" if _FIL.get() == FIL_PRIORITAIRE else "activite"] = texte
    try:
        publier(si_change=True)
    except Exception:
        pass


_liberation = {"le": float("-inf")}


def liberer_si_besoin(maintenant: float | None = None) -> bool:
    """Mémoire de la VM basse : les modèles au repos (Ollama, service lecture) sont déchargés tout de suite
    au lieu d'attendre leur délai ; ils se rechargent seuls au prochain usage. Au plus une fois par 10 min."""
    maintenant = time.monotonic() if maintenant is None else maintenant
    libre = ressources.memoire_libre_mo()
    if libre is None or libre >= 2 * ressources.MEMOIRE_MIN_MO or ressources.local_actif():
        return False
    if maintenant - _liberation["le"] < 600:
        return False
    _liberation["le"] = maintenant
    ollama, lecture_ = local.liberer(), lecture.liberer()
    log(f"mémoire basse ({libre} Mo libres) : modèles au repos déchargés"
        f"{' (Ollama)' if ollama else ''}{' (lecture : ' + ', '.join(lecture_) + ')' if lecture_ else ''}")
    return True


def battement():
    """Publie l'état même pendant une longue analyse : le site sait que le worker vit."""
    while True:
        try:
            freinait = ressources.BUDGET.freine
            ressources.BUDGET.echantillon()   # occupation du processeur, pour le budget sur la durée
            if ressources.BUDGET.freine != freinait:
                log(ressources.BUDGET.raison() or f"processeur redescendu à {round(ressources.BUDGET.moyenne * 100)} % "
                                                  "en moyenne : le travail de fond reprend à pleine vitesse")
            liberer_si_besoin()
            ETAT["local"] = {"ocr": ocr.disponible(), "eteints": ressources.locaux_eteints(),
                             **{k: v for k, v in local.etat_ollama().items() if k in ("pret", "message")}}
            publier()
        except Exception as e:
            log(f"état non publié : {e}")
        time.sleep(30)


def noter_appel(**appel):
    """Chaque appel à Claude : gardé pour la page État ; une réponse prouve que Claude est revenu."""
    if appel.get("resultat") == "ok":
        CLAUDE.ok()
    try:
        db.journal_ia(**appel)
    except Exception as e:
        log(f"appel non noté : {e}")


def panne_sur(table: str, ligne_id: int, e: ClaudeIndisponible) -> bool:
    """Vrai si ce document (ou cette révision) fait planter Claude à chaque fois alors que Claude marche.

    Une vraie panne de Claude ne doit pas mettre tout en erreur : 3 échecs comptent seulement si
    Claude répondait juste avant (le reste passe), et les autres travaux sont essayés d'abord
    (tri par nombre d'essais). Au-delà de 6 échecs, le fichier est mis de côté quoi qu'il arrive,
    pour ne pas bloquer l'IA indéfiniment. Un compte sans forfait ou au plafond du jour n'est pas une panne.
    """
    if isinstance(e, (ClaudeDeconnecte, SansForfait)):
        return False
    return trop_d_essais(db.compter_essai(table, ligne_id))


def trop_d_essais(n: int) -> bool:
    return (n >= ESSAIS_MAX and CLAUDE.echecs == 0) or n >= 2 * ESSAIS_MAX


def appliquer_dossier(a, dossiers: list[str]) -> str | None:
    """Le niveau du dossier l'emporte ; un désaccord avec le contenu part en vérification.

    Renvoie la note à afficher sur la page « À vérifier », ou None.
    """
    niveau = rangement.niveau_depuis_dossier(dossiers)
    if niveau is None:
        return None
    if a.niveau and a.niveau != niveau:
        note = (f"Le dossier « {'/'.join(dossiers)} » indique {niveau}, "
                f"mais le contenu ressemble à du {a.niveau}.")
        a.niveau = niveau
        a.confiance = min(a.confiance, rangement.SEUIL_CONFIANCE - 0.01)
        return note
    a.niveau = niveau
    return None


def indice(dossiers: list[str], nom: str) -> str:
    """Ce que l'ancienne organisation des dossiers laisse deviner, pour le prompt d'analyse."""
    lot = db.import_lot(dossiers[0] if dossiers else "")
    compris = (lot["compris"] or {}).get("/".join(dossiers)) if lot else None
    return importation.texte_indices(dossiers, nom, compris)


def memoire(item: dict) -> Path:
    """Morceaux déjà transcrits d'un long scan : gardés jusqu'à la fin de son analyse."""
    return CACHE_DIR / "morceaux" / str(item["id"])


def distinctes() -> set[frozenset]:
    """Paires de matières que tu as choisi de garder séparées (toutes années) : jamais harmonisées."""
    try:
        return set().union(*db.matieres_distinctes().values())
    except Exception:
        return set()


def reglages_matieres() -> tuple[dict, dict, str]:
    """Du compte en cours : règles de rangement, référentiels prêts par année, et leur texte pour le prompt."""
    try:
        regles = db.matieres_regles()
        prets = [f for f in db.formations() if f["statut"] == "pret" and f.get("referentiel")]
    except Exception:
        return {}, {}, ""
    return regles, {f["niveau"]: f["referentiel"] for f in prets}, formations.texte_pour_classer(prets)


def ranger_matiere(a, existantes: list[str], regles: dict, refs: dict, dossiers: list[str] | None = None) -> str | None:
    """Matière finale d'un document : celle choisie au dépôt (dossier), sinon celle de l'IA ; puis les règles
    de l'année, la matière officielle de sa formation, ou le nom déjà utilisé (« Maths » → « Mathématiques »)."""
    connues = formations.noms_officiels(refs.get(a.niveau)) + existantes
    choisie = formations.matiere_depuis_dossier(dossiers or [], a.niveau, connues)
    if choisie and choisie != a.matiere:
        a.avis = " ".join(filter(None, [a.avis, f"Matière choisie au dépôt : {choisie} (l'IA proposait {a.matiere or '?'})."]))
    return formations.ranger(a.niveau, choisie or a.matiere, existantes, regles, refs, distinctes())


def arrete() -> bool:
    return STOP.is_set() or ARRET.is_set()


def claude_peut_aider() -> bool:
    """Claude est là et le réglage permet de lui demander de l'aide pour une analyse."""
    return CLAUDE.disponible() and reglages_analyse()["mode"] != "toujours" and agent.forfait_autorise()


def sans_claude_si_local():
    """« Local uniquement » : le temps du bloc, aucun appel à Claude ne peut partir (forfait fermé), quel que soit
    le chemin (gros scan à découper, reclassement, noms de dossiers)."""
    return agent.forfait(False) if reglages_analyse()["mode"] == "toujours" else nullcontext()


def etape_echec(e: Exception):
    """Claude est tombé pendant qu'il aidait le modèle local : on ouvre son disjoncteur, le local continue."""
    if isinstance(e, SansForfait):   # un compte sans droit au forfait : pas une panne de Claude
        return
    if isinstance(e, LimiteAtteinte):
        CLAUDE.limite(e)
    elif isinstance(e, ClaudeDeconnecte):
        CLAUDE.echec("connexion", f"jeton Claude refusé ou expiré : {e}", time.time() + 30 * 60)
    else:
        CLAUDE.echec("panne", str(e))


def a_relire(a) -> bool:
    """Un document lu sur la VM sans l'aide de Claude sera relu par Claude à son retour, si c'est utile."""
    if a.modele != "local" or "vérifié par Claude" in (a.avis or ""):
        return False
    r = reglages_analyse()
    return r["relire"] and (a.a_relire or r["mode"] == "auto")


def proprietaire(item: dict) -> int:
    """Compte du fichier : celui qui l'a déposé (ou celui du document déjà connu), sinon l'admin d'origine."""
    return item.get("compte_id") or db.compte_du_fichier(item["id"])


def matieres_admin() -> list[str]:
    """Matières de l'admin d'origine, lues une fois pour un lot d'analyses (pas celles des invités)."""
    with db.pour_compte(1):
        return db.matieres()


def traiter(kd: KDrive, item: dict, matieres: list[str] | None = None, cache_dossiers: dict | None = None):
    """Pour le compte du fichier : ses données seulement, et le forfait Claude selon son droit."""
    compte_id = proprietaire(item)
    with comptes.pour(compte_id), sans_claude_si_local(), journal.contexte(tache="analyse", fichier=item.get("name")):
        if compte_id != 1:   # les matières de ce compte, pas celles des autres (lot : celles de l'admin)
            matieres = db.matieres()
        return _traiter(kd, {**item, "compte_id": compte_id}, matieres, cache_dossiers)


def _traiter(kd: KDrive, item: dict, matieres: list[str] | None = None, cache_dossiers: dict | None = None):
    """Analyse un fichier et le range. `item["local"]` : sans Claude ; `item["relire"]` : relecture par Claude
    d'un document déjà analysé sans lui (en cas d'échec, il garde son classement)."""
    dossiers = item.get("dossiers", [])
    relecture = item.get("relire")
    doc_id = db.creer(item["id"], item["name"])
    dossier_local = CACHE_DIR / str(item["id"])
    debut = time.monotonic()
    regles, refs, texte_formations = reglages_matieres()
    jeton = formations.CONTEXTE.set(texte_formations)   # lu par agent et local pour le prompt
    try:
        chemin = kd.download(item["id"], dossier_local / item["name"])
        telecharge = time.monotonic()
        if not relecture and avant_analyse(kd, item, chemin, doc_id):
            return
        a = None
        if item.get("local"):
            try:
                a = local.analyser(chemin, dossiers, indice(dossiers, item["name"]), matieres, arret=arrete,
                                   claude=claude_peut_aider(), claude_echec=etape_echec)
            except local.BesoinClaude as e:  # manuscrit illisible par l'OCR : Claude lit le scan lui-même
                log(f"le modèle local demande l'aide de Claude : {item['name']} : {e}")
                item = {**item, "local": False}
        if a is None:
            a = analyser(chemin, dossiers, indice(dossiers, item["name"]), matieres, memoire(item))
    except ErreurAgent as e:
        shutil.rmtree(memoire(item), ignore_errors=True)
        if item.get("local"):  # illisible sans Claude (manuscrit…) : il attend Claude dans la file, sans erreur
            db.maj(doc_id, relire=True, note=f"Pas lisible sans Claude ({e}) : en attente de Claude.")
            log(f"illisible sans Claude, attend Claude : {item['name']} : {e}")
            return
        if relecture:
            db.maj(doc_id, si="relire", relire=False,
                   note=f"Relecture par Claude impossible ({e}) : classement local gardé.")
            log(f"relecture impossible : {item['name']} : {e}")
            return
        variantes = db.variantes_de(item["id"])
        if variantes:  # le même document existe dans un autre format : on essaie celui-là
            db.import_basculer(item["id"], variantes[0]["kdrive_id"])
            db.supprimer(doc_id)
            log(f"{item['name']} illisible ({e}), analyse de « {variantes[0]['nom']} » à la place")
            return
        db.maj(doc_id, statut="erreur", erreur=str(e))
        log(f"erreur d'analyse : {item['name']} : {e}")
        return
    except agent.PlafondAtteint as e:   # ce compte attend demain : document gardé dans la file, relecture encore prévue
        if not relecture:   # « relire » : a_traiter ne le retélécharge pas avant demain
            db.maj(doc_id, relire=True, note="Plafond Claude du jour atteint : lu demain.")
        log(f"{item['name']} : {e}")
        return
    except SansForfait:   # le modèle local n'y arrive pas et ce compte n'a pas accès à Claude : à classer à la main
        db.maj(doc_id, statut="a_verifier", relire=False,
               note="Pas lisible par les modèles locaux, et ce compte n'utilise pas le forfait Claude : "
                    "classe-le à la main.")
        log(f"illisible sans Claude (compte sans forfait) : {item['name']}")
        return
    except ClaudeIndisponible as e:
        if panne_sur("documents", doc_id, e):
            if relecture:
                db.maj(doc_id, si="relire", relire=False, essais=0,
                       note=f"Relecture par Claude impossible ({e}) : classement local gardé.")
                log(f"relecture abandonnée : {item['name']} : Claude plante à chaque essai")
                return
            db.maj(doc_id, statut="erreur", erreur=f"Claude Code s'arrête à chaque essai sur ce fichier : {e}")
            log(f"erreur d'analyse : {item['name']} : Claude plante à chaque essai")
            return
        raise
    finally:
        formations.CONTEXTE.reset(jeton)
        shutil.rmtree(dossier_local, ignore_errors=True)

    note = appliquer_dossier(a, dossiers)
    a.matiere = ranger_matiere(a, matieres or [], regles, refs, dossiers)  # règles, référentiel, « Maths » → « Mathématiques »
    statut, note = statut_et_note(a, note)
    if statut == "a_verifier" and a.avis:
        note = f"{note} {a.avis}"
    # L'analyse est enregistrée avant de toucher à kDrive : si le worker s'arrête ou si kDrive
    # tombe maintenant, le rangement est repris au tour suivant (a_ranger) sans rappeler Claude.
    ecrit = db.maj(
        doc_id, si="relire" if relecture else None,
        statut=statut, titre=a.titre, niveau=a.niveau, matiere=a.matiere, type=a.type,
        chapitre=a.chapitre, date_doc=a.date, mots_cles=a.mots_cles, resume=a.resume,
        transcription=a.transcription, confiance=a.confiance, erreur=None, origine="/".join(dossiers) or None,
        note=note, essais=0, modele=a.modele or None, avis=a.avis or None,
        relire=a_relire(a))
    if ecrit is False:   # classé à la main ou supprimé pendant la lecture : le choix de l'élève reste
        log(f"{item['name']} : modifié sur le site pendant la lecture, résultat de l'IA laissé de côté")
        return
    db.marquer_a_ranger([doc_id])
    db.import_marquer([item["id"]], "fait")
    shutil.rmtree(memoire(item), ignore_errors=True)
    analyse = time.monotonic()
    nom = rangement.nouveau_nom(a, item["name"])
    if nom != item["name"]:
        try:
            kd.rename(item["id"], nom)
            db.maj(doc_id, nom=nom)
        except Exception as e:
            log(f"renommage impossible ({e}), nom conservé : {item['name']}")
            nom = item["name"]
    doc = db.document(doc_id)
    with KDRIVE_VERROU:
        ranger_doc(kd, doc, {} if cache_dossiers is None else cache_dossiers)
    fin = time.monotonic()
    log(f"{statut.replace('_', ' ')} ({modeles.NOMS.get(a.modele, a.modele)}{', second avis' if a.avis else ''}) : "
        f"{item['name']} → {'/'.join(rangement.dossier_doc(doc))}/{nom} "
        f"[téléchargement {telecharge - debut:.0f} s, IA {analyse - telecharge:.0f} s, rangement {fin - analyse:.0f} s]")


# --- Avant l'IA : documents personnels et très gros scans -------------------------------

def avant_analyse(kd: KDrive, item: dict, chemin: Path, doc_id: int) -> bool:
    """Vrai si le fichier ne doit pas être analysé tel quel (personnel, ou gros scan découpé)."""
    dossiers = item.get("dossiers", [])
    # Documents des profs, ou fichier que tu as dit « pas personnel » : pas de garde-fou
    controle = "Pronote" not in dossiers and db.sensible_decision(item["id"]) != "analyser"
    if controle:
        v = sensible.examiner_nom(item["name"], dossiers)
        if v.niveau == "sur":
            mettre_de_cote(kd, item, doc_id, v)
            return True
    if decoupage.a_decouper(chemin):
        decouper(kd, item, chemin, doc_id)
        return True
    if controle:
        activite(f"Vérification de « {item['name']} » (documents personnels, sans IA)")
        v = sensible.examiner(chemin, item["name"], dossiers)
        if v:
            mettre_de_cote(kd, item, doc_id, v)
            return True
    return False


def mettre_de_cote(kd: KDrive, item: dict, doc_id: int, v: sensible.Verdict):
    """Document personnel : corbeille kDrive si c'est sûr, sinon il attend ton avis (page Import)."""
    dossiers = item.get("dossiers", [])
    chemin = "/".join(dossiers + [item["name"]])
    raisons = "; ".join(v.raisons)
    if v.niveau == "sur":
        try:
            kd.delete(item["id"])
        except httpx.HTTPStatusError as e:  # déjà supprimé à la main
            log(f"{chemin} : corbeille impossible ({e.response.status_code})")
        db.import_oublier([item["id"]])
        db.sensible_noter(item["id"], item["name"], chemin, v.categorie, v.raisons, "corbeille")
        log(f"document personnel ({v.libelle}) mis à la corbeille kDrive sans analyse : {chemin} ({raisons})")
    else:
        db.import_enregistrer(lot_de(item), [importation.Fichier(
            item["id"], item["name"], dossiers, int(item.get("size") or 0), decision="sensible", raison=raisons)])
        db.import_marquer([item["id"]], "sensible")
        db.sensible_noter(item["id"], item["name"], chemin, v.categorie, v.raisons, "doute")
        log(f"peut-être personnel ({v.libelle}), pas analysé, en attente de ton avis : {chemin} ({raisons})")
    db.supprimer(doc_id)
    try:
        notifications.document_personnel(item["name"], v.libelle, v.niveau == "sur")
    except Exception as e:
        log(f"notification impossible : {e}")


def decouper(kd: KDrive, item: dict, chemin: Path, doc_id: int):
    """Très gros scan → documents déposés dans l'inbox à côté de lui. Reprenable à chaque étape.

    L'état (lecture locale, réponses de Claude par paquet, documents envoyés) est gardé en base :
    une limite du forfait ou un redémarrage reprend où on en était, sans rappeler Claude.
    """
    dossiers, nom = item.get("dossiers", []), item["name"]
    etat = db.decoupage(item["id"]) or {}
    if etat.get("statut") == "fait":  # fini avant un arrêt : il ne restait qu'à oublier la fiche
        db.supprimer(doc_id)
        return
    if not etat:
        db.decoupage_maj(item["id"], nom=nom, chemin="/".join(dossiers + [nom]), pages=ocr.nb_pages(chemin))
    plan = etat.get("plan")
    if plan is None:
        plan = planifier_decoupage(item, chemin, etat)
        if plan is None:
            if not ARRET.is_set():   # Claude en pause : comme un manuscrit, il attend sans être retéléchargé à chaque tour
                db.maj(doc_id, relire=True, note="Gros scan à découper : en attente de Claude.")
            return  # la suite au retour de Claude, ou au prochain démarrage
    envoyer_decoupage(kd, item, chemin, plan)
    # L'original : gardé à part (les documents produits en viennent), ou à la corbeille s'il contient
    # des pages personnelles sûres, pour qu'elles ne restent pas dans tes cours.
    if (plan["sensibles"].get("sur") or {}).get("pages"):
        kd.delete(item["id"])
        devenu = "corbeille kDrive"
    else:
        with KDRIVE_VERROU:
            dest = kd.ensure_path(ETUDES_ID, ["import", "scans-decoupes"] + dossiers)
        kd.move(item["id"], dest)
        devenu = "Etudes/import/scans-decoupes"
    db.import_enregistrer(lot_de(item), [importation.Fichier(item["id"], nom, dossiers, int(item.get("size") or 0))])
    db.import_marquer([item["id"]], "decoupe")
    db.decoupage_maj(item["id"], statut="fait")
    db.supprimer(doc_id)
    n = len(plan["documents"])
    log(f"gros scan découpé : {nom} → {n} documents, {len(plan['blanches'])} pages blanches écartées, original → {devenu}")
    try:
        notifications.decoupage_fini(nom, n)
    except Exception as e:
        log(f"notification impossible : {e}")


def planifier_decoupage(item: dict, chemin: Path, etat: dict) -> dict | None:
    nom = item["name"]
    miniatures = CACHE_DIR / f"decoupage-{item['id']}"
    pages = etat.get("lecture")
    if pages is None or not miniatures.exists():
        log(f"gros scan : {nom} ({ocr.nb_pages(chemin)} pages), lecture locale de chaque page")
        pages = decoupage.lire_local(chemin, miniatures, progression=lambda n, t: activite(
            f"Découpage de « {nom} » : lecture des pages ({n}/{t}), sans IA"))
        db.decoupage_maj(item["id"], lecture=pages, statut="decoupage")
    coupes, toutes = dict(etat.get("coupes") or {}), {}
    precedente = None
    for i in range(0, len(pages), decoupage.PAQUET):
        paquet = pages[i:i + decoupage.PAQUET]
        cle = str(paquet[0]["page"])
        if cle not in coupes:
            forfait = agent.forfait_autorise()   # « local uniquement », compte sans forfait : indices locaux seulement
            if ARRET.is_set() or (forfait and not CLAUDE.disponible()):
                return None
            activite(f"Découpage de « {nom} » : pages {paquet[0]['page']} à {paquet[-1]['page']} sur {len(pages)}")
            try:
                reponse = (decoupage.demander_coupes(paquet, miniatures, precedente) if forfait
                           else decoupage.coupes_locales(paquet))
            except ErreurAgent as e:
                log(f"découpage de {nom}, pages {cle}+ : réponse de Claude inutilisable ({e}), indices locaux seulement")
                reponse = decoupage.coupes_locales(paquet)
            coupes[cle] = {str(k): v for k, v in reponse.items()}
            db.decoupage_maj(item["id"], coupes=coupes)
        toutes.update({int(k): v for k, v in coupes[cle].items()})
        montrees = [p["page"] for p in paquet if not p["blanche"] and not p["sensible"]]
        if montrees:
            debut = max((n for n, c in toutes.items() if c.get("nouveau") and n <= montrees[-1]), default=None)
            precedente = {"page": montrees[-1], **({k: toutes[debut].get(k) for k in ("titre", "matiere")}
                                                     if debut else {})}
    plan = decoupage.plan(pages, toutes)
    db.decoupage_maj(item["id"], plan=plan, statut="envoi")
    shutil.rmtree(miniatures, ignore_errors=True)
    return plan


def envoyer_decoupage(kd: KDrive, item: dict, chemin: Path, plan: dict):
    """Chaque document dans l'inbox (même dossier que le gros scan) ; pages personnelles à part."""
    dossiers, nom = item.get("dossiers", []), item["name"]
    with KDRIVE_VERROU:  # analyses en parallèle : un dossier n'est pas créé deux fois
        dest = kd.ensure_path(INBOX_ID, dossiers)
        perso = kd.ensure_path(ETUDES_ID, ["import", "pages-personnelles"]) if "sur" in plan["sensibles"] else None
    total = len(plan["documents"])
    for k, d in enumerate(plan["documents"], 1):
        if d.get("kdrive_id"):
            continue
        activite(f"Découpage de « {nom} » : envoi du document {k}/{total}")
        contenu = decoupage.extraire(chemin, d["pages"])
        nom_d = decoupage.nom_partie(nom, k, total, d)
        envoi = kd.upload(dest, nom_d, contenu, conflict="rename")
        db.noter_depot(envoi["id"], db.compte_actuel())   # chaque morceau reste au compte du gros scan
        d["kdrive_id"] = envoi["id"]
        db.import_enregistrer(lot_de(item), [importation.Fichier(
            envoi["id"], envoi.get("name") or nom_d, dossiers, len(contenu),
            raison=f"document {k}/{total} de « {nom} » (pages {decoupage.plages(d['pages'])})")])
        db.decoupage_maj(item["id"], plan=plan)
    stem = rangement.slug(PurePosixPath(nom).stem)[:40] or "scan"
    for niveau, g in plan["sensibles"].items():
        if g.get("fait"):
            continue
        pages = decoupage.plages(g["pages"])
        nom_s = f"{stem}-pages-{pages.replace(', ', '_')}-personnel.pdf"
        contenu = decoupage.extraire(chemin, g["pages"])
        v = sensible.Verdict(niveau, g["categorie"], g["raisons"])
        if niveau == "sur":
            envoi = kd.upload(perso, nom_s, contenu, conflict="rename")
            kd.delete(envoi["id"])
            db.sensible_noter(envoi["id"], nom, "/".join(dossiers + [nom]), g["categorie"], g["raisons"],
                              "corbeille", pages)
            log(f"pages {pages} de {nom} ({v.libelle}) mises à la corbeille kDrive sans analyse")
        else:
            envoi = kd.upload(dest, nom_s, contenu, conflict="rename")
            db.noter_depot(envoi["id"], db.compte_actuel())
            nom_s = envoi.get("name") or nom_s
            db.import_enregistrer(lot_de(item), [importation.Fichier(
                envoi["id"], nom_s, dossiers, len(contenu), decision="sensible", raison="; ".join(g["raisons"]))])
            db.sensible_noter(envoi["id"], nom_s, "/".join(dossiers + [nom_s]), g["categorie"], g["raisons"],
                              "doute", pages)
            log(f"pages {pages} de {nom} peut-être personnelles ({v.libelle}) : en attente de ton avis")
        g["fait"] = True
        db.decoupage_maj(item["id"], plan=plan)
        try:
            notifications.document_personnel(nom, v.libelle, niveau == "sur", pages)
        except Exception as e:
            log(f"notification impossible : {e}")


def ranger_doc(kd: KDrive, doc: dict, dossiers: dict[tuple, int]):
    """Range un document à sa place dans kDrive, avec sa transcription .md et son autre format.

    Rejouable sans risque : sert après une analyse, après une action sur le site (Organiser,
    reclassement) et pour reprendre un rangement interrompu par une panne ou un redémarrage.
    """
    parts = tuple(racine(doc.get("compte_id")) + rangement.dossier_doc(doc))
    if parts not in dossiers:
        dossiers[parts] = kd.ensure_path(ETUDES_ID, list(parts))
    dest = dossiers[parts]
    try:
        kd.move(doc["kdrive_id"], dest)
    except httpx.HTTPStatusError as e:  # supprimé ou déplacé à la main dans kDrive
        log(f"déplacement kDrive impossible : {doc['nom']} : {e.response.status_code}")
        db.marquer_a_ranger([doc["id"]], False)
        return
    md_id = doc.get("kdrive_md_id")
    if md_id:
        try:
            kd.move(md_id, dest)
        except httpx.HTTPStatusError:
            md_id = None  # transcription .md supprimée : on la redépose
    if not md_id and (doc.get("transcription") or "").strip():
        try:
            md = kd.upload(dest, f"{PurePosixPath(doc['nom']).stem}.md", doc["transcription"].encode())
            db.maj(doc["id"], kdrive_md_id=md.get("id"))
        except httpx.HTTPStatusError as e:
            log(f"envoi de la transcription impossible : {e}")
    if doc.get("variante_kdrive_id"):
        try:
            kd.move(doc["variante_kdrive_id"], dest)
        except httpx.HTTPStatusError:
            pass
    ranger_variantes(kd, doc["kdrive_id"], doc["id"], dest, doc["nom"])
    db.marquer_a_ranger([doc["id"]], False)


def racine(compte_id: int | None) -> list[str]:
    """Dans kDrive, les fichiers d'un autre compte que l'admin d'origine vont dans Etudes/comptes/<identifiant>/."""
    if not compte_id or compte_id == 1:
        return []
    k = comptes.trouver(compte_id)
    return ["comptes", k["identifiant"] if k else str(compte_id)]


def ranger_variantes(kd: KDrive, kdrive_id: int, doc_id: int, dest_id: int, nom: str):
    """L'autre format du document (PDF ↔ Word) suit le document analysé, sous le même nom."""
    for i, v in enumerate(db.variantes_de(kdrive_id)):
        nom_v = PurePosixPath(nom).stem + PurePosixPath(v["nom"]).suffix.lower()
        try:
            kd.move(v["kdrive_id"], dest_id)
            try:
                kd.rename(v["kdrive_id"], nom_v)
            except httpx.HTTPStatusError:
                nom_v = v["nom"]
            if i == 0:
                db.maj(doc_id, variante_kdrive_id=v["kdrive_id"], variante_nom=nom_v)
            db.import_marquer([v["kdrive_id"]], "fait")
        except httpx.HTTPStatusError as e:
            log(f"autre format non rangé : {v['nom']} : {e}")


def statut_et_note(a, note: str | None) -> tuple[str, str | None]:
    """classe, hors_cours ou a_verifier, avec la raison du doute à afficher."""
    sur = a.confiance >= rangement.SEUIL_CONFIANCE
    if a.hors_cours:
        return ("hors_cours", None) if sur else (
            "a_verifier", note or "Claunote pense que ce document est hors cours (administratif…), sans en être sûr.")
    if rangement.est_classe(a):
        return "classe", None
    return "a_verifier", note or f"Claunote n'est pas sûr du classement (confiance {a.confiance:.0%})."


def reclasser(doc: dict, matieres: list[str]):
    """Reclassement demandé depuis la page Organiser : relit la transcription, pas le scan."""
    regles, refs, texte_formations = reglages_matieres()
    with formations.contexte_pour(texte_formations), sans_claude_si_local(), \
            journal.contexte(tache="reclasser", doc=doc.get("id")):
        _reclasser(doc, matieres, regles, refs)


def _reclasser(doc: dict, matieres: list[str], regles: dict, refs: dict):
    try:
        a = None
        if reglages_analyse()["mode"] != "jamais":  # le modèle local d'abord
            a = local.reclasser(doc, matieres, claude=claude_peut_aider(), claude_echec=etape_echec)
        if a is None:
            if not agent.forfait_autorise():   # compte sans forfait, ou « local uniquement » : il classe à la main
                pourquoi = "réglage « Local uniquement »" if reglages_analyse()["mode"] == "toujours" \
                    else "compte sans forfait Claude"
                db.maj(doc["id"], si="reclasser", statut="a_verifier",
                       note=f"Le modèle local n'a pas su le reclasser ({pourquoi}) : classe-le à la main.")
                return
            if not CLAUDE.disponible():
                return  # ni local ni Claude : il attend
            a = agent.reclasser(doc, matieres)
        a.matiere = ranger_matiere(a, matieres, regles, refs)
    except agent.PlafondAtteint as e:   # reste « à reclasser » ; la date change : il passe derrière les autres comptes
        db.maj(doc["id"], si="reclasser", note="Plafond Claude du jour atteint : reclassé demain.")
        log(f"reclassement de {doc['nom']} : {e}")
        return
    except (ErreurAgent, ClaudeIndisponible) as e:
        if isinstance(e, ClaudeIndisponible) and not panne_sur("documents", doc["id"], e):
            raise
        if db.maj(doc["id"], si="reclasser", statut="a_verifier", essais=0,
                  note=f"Reclassement impossible : {e}") is not False:
            db.marquer_a_ranger([doc["id"]])
        log(f"reclassement impossible : {doc['nom']} : {e}")
        return
    statut, note = statut_et_note(a, None)
    if statut == "a_verifier" and a.avis:
        note = f"{note} {a.avis}"
    ecrit = db.maj(
        doc["id"], si="reclasser", essais=0, statut=statut, niveau=a.niveau, matiere=a.matiere, type=a.type,
        chapitre=a.chapitre or doc["chapitre"], titre=a.titre or doc["titre"], confiance=a.confiance, note=note,
        modele=a.modele or None, avis=a.avis or None)
    if ecrit is False:   # classé à la main pendant l'appel à l'IA : le choix de l'élève reste
        return
    db.marquer_a_ranger([doc["id"]])
    log(f"reclassé : {doc['nom']} → {statut} {a.niveau} / {a.matiere} / {a.type}")


def ranger_en_attente(kd: KDrive):
    """Déplace dans kDrive les documents modifiés sur le site, ou dont le rangement a été interrompu.

    kDrive en panne : on s'arrête, les documents restent « à ranger » pour le tour suivant.
    """
    dossiers: dict[tuple, int] = {}
    for doc in db.a_ranger():
        if ARRET.is_set():
            return
        try:
            ranger_doc(kd, doc, dossiers)
        except KDriveIndisponible:
            raise
        except Exception as e:
            log(f"rangement impossible : {doc['nom']} : {e}")
            db.marquer_a_ranger([doc["id"]], False)


def traiter_revision(kd: KDrive, rev: dict):
    with journal.contexte(tache=rev.get("genre"), revision=rev.get("id")):
        return _traiter_revision(kd, rev)


def _traiter_revision(kd: KDrive, rev: dict):
    """Génère une fiche, un quiz, des flashcards, une épreuve ou un plan, puis en dépose le PDF dans Etudes/fiches/.

    Rejouable : la révision reste « en attente » jusqu'au bout (limite, panne, redémarrage).
    """
    quoi = (f"{revision.GENRES.get(rev['genre'], rev['genre'])} « {rev['sujet']} » "
            f"({modeles.NOMS[modeles.choisir(rev['genre'])]})")
    if rev.get("retouche") and rev.get("contenu"):
        return retoucher_revision(kd, rev, quoi)
    activite(quoi)
    docs = db.documents(rev["doc_ids"])
    docs += notes_de_revision(rev, docs)   # ses notes (et les publiques des autres) lues comme des cours
    docs += autres_matieres.chercher(rev, docs)   # avant le web : ce qu'il a vu sur le sujet dans d'autres matières
    perimetre, anciens = coherence.preparer(rev)   # anciens supports + autres cours : rester dans le sujet

    def rediger(recentrer: str = ""):
        # Beaucoup de cours : condensés par groupes, gardés en base pour reprendre après une limite
        return revision.generer(
            rev["genre"], rev["sujet"], docs, rev["date_eval"], rev.get("consigne") or "",
            pieces=kdrive_seul.avec_contenu(db.pieces_jointes(rev["id"], rev.get("campagne_id"), contenu=True)), memoire=db.Condenses(),
            progres=lambda etape: activite(f"{quoi} : {etape}"), strict=bool(rev.get("strict")),
            reperes_perimetre=perimetre, recentrer=recentrer)
    try:
        contenu, reperes, web = rediger()
    except ErreurAgent as e:
        db.maj_revision(rev["id"], "erreur", erreur=str(e))
        log(f"erreur de révision {rev['id']} : {e}")
        return
    except ClaudeIndisponible as e:
        if panne_sur("revisions", rev["id"], e):
            db.maj_revision(rev["id"], "erreur", erreur=f"Claude Code s'arrête à chaque essai : {e}")
            return
        raise
    activite(f"{quoi} : vérification du sujet")
    # Copie corrigée : on corrige SA copie, pas un nouveau support à garder dans le sujet
    controle = None if rev["genre"] == "copie" else coherence.controler(rev, contenu, docs, anciens)
    if controle and not controle["ok"]:
        log(f"révision {rev['id']} hors sujet, recentrage : {'; '.join(controle['ecarts'])[:300]}")
        try:   # une seule nouvelle version ; ratée (limite, panne…), la première reste avec ses écarts affichés
            contenu, reperes, web = rediger(coherence.consigne_recentrage(controle))
            apres = coherence.controler(rev, contenu, docs, anciens) or {"ok": True, "ecarts": []}
            controle = {**controle, **apres, "recentre": True, "ecarts_avant": controle["ecarts"]}
        except Exception as e:
            log(f"recentrage de la révision {rev['id']} impossible : {e}")
    actuelle = db.revision(rev["id"])
    if not actuelle or actuelle["statut"] != "en_attente" or actuelle.get("retouche"):
        # Demande annulée pendant la rédaction : rien à écrire, les suivantes n'attendent pas
        log(f"révision {rev['id']} annulée entre-temps : résultat laissé de côté")
        return
    if rev["genre"] == "cartes":
        reperes = db.creer_cartes(rev["id"], json.loads(contenu), reperes)   # celles écrites à la main restent
    elif rev["genre"] == "copie":   # ses erreurs en flashcards : elles reviennent dans « à revoir » (FSRS)
        contenu, cartes_erreurs = revision.separer_cartes_copie(contenu)
        reperes = db.creer_cartes(rev["id"], cartes_erreurs, reperes)
    db.maj_revision(rev["id"], "pret", contenu=contenu, reperes=reperes, web=web, controle=controle)
    if rev["genre"] == "cartes":
        db.recopier_cartes(rev["id"])   # avec les cartes à la main gardées
    if rev["genre"] == "copie":   # ce qui est à retravailler : sa mémoire le garde pour les prochaines révisions
        memoire_ia.essayer(memoire_ia.apres_copie, rev, contenu)
    sujet = rev.get("sujet") or ""
    if rev["genre"] in revision.GENRES_TEXTE and (sujet.endswith("…") or len(sujet) > revision.TITRE_MAX):
        # Titre raccourci d'une longue demande : celui que l'IA a donné au support est plus parlant
        titre = revision.titre_du_support(contenu, sujet, rev.get("matiere"))
        if titre:
            db.renommer_revision(rev["id"], titre)
    try:
        if rev["genre"] != "oral":   # un oral blanc se passe sur le site : pas de PDF
            copier_pdf(kd, db.revision(rev["id"]))
    except KDriveIndisponible as e:   # la révision est prête sur le site ; son PDF ira dans kDrive plus tard
        log(f"PDF de la révision {rev['id']} : kDrive indisponible ({e}), copie au prochain tour")
    log(f"révision prête : {rev['genre']} « {rev['sujet']} »" + (f" ({len(web)} source(s) web)" if web else ""))
    try:
        if not rev.get("campagne_id"):  # une campagne prévient une seule fois, quand tout est prêt
            notifications.revision_prete(rev)
        else:
            notifications.campagne_prete(rev["campagne_id"])
    except Exception as e:
        log(f"notification impossible : {e}")


def notes_de_revision(rev: dict, docs: list[dict]) -> list[dict]:
    """Notes lues avec les cours (db.notes_pour_revision) : cochées, rattachées aux cours, puis celles de la
    matière qui parlent du sujet (toutes si la révision couvre la matière). Les siennes et les publiques des
    autres ; rien si le compte n'a pas le droit « notes ». Une erreur ici ne bloque jamais la fiche."""
    compte_id = rev.get("compte_id")
    try:
        compte = comptes.trouver(compte_id) if compte_id else None
        if (compte_id and not comptes.peut(compte, "notes")) or not fonctions.active("notes"):
            return []   # sans le droit, ou Notes coupées par l'admin : l'IA ne les lit plus
        matieres = list(dict.fromkeys((d.get("niveau"), d["matiere"]) for d in docs if d.get("matiere")))
        sujet = notes.sujet_precis(rev.get("sujet"), [m for _, m in matieres])
        lues = db.notes_pour_revision([d["id"] for d in docs], matieres, sujet, rev.get("note_ids") or [],
                                      rev.get("notes_exclues") or [])
    except Exception as e:
        log(f"notes de la révision {rev.get('id')} illisibles : {e}")
        return []
    return [notes.comme_source(n, compte_id) for n in lues]


def notes_des_reperes(rev: dict) -> list[dict]:
    """Pour une modification : les notes déjà citées, dans le même ordre, pour garder les mêmes repères [Dn]."""
    reperes = rev.get("reperes") or {}
    ordre = sorted(((int(r[1:]), -int(i)) for r, i in reperes.items() if r[1:].isdigit() and int(i) < 0))
    try:
        return [notes.comme_source(n, rev.get("compte_id")) for n in db.notes_lisibles([i for _, i in ordre])]
    except Exception as e:
        log(f"notes de la révision {rev.get('id')} illisibles : {e}")
        return []


def retoucher_revision(kd: KDrive, rev: dict, quoi: str):
    """Modification demandée par l'élève sur un support prêt. Ratée : l'ancien contenu reste, avec l'erreur."""
    activite(f"{quoi} : modification")
    demande = rev["retouche"]   # annulée pendant la rédaction : finir_retouche n'écrit rien
    try:
        docs = db.documents(rev["doc_ids"])
        contenu, web = revision.retoucher(
            rev, demande, docs + notes_des_reperes(rev) + autres_matieres.depuis_reperes(rev),
            pieces=kdrive_seul.avec_contenu(db.pieces_jointes(rev["id"], rev.get("campagne_id"), contenu=True)), memoire=db.Condenses(),
            progres=lambda etape: activite(f"{quoi} : {etape}"))
    except ErreurAgent as e:
        db.finir_retouche(rev["id"], erreur=f"La modification n'a pas marché : {e}", demande=demande)
        log(f"modification de la révision {rev['id']} impossible : {e}")
        return
    except ClaudeIndisponible as e:
        if panne_sur("revisions", rev["id"], e):
            db.finir_retouche(rev["id"], demande=demande,
                              erreur=f"La modification n'a pas marché, Claude Code s'arrête à chaque essai : {e}")
            return
        raise
    if not db.finir_retouche(rev["id"], contenu, web, demande=demande):
        log(f"modification de la révision {rev['id']} annulée entre-temps : résultat laissé de côté")
        return
    log(f"révision modifiée : {rev['genre']} « {rev['sujet']} »")
    if rev["genre"] == "fiche":
        try:   # fiche déjà testée : ses points suivent la nouvelle version (ceux qui restent gardent leur progression)
            if db.points_fiche(rev["id"])["total"]:
                db.synchroniser_points(rev["id"], points.extraire(contenu))
        except Exception as e:
            log(f"points de la fiche {rev['id']} : {e}")
    try:
        copier_pdf(kd, db.revision(rev["id"]))
    except KDriveIndisponible as e:
        log(f"PDF de la révision {rev['id']} : kDrive indisponible ({e}), copie au prochain tour")


def titres_sources(reperes: dict | None) -> dict[int, str]:
    """{id: titre} des cours et des notes (identifiant négatif) cités par une révision, pour son PDF."""
    ids = list((reperes or {}).values())
    sources = {d["id"]: d["titre"] or d["nom"] for d in db.documents([i for i in ids if int(i) > 0])}
    try:
        sources.update({-n["id"]: f"Note : {notes.titre_affiche(n)}"
                        for n in db.notes_lisibles([-int(i) for i in ids if int(i) < 0])})
    except Exception as e:
        log(f"notes citées illisibles : {e}")
    return sources


def copier_pdf(kd: KDrive, rev: dict) -> int | None:
    """PDF de la révision dans Etudes/fiches/<campagne ou matière>/, pour l'ouvrir ou le partager depuis kDrive.

    En cas d'échec (kDrive en panne), la copie est retentée aux tours suivants (5 fois au plus).
    """
    kdrive_id = None
    try:
        sources = titres_sources(rev["reperes"])
        dossier = kd.ensure_path(ETUDES_ID, racine(rev.get("compte_id")) + [
            "fiches", rev.get("campagne_titre") or rev.get("matiere") or "divers"])
        nom = revision.nom_fichier(rev["genre"], rev["sujet"], rev["cree_le"].date(), "pdf")
        kdrive_id = kd.upload(dossier, nom, pdf.revision_pdf(rev, sources)).get("id")
    except KDriveIndisponible:
        raise   # panne : le disjoncteur s'ouvre, la copie est refaite plus tard sans compter d'essai
    except Exception as e:
        log(f"copie kDrive de la révision impossible : {e}")
    db.maj_pdf_revision(rev["id"], kdrive_id)
    return kdrive_id


def traiter_campagne(campagne: dict):
    with journal.contexte(tache="campagne", campagne=campagne.get("id")):
        return _traiter_campagne(campagne)


def _traiter_campagne(campagne: dict):
    """Programme jour par jour d'une campagne, à partir des matières et des supports demandés."""
    revs = db.revisions_campagne(campagne["id"])
    matieres = {}
    for r in revs:
        m = matieres.setdefault(r["matiere"] or "?", {
            "niveau": r["niveau"] or "?", "matiere": r["matiere"] or "?", "sujet": "", "supports": [], "cours": []})
        m["supports"].append(r["genre"])
        m.setdefault("ids", []).extend(i for i in r["doc_ids"] if i not in m["ids"])
        sujet = r["sujet"].split(" : ", 1)[-1]
        if sujet != r["matiere"]:
            m["sujet"] = sujet
    for m in matieres.values():
        docs = db.documents(m.pop("ids"))
        niveaux = sorted({d.get("niveau") for d in docs if d.get("niveau")},
                         key=lambda n: NIVEAUX.index(n) if n in NIVEAUX else -1)
        if len(niveaux) > 1:  # même matière sur plusieurs années : le programme voit l'année de chaque cours
            m["niveau"] = ", ".join(niveaux)
            m["cours"] = [f"[{d.get('niveau')}] {d['titre'] or d['nom']}" for d in docs]
        else:
            m["cours"] = [d["titre"] or d["nom"] for d in docs]
        # Ses notes de la matière aussi : le programme peut prévoir de les relire
        faux = {"id": None, "compte_id": campagne.get("compte_id"), "sujet": m["sujet"] or m["matiere"]}
        m["cours"] += [n["titre"] for n in notes_de_revision(faux, docs)]
    activite(f"Programme de « {campagne['titre']} »")
    try:
        programme = revision.generer_programme(campagne, list(matieres.values()),
                                               db.evenements_entre(campagne["debut"], campagne["fin"]),
                                               kdrive_seul.avec_contenu(db.pieces_jointes(campagne_id=campagne["id"], contenu=True)))
    except ErreurAgent as e:
        db.maj_campagne(campagne["id"], "erreur", erreur=str(e))
        log(f"erreur de programme pour la campagne {campagne['id']} : {e}")
        return
    except ClaudeIndisponible as e:
        if panne_sur("campagnes", campagne["id"], e):
            db.maj_campagne(campagne["id"], "erreur", erreur=f"Claude Code s'arrête à chaque essai : {e}")
            return
        raise
    db.maj_campagne(campagne["id"], "pret", programme)
    log(f"programme prêt : « {campagne['titre']} »")
    try:
        notifications.campagne_prete(campagne["id"])
    except Exception as e:
        log(f"notification impossible : {e}")


def parcourir(kd: KDrive, dossier_id: int, dossiers: list[str], profondeur: int = 0):
    """Fichiers d'un dossier et de ses sous-dossiers, avec le chemin des dossiers traversés.

    Un dossier d'outil (.vscode, node_modules…) n'est pas parcouru : il est rendu tel quel,
    pour être proposé à la suppression en un bloc.
    """
    for item in kd.list_dir(dossier_id):
        if item["type"] == "dir" and item["name"].lower() in importation.DOSSIERS_INUTILES:
            yield {**item, "dossiers": dossiers}
        elif item["type"] == "dir" and profondeur < 12:
            yield from parcourir(kd, item["id"], dossiers + [item["name"]], profondeur + 1)
        elif item["type"] == "file":
            yield {**item, "dossiers": dossiers}


def a_traiter(kd: KDrive, items: list[dict] | None = None, sans_claude: bool = False) -> list[dict]:
    """Fichiers à analyser : gardés par le tri, restés 'nouveau' (limite, panne), ou perdus hors de l'inbox.

    Les documents des profs passent en premier ; un fichier qui a déjà fait planter Claude, en dernier.
    Un fichier suspendu sur la page Analyses est sauté ; `moteur` : local ou claude, si choisi à la main.
    `sans_claude` : Claude est indisponible, rien n'attend la passe IA sur les noms de dossiers, et un fichier
    déjà illisible pour le modèle local attend Claude. Pareil pour un compte au plafond du jour, jusqu'à demain.
    """
    if items is None:
        items = list(parcourir(kd, INBOX_ID, []))
    ids = [i["id"] for i in items]
    decisions, docs = db.import_connus(ids), db.statuts_kdrive(ids)
    suspendus, moteurs = db.import_choix(ids)
    # l'IA lit d'abord les noms de dossiers ; un lot est celui d'un compte (deux comptes peuvent avoir le même nom)
    en_attente = set() if sans_claude else {(r["compte_id"], r["lot"]) for r in db.lots_a_comprendre()
                                            if not plafond.atteint(r["compte_id"])}

    def attend(doc) -> bool:   # déjà illisible sans Claude : on n'essaie pas de nouveau en local
        return bool(doc.get("relire")) and (sans_claude or plafond.atteint(doc.get("compte_id")))
    attendent = db.proprietaires(ids) if en_attente else {}
    retenus = []
    for item in items:
        if item["id"] in suspendus:
            continue
        item = {**item, "moteur": moteurs.get(item["id"])}
        doc = docs.get(item["id"])
        if doc is not None:
            if doc["statut"] == "nouveau" and not attend(doc):
                retenus.append((doc["essais"], item))
        elif (decisions.get(item["id"]) == "analyser" and item["type"] == "file"
              and (attendent.get(item["id"], 1), lot_de(item)) not in en_attente):
            retenus.append((0, item))
    if len(retenus) < LOT:
        retenus += [(doc["essais"], {**item, "moteur": None}) for doc, item in orphelins(kd, ids)
                    if not attend(doc)]
    retenus.sort(key=lambda r: (r[0], "Pronote" not in r[1]["dossiers"]))
    proprios = db.proprietaires([item["id"] for _, item in retenus])
    sortie = []
    for _, item in retenus:
        compte_id = (docs.get(item["id"]) or {}).get("compte_id") or proprios.get(item["id"], 1)
        if compte_id != 1:   # l'admin d'origine : rien à noter (cas de toutes les installations à un compte)
            item = {**item, "compte_id": compte_id}
        if compte_id != 1 and not comptes.peut_claude(compte_id):   # compte sans forfait Claude : modèles locaux seulement
            item["moteur"] = "local"
            item["sans_forfait"] = True
        sortie.append(item)
    return sortie


def orphelins(kd: KDrive, dans_inbox: list[int]):
    """Documents jamais finis dont le fichier a quitté l'inbox (ancien arrêt au mauvais moment)."""
    for doc in db.documents_orphelins(dans_inbox, LOT):
        try:
            info = kd.stat(doc["kdrive_id"])
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                db.supprimer(doc["id"])
                db.depot_supprime(doc["kdrive_id"])
                log(f"document oublié : {doc['nom']} n'existe plus dans kDrive")
            continue
        yield doc, fichier_de(doc, info)


def fichier_de(doc: dict, info: dict) -> dict:
    """Un document connu, au format des fichiers de l'inbox (parcourir)."""
    return {"id": doc["kdrive_id"], "name": info.get("name") or doc["nom"], "type": "file",
            "dossiers": (doc["origine"] or "").split("/") if doc.get("origine") else []}


# --- Tri des dossiers importés --------------------------------------------------------

STABLE = 90          # secondes sans nouveau fichier avant de trier un lot (copie terminée)
_vus: dict[str, tuple[int, float]] = {}  # lot → (nombre de fichiers nouveaux, depuis quand)


def lot_de(item: dict) -> str:
    return item["dossiers"][0] if item["dossiers"] else ""


def trier_inbox(kd: KDrive, items: list[dict]) -> int:
    """Trie les lots complets de fichiers jamais vus. Renvoie le nombre de fichiers triés."""
    ids = [i["id"] for i in items]
    connus, docs = db.import_connus(ids), db.statuts_kdrive(ids)
    # Un lot par compte qui a déposé : chacun trie ses fichiers (et reçoit les questions du tri), pas l'admin
    jamais_vus = [i for i in items if i["id"] not in connus and i["id"] not in docs]
    proprios = db.proprietaires([i["id"] for i in jamais_vus])
    nouveaux: dict[tuple[int, str], list[dict]] = {}
    for item in jamais_vus:
        nouveaux.setdefault((proprios.get(item["id"], 1), lot_de(item)), []).append(item)
    maintenant, tries = time.monotonic(), 0
    for cle in list(_vus):
        if cle not in nouveaux:
            del _vus[cle]
    for cle, lot_items in nouveaux.items():
        compte_id, lot = cle
        n, depuis = _vus.get(cle, (None, maintenant))
        if n != len(lot_items):
            _vus[cle] = (len(lot_items), maintenant)  # nouveau ou encore en cours de copie : on attend
            continue
        if maintenant - depuis < STABLE:
            continue
        fichiers = importation.trier([importation.Fichier(
            i["id"], i["name"], i["dossiers"], int(i.get("size") or 0), dossier=i["type"] == "dir") for i in lot_items])
        with db.pour_compte(compte_id):   # ses lignes, et la notification part sur ses appareils
            if besoin_organisation(fichiers):
                db.import_a_comprendre(lot, compte_id)  # passe IA faite par comprendre_en_attente, même après une panne
            db.import_enregistrer(lot, fichiers, compte_id)
            _vus.pop(cle, None)
            tries += len(fichiers)
            compte = {d: sum(f.decision == d for f in fichiers) for d in ("analyser", "inutile", "variante", "page")}
            log(f"import « {lot or 'racine'} » trié : {compte['analyser']} à analyser, {compte['page']} pages de scans, "
                f"{compte['variante']} autres formats, {compte['inutile']} inutiles à confirmer")
            if compte["inutile"] or any(f.decision == "page" and not f.sur for f in fichiers):
                try:   # l'admin d'origine : ses appareils d'avant les comptes aussi, comme avant
                    with db.pour_compte(None if compte_id == 1 else compte_id):
                        notifications.import_a_confirmer(lot, compte["inutile"])
                except Exception as e:
                    log(f"notification impossible : {e}")
    return tries


def besoin_organisation(fichiers: list[importation.Fichier]) -> bool:
    """Vrai si les heuristiques ne suffisent pas : assez de documents, dossiers sans année ou matière."""
    dossiers: dict[str, int] = {}
    for f in fichiers:
        if f.categorie == "document":
            cle = "/".join(f.dossiers)
            dossiers[cle] = dossiers.get(cle, 0) + 1
    incomplets = [d for d in dossiers if not all(
        importation.indices(d.split("/") if d else []).get(k) for k in ("niveau", "matiere"))]
    return sum(dossiers.values()) >= 5 and bool(incomplets) and not any("Pronote" in d.split("/") for d in dossiers)


def comprendre_en_attente():
    """Une passe IA (modèle léger) sur les seuls noms de dossiers de chaque lot qui en a besoin.

    Limite ou panne de Claude : le lot attend (ses fichiers aussi), et la passe se fait au retour.
    """
    for r in db.lots_a_comprendre():
        compte_id, lot = r["compte_id"], r["lot"]
        if plafond.atteint(compte_id):
            continue   # demain ; ses fichiers n'attendent pas (a_traiter)
        activite(f"Organisation des dossiers de « {lot or 'inbox'} »")
        with comptes.pour(compte_id), sans_claude_si_local():   # ses dossiers et ses matières, sur son droit au forfait
            try:
                essai_local = local.essayer_json if reglages_analyse()["mode"] != "jamais" else None
                resume, compris = agent.interpreter_arborescence(db.import_dossiers(lot), db.matieres(), essai_local)
            except agent.PlafondAtteint as e:
                log(f"organisation de « {lot} » : {e}")
                continue
            except (ErreurAgent, SansForfait) as e:
                log(f"organisation de « {lot} » non interprétée par l'IA ({e}) : indices des noms de dossiers seulement")
            else:
                db.import_lot_maj(lot, resume, compris, compte_id)
                log(f"organisation de « {lot} » comprise : {resume}")
            db.lot_compris(lot, compte_id)


def executer_choix(kd: KDrive) -> bool:
    """Applique dans kDrive les choix faits sur la page Import, et fusionne les scans. Vrai si l'inbox a changé."""
    change = False
    for r in db.import_a_executer():
        try:
            if r["decision"] == "supprimer":
                kd.delete(r["kdrive_id"])
                db.import_oublier([r["kdrive_id"]])
                db.depot_supprime(r["kdrive_id"])
                log(f"supprimé (corbeille kDrive) : {r['chemin']}")
            else:
                dest = kd.ensure_path(ETUDES_ID, ["autres"] + r["chemin"].split("/")[:-1])
                kd.move(r["kdrive_id"], dest)
                db.import_marquer([r["kdrive_id"]], "fait")
                log(f"gardé à part : {r['chemin']} → autres/")
        except KDriveIndisponible:
            raise   # panne : ton choix est gardé, il sera appliqué quand kDrive répondra
        except Exception as e:  # déjà supprimé ou déplacé à la main dans kDrive
            log(f"{r['chemin']} : {e}")
            db.import_oublier([r["kdrive_id"]])
            db.depot_supprime(r["kdrive_id"])
        change = True
    for g in db.import_groupes_a_fusionner():
        with db.pour_compte(g["compte_id"]):   # ses pages seulement, et le PDF fusionné reste à lui
            fusionner(kd, g["groupe"])
        change = True
    return change


def fusionner(kd: KDrive, groupe: str):
    """Pages d'un même scan réunies en un PDF, déposé dans l'inbox pour être analysé.

    Les pages d'origine sont gardées dans Etudes/import/pages-fusionnees/.
    """
    pages = db.import_groupe(groupe)
    if not pages:
        return
    dossiers = pages[0]["chemin"].split("/")[:-1]
    local = CACHE_DIR / f"fusion-{pages[0]['kdrive_id']}"
    try:
        chemins = [kd.download(p["kdrive_id"], local / f"{i:03d}{PurePosixPath(p['nom']).suffix.lower()}")
                   for i, p in enumerate(pages)]
        contenu = importation.fusionner_pdf(chemins)
    except KDriveIndisponible:
        raise   # panne passagère : la fusion est retentée au tour suivant, pas abandonnée
    except Exception as e:
        log(f"fusion impossible de « {groupe} » ({e}) : pages analysées une par une")
        db.import_marquer([p["kdrive_id"] for p in pages], "analyser")
        return
    finally:
        shutil.rmtree(local, ignore_errors=True)
    nom = importation.nom_fusion(groupe.split("#")[0], len(pages))
    nouveau = kd.upload(kd.ensure_path(INBOX_ID, dossiers), nom, contenu, conflict="rename")
    db.noter_depot(nouveau["id"], pages[0].get("compte_id") or db.compte_actuel())   # au compte qui a déposé les pages
    fichier = importation.Fichier(nouveau["id"], nouveau.get("name") or nom, dossiers, len(contenu),
                                  raison=f"{len(pages)} pages fusionnées", groupe=groupe)
    db.import_enregistrer(pages[0]["lot"], [fichier])
    db.import_marquer([p["kdrive_id"] for p in pages], "fusionne")
    originaux = kd.ensure_path(ETUDES_ID, ["import", "pages-fusionnees"] + dossiers)
    for p in pages:
        try:
            kd.move(p["kdrive_id"], originaux)
        except Exception as e:
            log(f"page d'origine non déplacée : {p['chemin']} : {e}")
    log(f"{len(pages)} pages fusionnées → {'/'.join(dossiers + [fichier.nom])}")


DELAI_NETTOYAGE = 10 * 60  # un dossier modifié récemment est peut-être encore en cours d'envoi


def nettoyer_inbox(kd: KDrive, dossier_id: int | None = None, racine: bool = True) -> bool:
    """Met à la corbeille les sous-dossiers de l'inbox vidés par le rangement. Vrai si vide."""
    dossier_id = INBOX_ID if dossier_id is None else dossier_id
    vide = True
    for item in kd.list_dir(dossier_id):
        ancien = time.time() - item.get("last_modified_at", 0) > DELAI_NETTOYAGE
        if item["type"] == "dir" and nettoyer_inbox(kd, item["id"], racine=False) and ancien:
            kd.delete(item["id"])
            log(f"dossier vide supprimé de l'inbox : {item['name']}")
        else:
            vide = False
    return vide and not racine


def delai(encore_du_travail: bool, calme_depuis: float) -> int:
    """Secondes avant le prochain tour : tout de suite s'il reste du travail, plus espacé quand rien ne bouge."""
    if encore_du_travail:
        return 5
    return INTERVALLE_CALME if calme_depuis >= CALME else INTERVALLE


def attendre(secondes: int):
    """Dort, mais se réveille tout de suite si le site demande un scan."""
    fin = time.monotonic() + secondes
    while time.monotonic() < fin and not ARRET.is_set():
        try:
            if db.scan_demande():
                log("scan demandé depuis le site")
                return
        except Exception:
            pass  # base momentanément injoignable : on attend la fin du délai
        ARRET.wait(5)


# --- Cascade : jamais deux comptes connectés à Pronote en même temps ---------------------------------------------
#
#   compte 1 ──connexion──┐ 2 min ┌──connexion── compte 3 ┐ 2 min ┌── compte 4 …
#
# Chaque connexion (synchro complète ou vérification rapide, tous comptes confondus) attend ESPACE_PRONOTE après la
# précédente : Pronote voit une connexion à la fois au lieu d'une rafale (#155 : rafale = blocage « DDoS »).
# Un compte qui n'a pas relié son Pronote ne compte pas (le service répond sans contacter Pronote).

ESPACE_PRONOTE = 2 * 60
_CASCADE = {"derniere": float("-inf")}
_CASCADE_VERROU = threading.Lock()
_FILE_SYNCHRO: list[int] = []
_DOCUMENTS_SEULS: set[int] = set()     # comptes de la file qui n'attendent que les documents des profs
_SYNCHRO_FAITE: dict[int, float] = {}   # compte → dernière synchro complète (monotonic)


def _synchro_deja_faite(compte_id: int) -> bool:
    """Synchro complète réussie il y a moins des 3/4 de l'intervalle, d'après la base : un worker qui redémarre
    (mise à jour, plantage en boucle) ne se reconnecte pas à Pronote à chaque démarrage."""
    try:
        age = pronote.synchro_recente(compte_id)
    except Exception:
        return False
    return age is not None and age < dt.timedelta(seconds=SYNCHRO_PRONOTE * 3 / 4)


def pronote_libre() -> bool:
    """Assez de temps depuis la dernière connexion à Pronote (d'un compte quelconque) pour en lancer une autre."""
    with _CASCADE_VERROU:
        return time.monotonic() - _CASCADE["derniere"] >= ESPACE_PRONOTE


def noter_connexion_pronote():
    with _CASCADE_VERROU:
        _CASCADE["derniere"] = time.monotonic()


def synchro_pronote(prochaine: float) -> float:
    """Synchronise le Pronote de chaque compte relié si c'est l'heure (ou récupère ses documents, demandés par le
    site), en cascade : une seule connexion par passage, 2 min au moins après la précédente ; les autres comptes
    attendent leur tour dans la file.
    Renvoie l'heure (monotonic) de la synchro suivante."""
    du = time.monotonic() >= prochaine
    try:
        relies = pronote.comptes_relies()
    except Exception as e:
        log(f"pronote : comptes illisibles : {e}")
        relies = [1]
    for compte_id in relies:
        if db.etat_consommer(pronote.cle("pronote_documents", compte_id)) and compte_id not in _FILE_SYNCHRO:
            # Le site vient de synchroniser : il ne reste que les documents (sur la même session Pronote) ; passe devant
            _FILE_SYNCHRO.insert(0, compte_id)
            _DOCUMENTS_SEULS.add(compte_id)
    if du:
        # Un compte synchronisé il y a moins de 30 min (demande du site), ou récemment d'après la base (worker
        # redémarré), ne repasse pas tout de suite
        _FILE_SYNCHRO.extend(i for i in relies if i not in _FILE_SYNCHRO
                             and time.monotonic() - _SYNCHRO_FAITE.get(i, float("-inf")) >= 30 * 60
                             and not _synchro_deja_faite(i))
        prochaine = time.monotonic() + intervalle_synchro(dt.datetime.now(pronote.PARIS))
    while _FILE_SYNCHRO and pronote_libre():
        compte_id = _FILE_SYNCHRO.pop(0)
        if compte_id in _DOCUMENTS_SEULS:
            _DOCUMENTS_SEULS.discard(compte_id)
            ok, connecte = _documents_compte(compte_id)
        else:
            ok, connecte = _synchro_compte(compte_id)
            _SYNCHRO_FAITE[compte_id] = time.monotonic()
        if not ok:
            prochaine = min(prochaine, time.monotonic() + REESSAI_PRONOTE)
        if connecte:
            noter_connexion_pronote()
            break
    return prochaine


def heures_creuses(maintenant: dt.datetime) -> bool:
    """Nuit (22 h-6 h) ou week-end : Pronote est relu moins souvent (pas de cours, rien ne bouge)."""
    return maintenant.weekday() >= 5 or not (VERIF_JOURNEE[0] <= maintenant.time() < VERIF_JOURNEE[1])


def fin_heures_creuses(maintenant: dt.datetime) -> dt.datetime:
    """Prochain 6 h d'un jour de semaine (fin de la nuit ou du week-end)."""
    j = maintenant.date() + dt.timedelta(days=0 if maintenant.time() < VERIF_JOURNEE[0] else 1)
    while j.weekday() >= 5:
        j += dt.timedelta(days=1)
    return dt.datetime.combine(j, VERIF_JOURNEE[0], maintenant.tzinfo)


def intervalle_synchro(maintenant: dt.datetime) -> float:
    """Secondes jusqu'à la synchro complète suivante : 3 h en journée de semaine ; 8 h la nuit et le week-end, sans
    dépasser 6 h du matin d'un jour de semaine (la journée repart avec une synchro fraîche)."""
    if not heures_creuses(maintenant) or SYNCHRO_PRONOTE_CREUSE <= SYNCHRO_PRONOTE:
        return SYNCHRO_PRONOTE
    reste = (fin_heures_creuses(maintenant) - maintenant).total_seconds()
    return max(SYNCHRO_PRONOTE, min(SYNCHRO_PRONOTE_CREUSE, reste))


def _synchro_compte(compte_id: int) -> tuple[bool, bool]:
    """(réussie, Pronote contacté)."""
    qui = "" if compte_id == 1 else f" (compte {compte_id})"
    if pronote.pause(compte_id):   # Pronote bloque : on n'insiste pas (l'emploi du temps vient du lien iCal)
        return True, False
    try:
        r = pronote.synchroniser(compte_id=compte_id)
        if r.get("expire"):
            notifications.pronote_deconnecte(compte_id)
        if r["connecte"]:
            log(f"pronote{qui} : {r['evenements']} évaluation(s)/devoir(s), {len(r['preparees'])} révision(s) lancée(s)"
                + (f", erreurs : {r['erreurs']}" if r["erreurs"] else ""))
            try:
                _documents(compte_id, qui)   # même session Pronote : pas de nouvelle connexion
            except Exception as e:   # kDrive en panne… : la synchro, elle, a réussi, on ne la refait pas
                log(f"pronote{qui} : documents remis à la prochaine synchro : {e}")
        return True, bool(r.get("connecte"))
    except pronote.PronoteEnPause as e:   # limite de Claunote (ou pause posée entre-temps) : Pronote pas contacté
        log(f"pronote{qui} : synchro remise à plus tard : {e}")
        return False, False
    except Exception as e:
        log(f"pronote{qui} : synchro impossible, nouvel essai dans {REESSAI_PRONOTE // 60} min : {e}")
        return False, True


def _documents(compte_id: int, qui: str):
    """Annonce les nouveaux contrôles, puis récupère les documents des profs. Les contrôles d'abord : ils ne dépendent
    pas de kDrive."""
    with db.pour_compte(compte_id):
        annonce = notifications.apres_synchro_pronote(compte_id=compte_id)
    # Cours coupés par l'admin : les documents des profs ne sont plus déposés (ils le seront au retour)
    b = pronote.importer_documents(KDrive.from_env(), INBOX_ID, compte_id=compte_id) \
        if fonctions.active("cours") else None
    if b and b["deposes"] and annonce:   # pas au tout premier passage : tout ce qui existait déjà arrive d'un coup
        with db.pour_compte(compte_id):
            notifications.apres_synchro_pronote(b["deposes"], compte_id)
    if b:
        log(f"pronote{qui} : {b['deposes']} document(s) des profs déposé(s) dans l'inbox, {b['liens']} lien(s)"
            + (f", {b['restant']} au prochain passage" if b["restant"] else "")
            + (f", erreurs : {b['erreurs']}" if b["erreurs"] else ""))


def _documents_compte(compte_id: int) -> tuple[bool, bool]:
    """Documents des profs seulement (le site vient de synchroniser). (réussie, Pronote contacté)."""
    qui = "" if compte_id == 1 else f" (compte {compte_id})"
    if pronote.pause(compte_id):
        return True, False
    try:
        _documents(compte_id, qui)
        return True, True
    except pronote.PronoteEnPause as e:
        log(f"pronote{qui} : documents remis à plus tard : {e}")
        return True, False
    except Exception as e:
        log(f"pronote{qui} : documents impossibles : {e}")
        return True, True


def etape(nom: str, faire, *args):
    """Exécute une étape du tour ; une panne de Claude ou de kDrive ouvre son disjoncteur."""
    try:
        return faire(*args)
    except LimiteAtteinte as e:
        CLAUDE.limite(e)
    except ClaudeDeconnecte as e:
        CLAUDE.echec("connexion", f"jeton Claude refusé ou expiré : {e}", time.time() + 30 * 60)
    except ClaudeIndisponible as e:
        CLAUDE.echec("panne", str(e))
    except KDriveIndisponible as e:
        KDRIVE.echec("panne", str(e))
    except Interrompu:
        log(f"{nom} : arrêté depuis le site, les fichiers restent dans la file")
    except Exception as e:
        log(f"erreur ({nom}) : {e.__class__.__name__} : {e}")
        erreurs.noter(e, "worker", nom)
    finally:
        activite(None)
    return None


def sonder_claude():
    """Bouton « Réessayer maintenant » du site, pendant une pause de Claude (limite, panne).

    Un appel minuscule (agent.sonder) : s'il répond, la pause est levée et la file repart tout de
    suite ; sinon la pause continue (l'heure de reprise annoncée est mise à jour). Rien n'est acheté :
    `claude -p` n'utilise que le jeton du forfait (voir agent.ENV_FORFAIT).
    """
    if not db.etat_consommer("claude_sonde"):
        return
    maintenant = time.time()
    if SONDE["le"] and maintenant - dt.datetime.fromisoformat(SONDE["le"]).timestamp() < SONDE_ECART:
        return
    if CLAUDE.etat == "ok":
        SONDE.update(le=_iso(maintenant), resultat="ok", message="Claude était déjà disponible.")
        return
    SONDE.update(le=_iso(maintenant), resultat="en_cours", message="")
    activite("Test de Claude demandé depuis le site")
    try:
        with agent.forfait(True):   # travail interne : « Réponds OK », sans texte d'un compte
            agent.sonder()
    except LimiteAtteinte as e:
        SONDE.update(resultat="limite", message=str(e)[:300])
        if not e.reprise and CLAUDE.etat == "limite" and CLAUDE.jusqu_a > maintenant:
            CLAUDE.echec("limite", str(e), CLAUDE.jusqu_a)  # pas d'heure annoncée : on garde la précédente
            return
        raise  # etape : la pause continue jusqu'à la nouvelle heure de reprise
    except ClaudeIndisponible as e:
        SONDE.update(resultat="panne", message=str(e)[:300])
        raise
    except Exception as e:
        SONDE.update(resultat="erreur", message=str(e)[:300])
        raise
    SONDE.update(resultat="ok", message="")
    CLAUDE.ok()
    log("Claude répond de nouveau (test demandé depuis le site) : la file repart")


def en_parallele(items: list, faire, libelle, fils: int = PARALLELE, continuer=None, freiner: bool = False):
    """Applique `faire` à chaque élément, `fils` à la fois.

    `freiner` : travail sur le processeur de la VM ; avant chaque élément, on attend que l'occupation
    moyenne repasse sous la limite (ressources.respirer) : des pics, pas une VM à fond en permanence.

    Le premier qui tombe sur la limite du forfait, une panne de Claude ou de kDrive arrête la
    distribution : ceux déjà lancés finissent, les autres restent pour le tour suivant, puis
    l'erreur est relevée pour ouvrir le disjoncteur (etape).
    """
    echec = []
    continuer = continuer or CLAUDE.disponible

    def un(item):
        if ARRET.is_set() or echec or not continuer():
            return
        if freiner and ressources.BUDGET.freine:
            activite(f"Pause : {ressources.BUDGET.raison()}")
            ressources.respirer(lambda: ARRET.is_set() or STOP.is_set())
            if ARRET.is_set() or not continuer():
                return
        with EN_COURS_VERROU:  # partagé : le modèle local et Claude travaillent en même temps
            EN_COURS.append(libelle(item))
            ETAT["en_cours"] = list(EN_COURS)
            activite(EN_COURS[0] + (f" (et {len(EN_COURS) - 1} autre(s) en même temps)" if len(EN_COURS) > 1 else ""))
        try:
            faire(item)
        except SansForfait as e:   # un compte sans droit au forfait : seulement cet élément, pas une panne
            log(f"sans forfait Claude ({libelle(item)}) : {e}")
        except (LimiteAtteinte, ClaudeIndisponible, KDriveIndisponible, Interrompu) as e:
            echec.append(e)
        except Exception as e:  # un fichier qui plante ne doit pas arrêter les autres
            log(f"erreur ({libelle(item)}) : {e.__class__.__name__} : {e}")
        finally:
            with EN_COURS_VERROU:
                EN_COURS.remove(libelle(item))
                ETAT["en_cours"] = list(EN_COURS)

    with ThreadPoolExecutor(fils, thread_name_prefix="ia") as ex:   # chaque fil garde le compte en cours
        list(ex.map(lambda item, ctx=contextvars.copy_context(): ctx.copy().run(un, item), items))
    if echec:
        raise echec[0]


LOT_LOCAL = 2 * local.PARALLELE


def repartir(items: list[dict], mode: str, claude_ok: bool) -> tuple[list[dict], list[dict]]:
    """Qui lit quoi ce tour-ci : (pour le modèle local, pour Claude). Le reste attend le tour suivant.

    « local d'abord » : le modèle local prend tout ce qu'il peut ; Claude ne prend que le surplus, quand la
    VM est saturée ou quand la file ferait attendre un document plus de LOCAL_ATTENTE_MAX_MIN minutes.
    """
    choisis_local = [i for i in items if i.get("moteur") == "local"]
    choisis_claude = [i for i in items if i.get("moteur") == "claude"] if claude_ok else []
    libres = [i for i in items if not i.get("moteur")]
    if ressources.locaux_eteints():   # même ceux confiés au modèle local partent chez Claude
        # sauf ceux des comptes sans forfait Claude : ils attendent le retour des modèles locaux
        return [], [i for i in choisis_local + choisis_claude + libres if not i.get("sans_forfait")][:LOT] \
            if claude_ok else []
    if mode == "jamais":
        return choisis_local[:LOT_LOCAL], (choisis_claude + libres)[:LOT] if claude_ok else []
    if mode == "toujours" or (mode == "auto" and not claude_ok) or (mode == "local" and not claude_ok):
        return (choisis_local + libres)[:LOT_LOCAL], choisis_claude[:LOT]
    if mode == "auto":
        return choisis_local[:LOT_LOCAL], (choisis_claude + libres)[:LOT]
    # local d'abord, Claude disponible
    sature = ressources.sature()
    place = 0 if sature else max(LOT_LOCAL - len(choisis_local), 0)
    pour_local = choisis_local[:LOT_LOCAL] + libres[:place]
    reste = libres[place:]
    attente = ressources.attente_min(len(choisis_local) + len(libres), local.PARALLELE)
    debordement = reste if (sature or attente > ressources.ATTENTE_MAX_MIN) else []
    if debordement:
        log(f"modèle local : {sature or f'environ {attente:.0f} min de file'} → {len(debordement[:LOT])} "
            f"document(s) confié(s) à Claude")
    return pour_local, (choisis_claude + debordement)[:LOT]


def peut_avancer(item: dict, claude_ok: bool) -> bool:
    """Ce fichier sera-t-il pris à un prochain tour, les réglages restant ce qu'ils sont ? Sinon il attend, sans faire
    tourner le worker toutes les 5 s (confié à Claude en « Local uniquement », modèles locaux éteints…)."""
    if ressources.locaux_eteints():
        return claude_ok and not item.get("sans_forfait")
    return claude_ok or item.get("moteur") != "claude"


def analyser_inbox(kd: KDrive, items: list[dict], mode: str | None = None, claude_ok: bool | None = None):
    """Analyse un lot : le modèle local et Claude travaillent en même temps, chacun sur sa part (repartir)."""
    mode = mode or reglages_analyse()["mode"]
    claude_ok = CLAUDE.disponible() if claude_ok is None else claude_ok
    pour_local, pour_claude = repartir(items, mode, claude_ok)
    matieres, dossiers = matieres_admin(), {}

    def faire(item):
        log(f"analyse : {'/'.join(item['dossiers'] + [item['name']])}")
        traiter(kd, {**item, "local": False}, matieres, dossiers)

    def avec_claude():
        en_parallele(pour_claude, faire, lambda item: f"Analyse de « {item['name']} »", PARALLELE + 1,
                     continuer=lambda: CLAUDE.disponible() and not PAUSE.is_set() and not STOP.is_set())

    erreurs = []
    fil = None
    if pour_claude:
        def fil_claude():
            try:
                avec_claude()
            except Exception as e:
                erreurs.append(e)
        fil = threading.Thread(target=fil_claude, name="analyses-claude")
        fil.start()
    try:
        if pour_local:
            analyser_sans_claude(kd, pour_local, matieres, dossiers)
    finally:   # même si le local s'arrête sur une limite ou une panne : sinon ses documents seraient repris en double
        if fil:
            fil.join()
    # encore du travail : pas d'attente d'1 min
    ETAT["reste"] = sum(peut_avancer(i, claude_ok) for i in items) > len(pour_local) + len(pour_claude)
    if erreurs:
        raise erreurs[0]


def analyser_sans_claude(kd: KDrive, items: list[dict], matieres: list[str] | None = None,
                         dossiers: dict | None = None):
    """Lecture sur la VM (local.py) : OCR + modèle local, Claude n'aidant que si besoin. Peu à la fois."""
    matieres = matieres_admin() if matieres is None else matieres
    dossiers = {} if dossiers is None else dossiers

    def faire(item):
        log(f"analyse locale : {'/'.join(item['dossiers'] + [item['name']])}")
        traiter(kd, {**item, "local": True}, matieres, dossiers)

    en_parallele(items, faire, lambda item: f"Analyse locale de « {item['name']} »", local.PARALLELE,
                 continuer=lambda: not PAUSE.is_set() and not STOP.is_set(), freiner=True)


def relire_avec_claude(kd: KDrive):
    """Documents analysés sans Claude : relus par Claude quand il est là et que la file est vide."""
    items, au_plafond = [], set()
    docs = db.a_relire(PARALLELE * 2)
    while bloques := {d["compte_id"] for d in docs if plafond.atteint(d.get("compte_id"))}:
        au_plafond |= bloques   # relus demain ; ils ne prennent pas la place des autres comptes
        docs = db.a_relire(PARALLELE * 2, au_plafond)
    for doc in docs:
        if not comptes.peut_claude(doc.get("compte_id")):
            db.marquer_relire([doc["id"]], False)
            continue
        try:
            info = kd.stat(doc["kdrive_id"])
        except httpx.HTTPStatusError:
            db.marquer_relire([doc["id"]], False)
            continue
        items.append({**fichier_de(doc, info), "relire": True})
    if items:
        matieres, dossiers = matieres_admin(), {}
        en_parallele(items, lambda item: traiter(kd, item, matieres, dossiers),
                     lambda item: f"Relecture par Claude de « {item['name']} »", PARALLELE,
                     continuer=lambda: CLAUDE.disponible() and not PAUSE.is_set() and not STOP.is_set())


def revisions_en_attente(kd: KDrive):
    # Le programme d'une campagne d'abord : il est court et tu vois tout de suite ta semaine. Sauf s'il a déjà fait
    # planter Claude : il passe après les fiches, sinon chaque essai mettait Claude en pause avant elles.
    campagnes = db.campagnes_en_attente()
    programmes_en_attente([k for k in campagnes if not k.get("essais")])
    supports_en_attente(kd)
    programmes_en_attente([k for k in campagnes if k.get("essais")])


def programmes_en_attente(campagnes: list[dict]):
    for campagne in campagnes:
        if ARRET.is_set() or not CLAUDE.disponible():
            return
        with comptes.pour(campagne.get("compte_id")):
            if not agent.forfait_autorise() and not demandes_ia.accordee(campagne):
                if not comptes.peut_demander_claude(campagne.get("compte_id")):   # forfait « Aucun »
                    db.maj_campagne(campagne["id"], "erreur", erreur=SANS_FORFAIT)
                elif demandes_ia.demander("campagnes", campagne):   # compte sans forfait : l'admin dit oui ou non
                    log(f"campagne « {campagne['titre']} » : demande envoyée à l'admin")
                continue
            log(f"campagne : « {campagne['titre']} »")
            if attend_opus("programme"):
                continue
            accord = not agent.forfait_autorise()   # passée par la page Demandes : hors plafond du compte
            try:
                with agent.forfait(True), plafond.accord(accord), partages_du_compte(campagne.get("compte_id")):
                    traiter_campagne(campagne)   # forfait du compte, ou accord de l'admin
            except agent.OpusEnPause as e:
                opus_en_pause(e)
            except agent.PlafondAtteint as e:   # ce compte attend demain, les autres continuent
                log(f"campagne {campagne['id']} : {e}")
            except (LimiteAtteinte, ClaudeIndisponible, KDriveIndisponible, Interrompu):
                raise
            except Exception as e:
                # Plantage propre à CETTE campagne : sans ça, elle repartait en tête à chaque tour et bloquait
                # toutes les révisions ; en erreur au bout de ESSAIS_MAX essais, comme une révision
                log(f"campagne {campagne['id']} : {e.__class__.__name__} : {e}")
                if db.compter_essai("campagnes", campagne["id"]) >= ESSAIS_MAX:
                    db.maj_campagne(campagne["id"], "erreur", erreur=(
                        f"Erreur inattendue pendant le programme : {e.__class__.__name__} : {str(e)[:200]}"))


def supports_en_attente(kd: KDrive):
    """Fiches, quiz, épreuves… demandés, et leurs modifications."""
    for rev in db.revisions_en_attente():
        if ARRET.is_set() or not CLAUDE.disponible():
            return
        if attend_opus(rev["genre"]):
            continue  # création de contenu : elle attend Opus, le reste du worker continue
        with comptes.pour(rev.get("compte_id")):
            if not agent.forfait_autorise() and not demandes_ia.accordee(rev):
                if not comptes.peut_demander_claude(rev.get("compte_id")):   # forfait « Aucun »
                    if rev.get("retouche") and rev.get("contenu"):
                        db.finir_retouche(rev["id"], erreur=SANS_FORFAIT)
                    else:
                        db.maj_revision(rev["id"], "erreur", erreur=SANS_FORFAIT)
                elif demandes_ia.demander("revisions", rev):   # compte sans forfait : l'admin dit oui ou non
                    log(f"révision « {rev['sujet']} » : demande envoyée à l'admin")
                continue
            log(f"révision : {rev['genre']} « {rev['sujet']} »")
            accord = not agent.forfait_autorise()   # passée par la page Demandes : hors plafond du compte
            try:
                with agent.forfait(True), plafond.accord(accord), partages_du_compte(rev.get("compte_id")):
                    traiter_revision(kd, rev)   # forfait du compte, ou accord de l'admin
            except agent.OpusEnPause as e:
                opus_en_pause(e)
            except agent.PlafondAtteint as e:   # ce compte attend demain, les autres continuent
                log(f"révision {rev['id']} : {e}")
            except (LimiteAtteinte, ClaudeIndisponible, KDriveIndisponible, Interrompu):
                raise
            except Exception as e:
                # Plantage propre à CETTE révision (réponse inattendue, bogue) : les suivantes passent quand même,
                # et elle ne repart pas sur Opus à chaque tour : en erreur au bout de ESSAIS_MAX essais
                log(f"révision {rev['id']} : {e.__class__.__name__} : {e}")
                if db.compter_essai("revisions", rev["id"]) >= ESSAIS_MAX:
                    erreur = f"Erreur inattendue pendant la génération : {e.__class__.__name__} : {str(e)[:200]}"
                    if rev.get("retouche") and rev.get("contenu"):
                        db.finir_retouche(rev["id"], erreur=erreur, demande=rev["retouche"])
                    else:
                        db.maj_revision(rev["id"], "erreur", erreur=erreur)


# Compte « sur demande » : l'oral accepté par l'admin peut être noté ORAL_PAR_ACCORD fois, pas plus
ORAL_PAR_ACCORD = 3
ORAL_ACCORD_EPUISE = (f"L'admin a accepté cet oral pour {ORAL_PAR_ACCORD} passages, déjà notés. Pour le repasser "
                      "avec le jury, crée un nouvel oral (nouvelle demande à l'admin).")


def corriger_oraux():
    """Oraux blancs rendus : le jury (l'IA) note chaque réponse dictée, puis l'élève est prévenu.

    Même règle de forfait que la création : un compte « sur demande » dont l'oral a été accepté par l'admin
    a aussi sa note (c'est la même demande) ; un compte sans forfait ne peut pas être noté."""
    for rev in db.oraux_a_corriger():
        if ARRET.is_set() or not CLAUDE.disponible():
            return
        oral = dict(rev.get("oral") or {})
        if rev.get("compte_id") and not comptes.utilisable(comptes.trouver(rev["compte_id"])):
            db.maj_oral(rev["id"], {**oral, "statut": "erreur", "erreur": db.COMPTE_INACTIF})   # même accordé
            continue
        with comptes.pour(rev.get("compte_id")):
            if not agent.forfait_autorise() and not demandes_ia.accordee(rev):
                db.maj_oral(rev["id"], {**oral, "statut": "erreur", "erreur": SANS_FORFAIT})
                continue
            if not agent.forfait_autorise() and len(oral.get("passages") or []) >= ORAL_PAR_ACCORD:
                # Un seul oui de l'admin ne vaut pas des corrections à l'infini (Recommencer → Rendre en boucle)
                db.maj_oral(rev["id"], {**oral, "statut": "erreur", "erreur": ORAL_ACCORD_EPUISE})
                continue
            quoi = f"Oral blanc « {rev['sujet']} »"
            activite(f"{quoi} : le jury note")
            log(f"{quoi} : correction")
            accord = not agent.forfait_autorise()
            try:
                with agent.forfait(True), plafond.accord(accord):
                    correction = revision.corriger_oral(rev, oral.get("reponses") or {})
            except agent.PlafondAtteint as e:   # l'oral reste « à corriger » : noté demain
                log(f"oral {rev['id']} : {e}")
                continue
            except ErreurAgent as e:
                db.maj_oral(rev["id"], {**oral, "statut": "erreur", "erreur": f"Le jury n'a pas pu noter : {e}"})
                continue
            except (LimiteAtteinte, Interrompu):
                raise
            except ClaudeIndisponible as e:
                if not panne_sur("revisions", rev["id"], e):
                    raise
                db.maj_oral(rev["id"], {**oral, "statut": "erreur",
                                        "erreur": f"Le jury n'a pas pu noter : Claude Code s'arrête à chaque essai ({e})"})
                continue
            except Exception as e:
                log(f"oral {rev['id']} : {e.__class__.__name__} : {e}")
                if db.compter_essai("revisions", rev["id"]) >= ESSAIS_MAX:
                    db.maj_oral(rev["id"], {**oral, "statut": "erreur",
                                            "erreur": f"Erreur inattendue pendant la correction : {str(e)[:200]}"})
                continue
            le = dt.datetime.now(dt.timezone.utc).isoformat()
            oral.update(statut="corrige", correction=correction, corrige_le=le, erreur=None,
                        passages=(oral.get("passages") or []) + [{"le": le, "note": correction["note"]}])
            db.maj_oral(rev["id"], oral)
            memoire_ia.essayer(memoire_ia.apres_oral, rev, correction)   # ses points à revoir : sa mémoire les garde
            try:
                notifications.oral_corrige(rev, correction)
            except Exception as e:
                log(f"notification impossible : {e}")


def partages_du_compte(compte_id: int | None):
    """Un invité peut faire une fiche à partir des cours qu'on lui partage (publics, ou tous s'il a l'accès
    complet) : le worker les lit pour lui, en lecture seule. L'admin : ses cours, comme avant."""
    if compte_id is None or comptes.est_admin(comptes.trouver(compte_id)):
        return nullcontext()
    return db.partages()


def attend_opus(tache: str) -> bool:
    """Vrai si cette création doit attendre Opus, en pause jusqu'à son heure de reprise."""
    return modeles.obligatoire(tache) and modeles.attente_opus() is not None


def opus_en_pause(e):
    """Limite d'Opus pendant une création : la révision reste « en attente » jusqu'à la reprise (pas de Sonnet)."""
    reprise = e.reprise or modeles.attente_opus()
    if reprise is None or reprise <= modeles._maintenant():
        reprise = modeles._maintenant() + dt.timedelta(hours=1)
    modeles.marquer_indisponible("opus", reprise, "limite d'usage atteinte")
    log(f"{modeles.NOMS['opus']} en pause jusqu'à {reprise.astimezone():%H:%M} : les fiches attendent, le reste continue")


_essais_referentiel: Counter = Counter()   # (compte, année) → pannes de Claude de suite (comme `essais` en base)


def referentiels_en_attente():
    """Référentiels de formation demandés sur la page Matières : Claude les cherche (recherche web), un par un."""
    for f in db.formations_a_chercher():
        if ARRET.is_set() or not CLAUDE.disponible():
            return
        compte_id, niveau = f["compte_id"], f["niveau"]
        log(f"référentiel : {niveau} « {f['nom']} »")
        db.maj_formation(compte_id, niveau, statut="en_cours", erreur=None)
        with comptes.pour(compte_id):
            if not agent.forfait_autorise():
                db.maj_formation(compte_id, niveau, statut="erreur", erreur=SANS_FORFAIT)
                continue
            try:
                ref, modele = formations.chercher(niveau, f["nom"], db.matieres_par_annee(), db.titres_par_matiere(5))
            except ErreurAgent as e:
                db.maj_formation(compte_id, niveau, statut="erreur", erreur=f"Référentiel introuvable : {e}")
                continue
            except agent.PlafondAtteint as e:   # ce compte attend demain
                db.maj_formation(compte_id, niveau, statut="a_chercher")
                log(f"référentiel {niveau} : {e}")
                continue
            except (LimiteAtteinte, ClaudeIndisponible) as e:
                if isinstance(e, ClaudeIndisponible) and not isinstance(e, ClaudeDeconnecte):
                    _essais_referentiel[compte_id, niveau] += 1
                    if trop_d_essais(_essais_referentiel[compte_id, niveau]):
                        del _essais_referentiel[compte_id, niveau]
                        db.maj_formation(compte_id, niveau, statut="erreur",
                                         erreur=f"Claude Code s'arrête à chaque essai : {e}")
                        continue
                db.maj_formation(compte_id, niveau, statut="a_chercher")   # repris au retour de Claude
                raise
            _essais_referentiel.pop((compte_id, niveau), None)
            db.maj_formation(compte_id, niveau, statut="pret", referentiel=ref, modele=modele, erreur=None)
        log(f"référentiel prêt : {niveau} ({len(ref['matieres'])} matières)")


MATIERES_TAGS_PAR_TOUR = 3   # appels « tags » par tour du worker : les vieux cours s'étiquettent peu à peu


def etiqueter_en_attente():
    """Tags des cours classés jamais passés par l'IA (tags.py), une matière à la fois, pour les comptes qui ont
    le forfait Claude (les autres posent les leurs à la main sur la page du cours). Petit appel (Haiku) sur les
    titres et résumés, quelques matières par tour pour laisser passer les analyses."""
    faits = 0
    for g in db.matieres_a_etiqueter(200):
        if faits >= MATIERES_TAGS_PAR_TOUR or ARRET.is_set() or not CLAUDE.disponible():
            return
        with comptes.pour(g["compte_id"]):
            if not agent.forfait_autorise():
                continue
            docs = db.cours_a_etiqueter(g["niveau"], g["matiere"], tags.LOT)
            if not docs:
                continue
            vocab = [(t["tag"], t["n"]) for t in db.tags_matiere(g["niveau"], g["matiere"])]
            try:
                trouves = tags.proposer(g["niveau"], g["matiere"], docs, vocab)
            except agent.PlafondAtteint as e:   # ce compte attend demain, les autres continuent
                log(f"tags {g['matiere']} : {e}")
                continue
            except ErreurAgent as e:   # réponse illisible même par le modèle au-dessus : marqués passés, pas en boucle
                log(f"tags {g['matiere']} ({g['niveau']}) impossibles : {e}")
                trouves = {}
            db.tags_proposes(trouves, [d["id"] for d in docs])
            faits += 1
            log(f"tags : {g['matiere']} ({g['niveau']}), {len(docs)} cours")


SANS_FORFAIT = ("Ce compte n'a pas accès au forfait Claude de l'admin (« Aucun ») : les fiches, quiz et programmes "
                "demandent Claude. Demande à l'admin l'accès « Sur demande » ou « En autonomie ».")


def reclasser_en_attente():
    a_reclasser = db.a_reclasser(LOT * 4)  # peu coûteux : seulement du texte

    def pour_son_compte(doc):
        with comptes.pour(doc.get("compte_id")):
            reclasser(doc, db.matieres())

    en_parallele(a_reclasser, pour_son_compte,
                 lambda doc: f"Reclassement de « {doc['titre'] or doc['nom']} »")


def vider_corbeille(kd: KDrive):
    """Fichiers des documents supprimés sur le site : à la corbeille kDrive (déjà partis : on oublie)."""
    for kdrive_id in db.corbeille():
        if ARRET.is_set():
            return
        try:
            kd.delete(kdrive_id)
        except httpx.HTTPStatusError as e:   # panne (5xx) : KDriveIndisponible, réessayé au tour suivant
            if e.response.status_code != 404:   # refus durable (droits…) : inutile de réessayer chaque minute
                log(f"corbeille kDrive : fichier {kdrive_id} non supprimé ({e.response.status_code}), abandonné")
        db.corbeille_faite(kdrive_id)


def pdf_manquants(kd: KDrive):
    for rev in db.revisions_sans_pdf():
        copier_pdf(kd, rev)


def lire_inbox(kd: KDrive) -> list[dict]:
    inbox = list(parcourir(kd, INBOX_ID, []))
    KDRIVE.ok()
    trier_inbox(kd, inbox)
    if executer_choix(kd):
        inbox = list(parcourir(kd, INBOX_ID, []))
    return inbox


def indexer_si_calme():
    """Rien d'urgent : on indexe les passages (recherche, chat) ; sur la VM, sans Claude ni kDrive."""
    if not ETAT["reste"] and not ARRET.is_set():
        n = etape("index des documents", lambda: (index.indexer(20, arrete), index.vectoriser(128, arrete),
                                                  index.vectoriser_global(96, arrete)))
        # Lots pleins : il reste de l'index à faire, le worker ne s'endort pas 5 min entre deux tours
        ETAT["index_en_retard"] = bool(n) and (n[0] >= 20 or n[1] >= 128 or n[2] >= 96)


_disque = {"vu": float("-inf")}


def surveiller_disque():
    """Toutes les heures : disque presque plein → une notification aux admins (une par jour au plus)."""
    if time.monotonic() - _disque["vu"] < 3600:
        return
    _disque["vu"] = time.monotonic()
    effaces = nettoyer_cache() + kdrive_seul.elaguer()
    if effaces:
        log(f"cache des scans : {effaces} reste(s) d'anciens traitements effacé(s)")
    try:
        versions = db.eclaircir_versions_notes()   # historique des notes : vieilles versions éclaircies, sans plafond
        if versions:
            log(f"historique des notes : {versions} vieille(s) version(s) éclaircie(s)")
    except Exception as e:   # noqa: BLE001 — jamais bloquant pour la surveillance du disque
        log(f"historique des notes non éclairci : {e}")
    try:
        partis = supprimes.purger()   # « Récemment supprimés » : gardés 30 jours, puis partis pour de bon
        if partis:
            log(f"récemment supprimés : {partis} élément(s) de plus de 30 jours effacé(s)")
    except Exception as e:   # noqa: BLE001 — jamais bloquant pour la surveillance du disque
        log(f"récemment supprimés non purgés : {e}")
    try:
        db.incidents_nettoyer()   # pannes closes depuis plus de 90 jours
    except Exception as e:   # noqa: BLE001 — jamais bloquant pour la surveillance du disque
        log(f"vieux incidents non effacés : {e}")
    e = disque.etat()
    if e and not disque.a_signaler(e):
        # Place refaite (disque agrandi, ménage) : l'alerte encore en file ne part plus pour rien
        n = db.oublier_notifications("disque:", "disque de nouveau libre")
        if n:
            log(f"disque de nouveau libre : {n} alerte(s) en attente retirée(s)")
    if disque.a_signaler(e):
        log(e["phrase"])
        db.notifier(f"disque:{e['niveau']}:{dt.date.today()}", "💽 Disque de la VM presque plein"
                    if e["niveau"] == "critique" else "💽 Peu de place sur le disque", e["phrase"], "/etat/ressources")


CACHE_TEMPORAIRE = 86400        # téléchargement ou fusion en cours : toujours effacé à la fin, sauf plantage
CACHE_REPRISE = 30 * 86400      # morceaux transcrits, lecture d'un gros scan : gardés pour reprendre sans rappeler Claude


def _plus_recent(chemin: Path) -> float:
    """Dernière modification d'un dossier ou de l'un de ses fichiers."""
    try:
        recent = chemin.stat().st_mtime
        for f in chemin.rglob("*"):
            recent = max(recent, f.lstat().st_mtime)
        return recent
    except OSError:
        return time.time()


def nettoyer_cache(racine: Path = CACHE_DIR, maintenant: float | None = None) -> int:
    """Restes du cache des scans après un plantage ou un document retiré de l'inbox : effacés. Les copies d'un
    document en cours (moins d'un jour) et les morceaux déjà transcrits (moins de 30 jours) sont gardés.
    Renvoie le nombre d'éléments effacés."""
    maintenant = maintenant or time.time()
    if not racine.is_dir():
        return 0
    candidats = []
    for e in racine.iterdir():
        if e.name in ("kdrive", "vignettes") and e.is_dir():   # limités en taille (kdrive_seul, actualites.elaguer_vignettes)
            continue
        if e.name == "morceaux" and e.is_dir():
            candidats += [(m, CACHE_REPRISE) for m in e.iterdir()]
        elif e.name.startswith("decoupage-"):
            candidats.append((e, CACHE_REPRISE))
        else:
            candidats.append((e, CACHE_TEMPORAIRE))
    effaces = 0
    for chemin, age_max in candidats:
        if maintenant - _plus_recent(chemin) > age_max:
            if chemin.is_dir() and not chemin.is_symlink():
                shutil.rmtree(chemin, ignore_errors=True)
            else:
                chemin.unlink(missing_ok=True)
            effaces += 1
    return effaces


COPIE_KDRIVE = 3600        # « les deux » : copie de sauvegarde vers kDrive toutes les heures
_copie = {"le": float("-inf")}


def entretien_local(kd):
    """Fichiers sur la VM : corbeille vidée après 30 jours ; « les deux » : copie de Etudes/ sur kDrive.
    Une panne de kDrive ne gêne que la copie, jamais le travail sur la VM."""
    if not isinstance(kd, stockage_local.Local) or time.monotonic() - _copie["le"] < COPIE_KDRIVE:
        return
    _copie["le"] = time.monotonic()
    purges = kd.purger_corbeille()
    if purges:
        log(f"corbeille de la VM : {purges} élément(s) de plus de 30 jours effacé(s)")
    if reglages.stockage() != "les_deux" or not reglages.copie_kdrive_configuree():
        return
    try:
        n = kd.copier_vers_kdrive(KDrive.distant(), int(os.environ["KDRIVE_ETUDES_ID"]), ARRET)
        if n:
            log(f"copie kDrive : {n} fichier(s) copié(s)")
        db.etat_ecrire("copie_kdrive", json.dumps({"le": _iso(time.time()), "copies": n, "erreur": None}))
    except (KDriveIndisponible, httpx.HTTPError, OSError) as e:
        log(f"copie kDrive impossible, nouvel essai dans 1 h : {e}")
        db.etat_ecrire("copie_kdrive", json.dumps({"le": _iso(time.time()), "copies": 0, "erreur": str(e)[:200]}))


def tour(kd: KDrive, dernier_nettoyage: float) -> float:
    """Un passage du worker. Renvoie l'heure du dernier nettoyage de l'inbox."""
    etape("disque", surveiller_disque)
    # Ce tour = la file de fond : reclassements, rangements, puis les scans de l'inbox.
    # Oraux, fiches, quiz, campagnes, référentiels : fil prioritaire (fil_prioritaire), jamais derrière ce tour.
    # Comptes supprimés, désactivés ou expirés : leurs reclassements en file ne partent plus sur le forfait de l'admin
    etape("comptes inactifs", db.arreter_travaux_comptes_inactifs)
    # Cours coupés par l'admin (fonctions.py) : plus de dépôt analysé, rangé ni reclassé ; les fichiers attendent
    # dans l'inbox et la file reste en base (repris quand l'admin rallume). L'entretien du stockage continue.
    cours = fonctions.active("cours")
    if CLAUDE.disponible() and cours:
        etape("tags des cours", etiqueter_en_attente)   # fond : quelques matières par tour
    if cours and (CLAUDE.disponible() or not local.disponible()) and not ARRET.is_set() and not PAUSE.is_set():
        etape("reclassements", reclasser_en_attente)
    if not KDRIVE.disponible() or ARRET.is_set():
        indexer_si_calme()   # l'index ne dépend pas de kDrive : il avance même pendant une panne
        return dernier_nettoyage
    if cours:
        etape("rangement", ranger_en_attente, kd)
    if fonctions.active("revisions"):
        etape("PDF des révisions", pdf_manquants, kd)
    etape("corbeille kDrive", vider_corbeille, kd)
    etape("kDrive seul", kdrive_seul.entretien, kd, ETUDES_ID, racine, log, ARRET)   # pièces, notes, sauvegarde
    etape("test de restauration", restauration.entretien, kd, ETUDES_ID, log, ARRET)   # une fois par mois
    if not cours:
        ETAT["reste"] = False
        indexer_si_calme()
        if not ARRET.is_set():
            etape("entretien des fichiers de la VM", entretien_local, kd)
        return dernier_nettoyage
    inbox = etape("inbox", lire_inbox, kd)
    if inbox is not None:
        ETAT["inbox"] = frozenset(i["id"] for i in inbox)
    if (CLAUDE.disponible() or not local.disponible()) and not ARRET.is_set() and not STOP.is_set():
        etape("organisation des imports", comprendre_en_attente)
    ETAT["reste"] = False
    r = reglages_analyse()
    claude_ok = CLAUDE.disponible() and r["mode"] != "toujours"
    if inbox is not None and KDRIVE.disponible() and not ARRET.is_set() and not PAUSE.is_set():
        if claude_ok or r["mode"] != "jamais":  # sans Claude : OCR et modèle local sur la VM
            etape("analyses", lambda: analyser_inbox(kd, a_traiter(kd, inbox, sans_claude=not claude_ok),
                                                     r["mode"], claude_ok))
        if claude_ok and not ETAT["reste"] and not ARRET.is_set():
            etape("relectures par Claude", relire_avec_claude, kd)
    indexer_si_calme()
    if not ARRET.is_set():
        etape("entretien des fichiers de la VM", entretien_local, kd)
    if time.monotonic() - dernier_nettoyage > NETTOYAGE and KDRIVE.disponible() and not ARRET.is_set():
        etape("nettoyage", nettoyer_inbox, kd)
        return time.monotonic()
    return dernier_nettoyage


# --- Fil prioritaire : ce que quelqu'un attend devant l'écran ----------------------------------------------------
#
#   site ──NOTIFY claunote_travaux──▶ fil prioritaire : oraux → fiches/quiz/campagnes → référentiels   (tout de suite)
#                                     tour de fond     : reclassements → rangements → scans de l'inbox (dans l'ordre)
#
# Avant, tout passait dans le même tour : une fiche demandée pendant l'analyse de 200 scans attendait la fin du lot.
# Un seul fil prend ces travaux (personne d'autre ne lit leurs files) : pas de double traitement possible.
# Sans notification (connexion d'écoute perdue, demande d'une autre source), la file est relue chaque minute.

FIL_PRIORITAIRE = "prioritaire"
_FIL: contextvars.ContextVar[str] = contextvars.ContextVar("fil", default="")   # suivi par en_parallele (copie)
RELECTURE_PRIORITAIRE = 60


def tour_prioritaire(kd: KDrive):
    etape("comptes inactifs", db.arreter_travaux_comptes_inactifs)
    if not CLAUDE.disponible() or ARRET.is_set():
        return   # repris au retour de Claude (relecture de la file chaque minute)
    # Révisions ou Cours coupés par l'admin : la file attend en base, reprise quand il rallume
    if fonctions.active("revisions"):
        etape("oraux blancs", corriger_oraux)   # l'élève attend sa note devant l'écran : court, passe d'abord
        etape("révisions", revisions_en_attente, kd)
    if fonctions.active("cours"):
        etape("référentiels", referentiels_en_attente)


def ecouter_demandes():
    """Connexion à part, hors pool, à l'écoute du canal du site ; None si la base ne répond pas (relecture seule)."""
    try:
        ecoute = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10)
        ecoute.execute(sql.SQL("LISTEN {}").format(sql.Identifier(db.CANAL_TRAVAUX)))
        return ecoute
    except Exception as e:   # noqa: BLE001 — la relecture chaque minute prend le relais
        log(f"fil prioritaire : écoute du site impossible ({e.__class__.__name__}), relecture chaque minute")
        return None


def attendre_demande(ecoute, secondes: float = RELECTURE_PRIORITAIRE):
    """Dort jusqu'à une demande du site ou la fin du délai, en restant réveillable par l'arrêt (pas de 5 s près).
    Rend la connexion d'écoute, ou None si elle est perdue (rouverte au tour suivant)."""
    fin = time.monotonic() + secondes
    while not ARRET.is_set() and time.monotonic() < fin:
        if ecoute is None:
            ARRET.wait(min(5, max(0.0, fin - time.monotonic())))
            continue
        try:
            if any(True for _ in ecoute.notifies(timeout=min(5, max(0.0, fin - time.monotonic())), stop_after=1)):
                return ecoute
        except Exception:   # noqa: BLE001 — base redémarrée : on rouvrira l'écoute
            try:
                ecoute.close()
            except Exception:   # noqa: BLE001
                pass
            return None
    return ecoute


def fil_prioritaire(kd: KDrive):
    _FIL.set(FIL_PRIORITAIRE)   # son activité s'affiche à part (ETAT["prioritaire"])
    ecoute = None
    while not ARRET.is_set():
        if ecoute is None:
            ecoute = ecouter_demandes()
        try:
            tour_prioritaire(kd)
        except Exception as e:   # base coupée : ce fil doit survivre, personne d'autre ne fait les fiches
            log(f"fil prioritaire : {e.__class__.__name__} : {e}")
            erreurs.noter(e, "worker", "fil prioritaire")
        ecoute = attendre_demande(ecoute)
    if ecoute is not None:
        ecoute.close()


def actualites_boucle():
    """Flux RSS relevés toutes les 30 min et triés par l'IA, à côté du worker (ne retarde pas les analyses)."""
    try:
        actualites.initialiser()
    except Exception as e:
        log(f"actualités : sélection de départ impossible : {e}")
    while not ARRET.is_set():
        if fonctions.active("actualites"):   # coupée par l'admin : plus de relevé ni d'alerte (rien n'est effacé)
            etape("actualités", actualites.tour, CLAUDE.disponible)
        ARRET.wait(30)


# Chaque vérification est une connexion complète à Pronote : trop rapprochées, Pronote y voit une attaque et bloque
# Claunote. Jamais moins de 30 min (0 la coupe).
VERIF_MIN = 30
VERIF_PRONOTE = dt.timedelta(minutes=(lambda m: m and max(m, VERIF_MIN))(int(os.environ.get("PRONOTE_VERIF_MIN", "30") or 0)))
# Jour sans cours ni aujourd'hui ni demain (week-end, vacances, entreprise toute la journée) : une vérification
# toutes les 2 h suffit (un cours de demain modifié est quand même vu à 30 min près).
VERIF_CALME = dt.timedelta(minutes=int(os.environ.get("PRONOTE_VERIF_CALME_MIN", "120") or 0))
# Week-end : une vérification toutes les 4 h (de 6 h à 22 h) suffit, un cours de lundi modifié est vu le dimanche
VERIF_WEEKEND = dt.timedelta(minutes=int(os.environ.get("PRONOTE_VERIF_WEEKEND_MIN", "240") or 0))
VERIF_PRUDENCE = dt.timedelta(minutes=60)   # 2 jours après un blocage par Pronote
VERIF_ICAL = dt.timedelta(minutes=30)       # lien iCal de secours (un simple fichier, sans connexion)
VERIF_JOURNEE = (dt.time(6), dt.time(22))   # la nuit, rien ne bouge sur Pronote (la synchro des 3 h suffit)
VERIF_NOTES = dt.time(7, 12)                # les notes arrivent en général vers 7 h 10


def ecart_verification() -> dt.timedelta | None:
    """Temps entre deux vérifications : le réglage de l'admin (Configuration du site › Pronote), 30 min par défaut,
    jamais moins ; PRONOTE_VERIF_MIN=0 dans .env coupe les vérifications."""
    if not VERIF_PRONOTE:
        return None
    try:
        ecart = dt.timedelta(minutes=pronote.intervalle_verification(int(VERIF_PRONOTE.total_seconds() // 60)))
    except Exception:
        ecart = VERIF_PRONOTE
    try:
        if pronote.prudence():   # Pronote a bloqué Claunote ces 2 derniers jours : on lève le pied
            ecart = max(ecart, VERIF_PRUDENCE)
    except Exception:
        pass
    return ecart


def verification_due(maintenant: dt.datetime, derniere: dt.datetime | None, calme: bool = False) -> bool:
    """Vérification rapide de Pronote : toutes les 30 min (réglable) de 6 h à 22 h (toutes les 2 h au moins un jour
    calme, 4 h le week-end), plus une juste après 7 h 10 en semaine. La nuit, rien (la synchro complète suffit)."""
    ecart_reglage = ecart_verification()
    if not ecart_reglage:
        return False
    if derniere is None:
        return True
    notes = dt.datetime.combine(maintenant.date(), VERIF_NOTES, maintenant.tzinfo)
    if derniere < notes <= maintenant and maintenant.weekday() < 5:
        return True
    ecart = max(ecart_reglage, VERIF_CALME) if calme else ecart_reglage
    if maintenant.weekday() >= 5:
        ecart = max(ecart, VERIF_WEEKEND)
    return VERIF_JOURNEE[0] <= maintenant.time() < VERIF_JOURNEE[1] and maintenant - derniere >= ecart


def jour_calme(maintenant: dt.datetime, donnees: dict | None = None) -> bool:
    """Aucun cours au lycée aujourd'hui ni demain, d'après l'emploi du temps déjà relevé. Jour inconnu : pas calme
    (on vérifie comme d'habitude)."""
    d = emploi_du_temps._charger() if donnees is None else donnees
    for j in (maintenant.date(), maintenant.date() + dt.timedelta(days=1)):
        journee = emploi_du_temps.journee(j, d)
        if journee is None or journee["cours"]:
            return False
    return True


def decalage(rang: int, nb: int, ecart: dt.timedelta) -> dt.timedelta:
    """Départ de chaque compte étalé sur l'intervalle : avec 3 comptes et 30 min, le 1er à 0, le 2e à 10, le 3e à
    20 min. Les comptes ne tombent jamais tous à la même minute."""
    return ecart * rang / nb if nb > 1 else dt.timedelta(0)


def verification_boucle():
    """Cours modifiés et nouvelles notes de chaque compte relié, vérifiés à côté du worker (une longue analyse ne
    les retarde pas). Chaque compte a son rythme (jour calme d'après SON emploi du temps), décalé des autres, et une
    seule connexion à Pronote à la fois (cascade, voir pronote_libre)."""
    debut = dt.datetime.now(pronote.PARIS)   # la synchro complète du démarrage vient de tout relever
    dernieres: dict[int, dt.datetime] = {}
    icals: dict[int, dt.datetime] = {}
    while not ARRET.is_set():
        maintenant = dt.datetime.now(pronote.PARIS)
        try:
            relies = pronote.comptes_relies()
        except Exception:
            relies = [1]
        ecart = ecart_verification() or VERIF_PRONOTE or dt.timedelta(minutes=VERIF_MIN)
        for rang, compte_id in enumerate(relies):
            if _secours_ical(compte_id, maintenant, icals):
                continue
            # Départ décalé selon le rang du compte ; une synchro complète vient de passer : elle vaut une vérification
            derniere = max(dernieres.setdefault(compte_id, debut + decalage(rang, len(relies), ecart)),
                           _derniere_synchro(compte_id) or debut)
            if not (verification_due(maintenant, derniere)
                    and verification_due(maintenant, derniere, _calme(maintenant, compte_id))):
                continue
            if not pronote_libre():
                break   # un autre compte vient de se connecter : celui-ci passe dans 1 min au moins
            dernieres[compte_id] = maintenant
            qui = "" if compte_id == 1 else f" (compte {compte_id})"
            try:
                r = pronote.verifier(compte_id=compte_id)
                if r.get("connecte"):
                    noter_connexion_pronote()
                if r.get("connecte") and (r["changements"] or r["notes"] or r["erreurs"]):
                    log(f"pronote{qui} : {r['changements']} cours modifié(s), {r['notes']} nouvelle(s) note(s)"
                        + (f", erreurs : {r['erreurs']}" if r["erreurs"] else ""))
            except Exception as e:
                if not isinstance(e, pronote.PronoteEnPause):
                    noter_connexion_pronote()   # une connexion ratée a quand même frappé à la porte de Pronote
                log(f"pronote{qui} : vérification rapide impossible : {e}")
                if not isinstance(e, pronote.PronoteEnPause):
                    erreurs.noter(e, "worker", "vérification Pronote", compte_id)
        ARRET.wait(60)


def _derniere_synchro(compte_id: int) -> dt.datetime | None:
    try:
        return pronote.date_locale(db.etat_valeur(pronote.cle("pronote_synchro", compte_id)))
    except Exception:
        return None


def ical_du(maintenant: dt.datetime, derniere: dt.datetime | None) -> bool:
    """Lien iCal relu toutes les 30 min de 6 h à 22 h, toutes les 4 h le week-end (et tout de suite la première
    fois)."""
    ecart = max(VERIF_ICAL, VERIF_WEEKEND) if maintenant.weekday() >= 5 else VERIF_ICAL
    return derniere is None or (VERIF_JOURNEE[0] <= maintenant.time() < VERIF_JOURNEE[1]
                                and maintenant - derniere >= ecart)


def _pronote_indisponible(compte_id: int) -> bool:
    """Pronote en pause (il bloque Claunote), ou pas relié / déconnecté : le lien iCal prend le relais."""
    if pronote.pause(compte_id):
        return True
    try:
        return not pronote.Client(compte_id=compte_id).etat().get("connecte")
    except pronote.ErreurPronote:
        return False   # service arrêté : on ne sait pas, on ne change rien


def _secours_ical(compte_id: int, maintenant: dt.datetime, derniers: dict[int, dt.datetime]) -> bool:
    """Emploi du temps lu dans le lien iCal quand Pronote n'est pas utilisable. Vrai si c'est le cas (pas de
    vérification Pronote alors)."""
    try:
        if not ical.lien(compte_id) or not _pronote_indisponible(compte_id):
            return False
    except Exception:
        return False
    if ical_du(maintenant, derniers.get(compte_id)):
        derniers[compte_id] = maintenant
        qui = "" if compte_id == 1 else f" (compte {compte_id})"
        try:
            n = ical.synchroniser(compte_id)
            log(f"pronote{qui} : indisponible, emploi du temps lu dans le lien iCal ({n} cours)")
        except Exception as e:
            log(f"pronote{qui} : lien iCal illisible : {e}")
    return True


def _calme(maintenant: dt.datetime, compte_id: int = 1) -> bool:
    try:
        with db.pour_compte(compte_id):   # son emploi du temps à lui
            return jour_calme(maintenant)
    except Exception:
        return False


def cloudflare_boucle():
    """Supervision Cloudflare : une relève toutes les 15 min (2 requêtes HTTP, pas d'IA), seulement avec un jeton."""
    while not ARRET.is_set():
        try:
            if cloudflare.due(cloudflare.etat()):   # lit la base : une coupure ne doit pas arrêter ce fil
                cloudflare.tour()
        except Exception as e:
            log(f"cloudflare : relève impossible : {e}")
            erreurs.noter(e, "worker", "relève Cloudflare")
        ARRET.wait(60)


def arreter(signum, _frame):
    if not ARRET.is_set():
        log("arrêt demandé : je termine le travail en cours, puis je m'arrête")
    ARRET_DOCKER.set()
    ARRET.set()


def relancer(pourquoi: str, prioritaire: threading.Thread):
    """Réglages changés sur le site : le worker redémarre de lui-même pour les prendre (jeton, dossiers…).
    La fiche en cours est finie d'abord (sinon elle est perdue et refaite, sur le forfait). Ne redémarre pas si
    Docker demande l'arrêt pendant ce temps."""
    log(f"{pourquoi} : redémarrage du worker pour les appliquer, après le travail en cours")
    ARRET.set()
    prioritaire.join()
    if ARRET_DOCKER.is_set():
        return
    agent.interrompre(set(modeles.TACHES))   # tri des actualités en cours : refait au retour, pas fini dans le vide
    try:
        publier()
    except Exception as e:
        log(f"état non publié : {e}")
    db.fermer()
    os.execve(sys.executable, [sys.executable, "-m", "claunote.worker"], reglages.env_d_origine())


def attendre_stockage() -> bool:
    """Installation neuve : stockage pas encore réglé. On attend les réglages du site (assistant d'installation).
    Faux si le worker doit s'arrêter."""
    global INBOX_ID, ETUDES_ID
    signale = False
    while not reglages.stockage_pret():
        if not signale:
            log("stockage pas encore configuré : en attente des réglages du site (assistant d'installation)")
            signale = True
        if ARRET.wait(15):
            return False
        try:
            reglages.charger_dans_env()
        except Exception as e:
            log(f"réglages illisibles : {e}")
    ETUDES_ID, INBOX_ID = reglages.dossiers()
    agent.rafraichir_env()
    return True


def main():
    signal.signal(signal.SIGTERM, arreter)
    signal.signal(signal.SIGINT, arreter)
    erreurs.installer_crochets("worker")   # fil qui plante sans que rien ne le rattrape : noté aussi
    while True:  # au démarrage de la VM, la base peut mettre quelques secondes à accepter les connexions
        try:
            db.init()
            break
        except Exception as e:
            log(f"base de données pas encore prête ({e.__class__.__name__}), nouvel essai dans 5 s")
            if ARRET.wait(5):
                return
    reglages.charger_dans_env()   # la base répond maintenant : ses réglages passent avant le .env
    if not attendre_stockage():
        return
    version_reglages = db.etat_valeur("reglages_version")
    agent.journal = noter_appel
    try:
        CLAUDE.restaurer(json.loads(db.etat_valeur("service") or "{}").get("claude"))
    except ValueError:
        pass
    ETAT["demarre"] = _iso(time.time())
    kd = KDrive.from_env()
    log(f"worker : surveillance du dossier kDrive {INBOX_ID}, modèles : "
        + ", ".join(f"{t} → {m['actuel']}" for t, m in ((r["tache"], r) for r in modeles.tableau())))
    if os.environ.get("CLAUDE_MODEL"):
        log("CLAUDE_MODEL n'est plus utilisé : chaque tâche a son modèle (voir CLAUDE_MODELES dans .env.example)")
    threading.Thread(target=notifications.boucle, daemon=True, name="notifications").start()
    threading.Thread(target=actualites_boucle, daemon=True, name="actualites").start()
    threading.Thread(target=verification_boucle, daemon=True, name="pronote-verification").start()
    threading.Thread(target=cloudflare_boucle, daemon=True, name="cloudflare").start()
    threading.Thread(target=sante.boucle, args=(ARRET, log), daemon=True, name="sante").start()
    threading.Thread(target=battement, daemon=True, name="battement").start()
    threading.Thread(target=surveiller, daemon=True, name="surveillance").start()
    # Pas « daemon » : à l'arrêt, la fiche en cours se termine proprement (comme avant, dans le tour)
    prioritaire = threading.Thread(target=fil_prioritaire, args=(kd,), name=FIL_PRIORITAIRE)
    prioritaire.start()
    prochaine_synchro, dernier_nettoyage = 0.0, float("-inf")
    dernier_changement, inbox_vue = time.monotonic(), None
    while not ARRET.is_set():
        try:
            if db.etat_valeur("reglages_version") != version_reglages:
                relancer("réglages changés sur le site", prioritaire)
                continue
            etape("test de Claude", sonder_claude)
            prochaine_synchro = synchro_pronote(prochaine_synchro)
            dernier_nettoyage = tour(kd, dernier_nettoyage)
            if ETAT["reste"] or ETAT.get("index_en_retard") or ETAT.get("inbox") != inbox_vue:
                dernier_changement, inbox_vue = time.monotonic(), ETAT.get("inbox")
            attendre(delai(ETAT["reste"] and CLAUDE.disponible(), time.monotonic() - dernier_changement))
        except Exception as e:   # base coupée : sans ça ce fil mourait, et les autres faisaient croire que tout allait bien
            log(f"tour interrompu ({e.__class__.__name__}), nouvel essai dans 5 s : {e}")
            erreurs.noter(e, "worker", "tour de fond")
            ARRET.wait(5)
    prioritaire.join()
    publier()
    log("worker arrêté proprement")


if __name__ == "__main__":
    main()
