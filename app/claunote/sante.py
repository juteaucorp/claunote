"""Santé de la VM : processeur, mémoire, disque, conteneurs et temps de réponse des pages, sur la page État.

    worker, chaque minute ──► /proc (CPU, RAM, swap, charge) + disque + taille de la base ──► sante_mesures
    site, chaque page ──────► temps passé côté serveur, par route et par fenêtre de 5 min ──► sante_pages
    service maj, chaque min ► docker compose ps + docker stats ──► /maj/conteneurs.json
                                         │
    worker, chaque minute ◄──────────────┘ alertes (notification aux admins, une par genre toutes les 6 h) :
        · Actualités lente : ouverte en plus de SANTE_ACTUALITES_MS (2 000 ms) en moyenne sur 15 min
        · mémoire saturée : plus de SANTE_RAM_PCT (92 %) occupés pendant 10 min
        · processeur à fond : plus de SANTE_CPU_PCT (95 %) en moyenne sur 15 min
        · conteneur en panne : redémarre en boucle, « unhealthy » ou arrêté sur une erreur

Le conteneur lit /proc de la VM (Docker ne le cache pas) : ce sont bien les chiffres de toute la VM.
Le temps d'une page est celui du serveur (de la requête reçue à la réponse prête), sans le réseau ni Cloudflare.
"""
import datetime as dt
import json
import os
import threading
import time

from claunote import db, disque, maj

ACTUALITES = "/actualites"
ACTUALITES_MS = float(os.environ.get("SANTE_ACTUALITES_MS") or 2000)
RAM_PCT = float(os.environ.get("SANTE_RAM_PCT") or 92)
CPU_PCT = float(os.environ.get("SANTE_CPU_PCT") or 95)
ESPACE_ALERTES = 6 * 3600
FENETRE = 300                    # secondes : temps des pages regroupés par 5 min
CONTENEURS_MUET = 5 * 60         # /maj/conteneurs.json plus vieux : le service maj ne l'écrit plus
IGNOREES = ("/static/", "/generations", "/health", "/favicon")   # fichiers et appels de fond, pas des pages


# --- Mesures de la VM ----------------------------------------------------------------------------------

_cpu = {"avant": None}


def _lire_cpu() -> tuple[int, int] | None:
    """(temps actif, temps total) depuis le démarrage, en ticks, tous cœurs confondus."""
    try:
        with open("/proc/stat") as f:
            valeurs = [int(v) for v in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    inactif = valeurs[3] + (valeurs[4] if len(valeurs) > 4 else 0)   # idle + iowait
    total = sum(valeurs[:8])   # sans guest (déjà compté dans user)
    return total - inactif, total


def cpu_pct() -> float | None:
    """Occupation du processeur depuis l'appel précédent (le premier appel ne sait pas encore : None)."""
    maintenant = _lire_cpu()
    avant, _cpu["avant"] = _cpu["avant"], maintenant
    if not maintenant or not avant or maintenant[1] <= avant[1]:
        return None
    return round(100 * (maintenant[0] - avant[0]) / (maintenant[1] - avant[1]), 1)


def memoire() -> dict | None:
    try:
        with open("/proc/meminfo") as f:
            info = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in f if l.split()[1:2]}
    except (OSError, ValueError, IndexError):
        return None
    total = info.get("MemTotal") or 0
    if not total:
        return None
    utilisee = total - info.get("MemAvailable", info.get("MemFree", 0))
    return {"ram_mo": utilisee, "ram_total_mo": total, "ram_pct": round(100 * utilisee / total, 1),
            "swap_mo": info.get("SwapTotal", 0) - info.get("SwapFree", 0)}


def mesurer() -> dict:
    from claunote import ressources
    m = {"cpu": cpu_pct(), "charge": round(ressources.charge(), 2), "ram_pct": None, "ram_mo": None,
         "ram_total_mo": None, "swap_mo": None, "disque_libre_go": None, "base_mo": None}
    m.update(memoire() or {})
    d = disque.mesurer()
    if d:
        m["disque_libre_go"] = round(d["libre"] / disque.GO, 2)
    try:
        m["base_mo"] = round(float(db.taille_base_mo()), 1)
    except Exception:
        pass
    return m


# --- Conteneurs (écrits par le service maj, qui seul parle à Docker) -----------------------------------

def conteneurs(chemin=None) -> dict:
    """{le, frais, liste: [{service, etat, sante, statut, cpu, memoire, memoire_pct, probleme}]} ; liste vide si le
    service maj n'a encore rien écrit (image maj à reconstruire une fois)."""
    chemin = chemin or maj.DOSSIER / "conteneurs.json"
    try:
        brut = json.loads(chemin.read_text())
        age = time.time() - chemin.stat().st_mtime
    except (OSError, ValueError):
        return {"le": None, "frais": False, "liste": []}
    stats = {}
    for s in brut.get("stats") or []:
        stats[(s.get("Name") or "").lstrip("/")] = s
    # Éteints exprès depuis le site : un arrêt forcé par Docker (code 137) n'est pas une panne
    eteints = ("ollama", "lecture") if (maj.DOSSIER / maj.LOCAUX_ETEINTS).exists() else ()
    liste = []
    for c in brut.get("ps") or []:
        nom = c.get("Name") or ""
        s = stats.get(nom, {})
        memoire_ = (s.get("MemUsage") or "").split("/")[0].strip()
        etat = (c.get("State") or "").lower()
        sante = (c.get("Health") or "").lower()
        if c.get("Service") in ("permissions", "conversion") and etat == "exited" and int(c.get("ExitCode") or 0) == 0:
            continue   # tâches de démarrage (droits des volumes, passage à PostgreSQL 19) : arrêtées une fois finies
        probleme = None
        if etat == "restarting":
            probleme = "redémarre en boucle"
        elif sante == "unhealthy":
            probleme = "ne répond plus (unhealthy)"
        elif etat in ("exited", "dead") and int(c.get("ExitCode") or 0) != 0 and c.get("Service") not in eteints:
            probleme = f"arrêté sur une erreur (code {c.get('ExitCode')})"
        liste.append({"service": c.get("Service") or nom, "etat": etat, "sante": sante,
                      "statut": c.get("Status") or "", "cpu": s.get("CPUPerc"), "memoire": memoire_ or None,
                      "memoire_pct": s.get("MemPerc"), "probleme": probleme})
    liste.sort(key=lambda c: (c["probleme"] is None, c["service"]))
    return {"le": brut.get("le"), "frais": age < CONTENEURS_MUET, "liste": liste}


# --- Temps de réponse des pages (site) -----------------------------------------------------------------

class Chrono:
    """Temps des pages en mémoire, par route ; vidé en base toutes les 5 min (dans un fil à part, sans compte)."""

    def __init__(self, ecrire=None):
        self._verrou = threading.Lock()
        self._fenetre = self._debut(time.time())
        self._durees: dict[str, list[float]] = {}
        self._ecrire = ecrire or db.sante_pages_noter

    @staticmethod
    def _debut(t: float) -> float:
        return t - t % FENETRE

    def noter(self, chemin: str, ms: float, maintenant: float | None = None):
        maintenant = time.time() if maintenant is None else maintenant
        a_ecrire = None
        with self._verrou:
            if maintenant - self._fenetre >= FENETRE:
                a_ecrire, fenetre = self._durees, self._fenetre
                self._durees, self._fenetre = {}, self._debut(maintenant)
            self._durees.setdefault(chemin, []).append(ms)
        if a_ecrire:
            lignes = resumer(a_ecrire, fenetre)
            threading.Thread(target=self._ecrire_sans_planter, args=(lignes,), daemon=True).start()

    def _ecrire_sans_planter(self, lignes):
        try:
            self._ecrire(lignes)
        except Exception as e:   # une base occupée ne doit jamais gêner les pages
            print(f"santé : temps des pages non notés ({e})", flush=True)


def resumer(durees: dict[str, list[float]], fenetre: float) -> list[dict]:
    le = dt.datetime.fromtimestamp(fenetre, dt.timezone.utc)
    lignes = []
    for chemin, ms in durees.items():
        ms = sorted(ms)
        lignes.append({"le": le, "chemin": chemin[:200], "n": len(ms), "moyenne_ms": round(sum(ms) / len(ms), 1),
                       "p95_ms": round(ms[min(len(ms) - 1, int(0.95 * len(ms)))], 1), "max_ms": round(ms[-1], 1)})
    return lignes


def a_mesurer(chemin: str, methode: str) -> bool:
    return methode == "GET" and not chemin.startswith(IGNOREES)


# --- Alertes (worker) ----------------------------------------------------------------------------------

_alertes: dict[str, float] = {}


def _alerter(genre: str, titre: str, corps: str, maintenant: float | None = None) -> bool:
    maintenant = time.time() if maintenant is None else maintenant
    if maintenant - _alertes.get(genre, -1e12) < ESPACE_ALERTES:
        return False
    _alertes[genre] = maintenant
    db.notifier_compte(None, f"sante:{genre}:{int(maintenant)}", titre, corps, "/etat/ressources#sante")
    return True


def _secondes(ms: float) -> str:
    return f"{ms / 1000:.1f}".replace(".", ",") + " s"


def verifier(recentes: list[dict] | None = None, actualites: dict | None = None, conteneurs_: dict | None = None,
             maintenant: float | None = None) -> list[str]:
    """Genres d'alertes envoyées ce tour-ci."""
    envoyees = []
    actualites = db.sante_page(ACTUALITES, 15) if actualites is None else actualites
    if actualites.get("n") and (actualites.get("moyenne_ms") or 0) > ACTUALITES_MS:
        n = actualites["n"]
        if _alerter("actualites", "🐢 Actualités lente",
                    f"{_secondes(actualites['moyenne_ms'])} côté serveur en moyenne ({n} ouverture{'s' if n > 1 else ''} "
                    f"en 15 min, pire : {_secondes(actualites.get('max_ms') or 0)}). Détail sur État → Santé.", maintenant):
            envoyees.append("actualites")
    recentes = db.sante_recentes(15) if recentes is None else recentes
    ram = [m["ram_pct"] for m in recentes[-10:] if m.get("ram_pct") is not None]
    if len(ram) >= 10 and min(ram) > RAM_PCT:
        if _alerter("memoire", "🧠 Mémoire de la VM saturée",
                    f"Plus de {RAM_PCT:.0f} % de la mémoire occupés depuis 10 min ({ram[-1]:.0f} % maintenant). "
                    "Le site risque de ralentir : vois les conteneurs sur État → Santé.", maintenant):
            envoyees.append("memoire")
    cpu = [m["cpu"] for m in recentes if m.get("cpu") is not None]
    if len(cpu) >= 12 and sum(cpu) / len(cpu) > CPU_PCT:
        if _alerter("cpu", "🔥 Processeur de la VM à fond",
                    f"{sum(cpu) / len(cpu):.0f} % en moyenne depuis 15 min. Une analyse locale ou un conteneur "
                    "s'emballe ? Détail sur État → Santé.", maintenant):
            envoyees.append("cpu")
    conteneurs_ = conteneurs() if conteneurs_ is None else conteneurs_
    if conteneurs_.get("frais"):
        for c in conteneurs_["liste"]:
            if c["probleme"] and _alerter(f"conteneur:{c['service']}", f"🧩 Conteneur {c['service']} en panne",
                                           f"{c['service']} {c['probleme']} ({c['statut']}). "
                                           f"Sur la VM : docker compose logs --tail=80 {c['service']}", maintenant):
                envoyees.append(f"conteneur:{c['service']}")
    return envoyees


def tour():
    db.sante_noter(mesurer())
    verifier()


def boucle(arret: threading.Event, log=print):
    """Fil du worker : une mesure par minute, alertes, ménage des mesures de plus de 14 jours une fois par jour."""
    cpu_pct()   # premier point de comparaison du processeur
    purge = 0.0
    while not arret.wait(60):
        try:
            tour()
            if time.monotonic() - purge > 86400:
                purge = time.monotonic()
                db.sante_purger()
        except Exception as e:
            log(f"santé : mesure impossible ({e})")
            from claunote import erreurs
            erreurs.noter(e, "worker", "santé de la VM")


def vue() -> dict:
    """Pour la page État (admin) : dernière mesure, courbes 24 h, pages lentes, conteneurs, seuils."""
    serie = db.sante_serie(24)
    return {"derniere": db.sante_derniere(), "serie": serie, "pages": db.sante_pages_lentes(24),
            "actualites": db.sante_page(ACTUALITES, 24 * 60), "conteneurs": conteneurs(),
            "seuil_actualites": ACTUALITES_MS, "coeurs": _coeurs()}


def _coeurs() -> int:
    from claunote import ressources
    return ressources.coeurs()
