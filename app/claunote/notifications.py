"""Notifications push sur le téléphone, sans compte développeur payant (Web Push).

Le serveur signe chaque envoi avec sa clé VAPID (créée au premier démarrage, gardée en base)
et chiffre le message pour l'appareil ; Apple (ou Google) ne fait que le transmettre, sans
pouvoir le lire. Le téléphone reçoit donc les notifications même hors VPN : seule la VM a
besoin d'Internet pour les envoyer.

Ce qui part (une file en base, une clé par notification tirée du contenu, jamais d'un id Pronote ;
en plus, même titre + même texte en moins de 20 h = pas renvoyé, et plus de 3 d'un coup = un résumé) :
- une fois par jour à l'heure choisie, le rappel le plus utile : évaluation proche sans fiche,
  programme de campagne, de temps en temps la veille d'un cours (emploi du temps Pronote) ses flashcards
  ou sa fiche, flashcards à revoir, fiche à relire, ou nouveaux cours sans révision ;
- le matin d'une évaluation, un dernier rappel ;
- le dimanche, s'il y a du ménage à faire : révisions, flashcards et campagnes qui ne servent plus,
  à archiver (archivage.py ; jamais archivé sans toi) ;
- tout de suite : révision prête, nouveau contrôle annoncé sur Pronote, documents des profs,
  cours de la semaine modifié (salle, prof, annulé…) et nouvelle note (alertes.py, vérifié environ toutes les
  30 min en journée), actualités importantes des sujets suivis (actualites.py).
Rien ne part pendant les heures de silence : la file attend le matin, sauf les alertes 🚨 Actualités
(réglage « Alertes graves même la nuit », activé par défaut).
Calé sur l'emploi du temps Pronote (emploi_du_temps.py) : rien ne sonne pendant un cours ni au travail
(heures « Dispensé » en alternance), la file attend la pause, midi ou la fin de journée ; le rappel du jour
part à la sortie des cours. Seules les urgentes passent quand même : le matin d'un contrôle, un cours modifié,
les alertes graves des actualités, le disque plein.
"""
import datetime as dt
import json
import os
import socket
import time
from urllib.parse import urlencode, urlsplit

from py_vapid import Vapid02 as Vapid
from py_vapid.utils import b64urlencode
from cryptography.hazmat.primitives import serialization
from pywebpush import WebPushException, webpush

from claunote import archivage, db, journal, emploi_du_temps, points_faibles, profil, pronote, reseau, revision, saisie

PARIS = pronote.PARIS
CONTACT = os.environ.get("CLAUNOTE_PUSH_CONTACT") or "mailto:claunote@example.com"
DUREE_VIE = 12 * 3600   # Apple/Google gardent le message 12 h si le téléphone est éteint
# « high » : Apple livre tout de suite. En « normal », il passe en priorité basse (5) : l'iPhone en veille
# garde les messages et les sort d'un coup au prochain réveil réseau (un « Envoyer un test », par ex.).
# Claunote n'envoie déjà que l'important, donc tout part en « high ».
URGENCE = "high"
INTERVALLE = 30         # secondes entre deux tours de la boucle
MAX_PAR_TOUR = 3        # au-delà, les notifications du tour partent en un seul résumé
DEFAUT = {"heure": "18:00", "silence_debut": "22:00", "silence_fin": "07:30",
          "rappel": True, "pronote": True, "revisions": True, "actualites": True, "securite": True,
          "edt": True, "alertes_nuit": True}
# Partent même en cours ou au travail : elles n'ont plus de sens plus tard (edt: un cours de la semaine modifié)
URGENTES = ("jour:", "edt:", "actu-alerte:", "actu-parc:", "disque:", "test-verrouille:")
# Jamais fondues dans le résumé « N nouveautés » : à 7 h 30, la file de la nuit (Pronote, imports…) partait d'un
# bloc et noyait « L'essentiel » ou le rappel du jour dans un titre sans contenu
SEULES = ("actu-jour:", "actu-lot:", "rappel:")
# Passent même pendant le silence de nuit (réglage « alertes_nuit », activé par défaut) : les alertes 🚨 Actualités,
# et le test « écran verrouillé », demandé exprès
NUIT = ("actu-alerte:", "actu-parc:", "test-verrouille:")
# Rappels de l'admin d'origine, envoyés aussi aux autres admins : chacun peut les couper pour lui (réglage « rappel »)
RAPPELS = ("rappel:", "jour:", "archivage:")
PRETE = {"fiche": "Fiche prête", "quiz": "Quiz prêt", "cartes": "Flashcards prêtes", "plan": "Plan de révision prêt",
         "examen": "Épreuve blanche prête", "oral": "Oral blanc prêt : le jury t'attend"}
# Chaque réglage ne sert qu'avec le droit qui va avec (au moins un) : sans « Scolarité », rien de Pronote
#   rappel ──► reviser        pronote, edt ──► agenda (Scolarité)        revisions ──► reviser
#   actualites, alertes_nuit ──► actualites            (l'admin a tout ; silence et heures : pour tous)
REGLAGES_DROITS = {"rappel": ("reviser",), "pronote": ("agenda",), "edt": ("agenda",), "revisions": ("reviser",),
                   "actualites": ("actualites",), "alertes_nuit": ("actualites",)}
# Les notifications de chaque droit, par début de clé : un compte qui a perdu le droit ne les reçoit plus
CLES_DROITS = (
    (("edt:", "note:", "nouvelle:", "documents:", "pronote-expire:", "pronote-bloque:", "jour:"), ("agenda",)),
    (("rappel:", "revision:", "oral:", "campagne:", "archivage:"), ("reviser",)),
    (("actu:", "actu-alerte:", "actu-jour:", "actu-incident:", "actu-parc:", "actu-lot:"), ("actualites",)),
    (("import:", "sensible:", "decoupage:"), ("deposer", "organiser")),
)
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
JOURS_LONGS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def log(msg: str):
    journal.ecrire("notifications", msg)


# --- Clé VAPID et réglages ----------------------------------------------------

def vapid() -> Vapid:
    pem = db.etat_valeur("vapid_prive")
    if not pem:
        v = Vapid()
        v.generate_keys()
        pem = db.etat_initialiser("vapid_prive", v.private_pem().decode())
    return Vapid.from_pem(pem.encode())


def cle_publique() -> str:
    """applicationServerKey donnée au navigateur pour s'abonner."""
    brut = vapid().public_key.public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint)
    return b64urlencode(brut)


_COMPTE = object()


def _cle_preferences(compte_id) -> str:
    """Réglages de chaque compte. Ceux de l'admin d'origine (et du worker, qui ne travaille pour personne)
    gardent leur ancienne clé ; un invité ne peut plus changer les heures de silence de l'admin."""
    if compte_id is _COMPTE:
        compte_id = db.compte_actuel()
    return "notifications" if compte_id in (None, 1) else f"notifications:{int(compte_id)}"


def preferences(compte_id=_COMPTE) -> dict:
    """Réglages du compte de la requête (ou de `compte_id` ; None : l'admin d'origine)."""
    try:
        return {**DEFAUT, **json.loads(db.etat_valeur(_cle_preferences(compte_id)) or "{}")}
    except ValueError:
        return dict(DEFAUT)


def enregistrer_preferences(p: dict, compte_id=_COMPTE):
    db.etat_ecrire(_cle_preferences(compte_id), json.dumps({k: p[k] for k in DEFAUT if k in p}))


def _compte(compte) -> dict | None:
    """Le compte (dict) ; None = l'admin d'origine ou le worker, qui a tout."""
    from claunote import comptes   # import tardif : comptes importe agent, qui importe beaucoup
    if compte is None or isinstance(compte, dict):
        return compte
    return None if int(compte) == 1 else comptes.trouver(int(compte))


def _a_un_droit(compte: dict | None, droits: tuple[str, ...]) -> bool:
    from claunote import comptes, fonctions
    if compte is None:   # l'admin d'origine ou le worker : tous les droits, sauf ceux d'une fonctionnalité coupée
        return any(not fonctions.droit_coupe(d) for d in droits)
    return any(comptes.peut(compte, d) for d in droits)


def reglages_permis(compte=None) -> dict[str, bool]:
    """Quels réglages ont un sens pour ce compte (dict, id ou None pour l'admin d'origine)."""
    k = _compte(compte)
    return {r: _a_un_droit(k, d) for r, d in REGLAGES_DROITS.items()}


def autorisee(cle: str, compte=None) -> bool:
    """Ce compte a-t-il encore le droit qui va avec cette notification ? (sinon elle ne part pas)"""
    for prefixes, droits in CLES_DROITS:
        if cle.startswith(prefixes):
            return _a_un_droit(_compte(compte), droits)
    return True


def effectives(p: dict, compte=None) -> dict:
    """Les réglages, éteints là où le compte n'a pas le droit qui va avec."""
    permis = reglages_permis(compte)
    return {**p, **{r: bool(p.get(r)) and ok for r, ok in permis.items()}}


def _heure(texte: str) -> dt.time:
    try:
        return dt.time.fromisoformat(texte)
    except ValueError:
        return dt.time(18)


def en_silence(maintenant: dt.datetime, p: dict) -> bool:
    debut, fin, t = _heure(p["silence_debut"]), _heure(p["silence_fin"]), maintenant.time()
    if debut == fin:
        return False
    return debut <= t or t < fin if debut > fin else debut <= t < fin


# --- Envoi ------------------------------------------------------------------

def badge() -> int:
    """Pastille sur l'icône de l'appli : flashcards du jour + évaluations de la semaine."""
    return db.nb_cartes_a_revoir(nouvelles_max=profil.nouvelles_max()) + db.nb_evaluations_proches()


def adresse_push_sure(endpoint: str) -> bool:
    """L'adresse d'un abonnement vient du navigateur, donc de n'importe qui : https vers un hôte public seulement, sinon
    « Envoyer un test » ferait appeler Ollama ou la base par le site. Un nom introuvable passe (DNS en panne un
    instant) : reseau.SessionInternet revérifie à chaque envoi."""
    try:
        u = urlsplit(endpoint)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            return False
        infos = socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return True
    except (ValueError, TypeError, AttributeError):   # adresse illisible, ou pas un texte
        return False
    return all(reseau.adresse_publique(i[4][0]) for i in infos)


def envoyer(abo: dict, charge: dict) -> str | None:
    """None si c'est parti, « expire » si l'appareil s'est désabonné, sinon l'erreur (sans le texte de la réponse :
    il va dans le journal, l'erreur s'affiche au compte)."""
    try:
        with reseau.SessionInternet() as session:
            webpush({"endpoint": abo["endpoint"], "keys": {"p256dh": abo["p256dh"], "auth": abo["auth"]}},
                    json.dumps(charge), vapid_private_key=vapid(), vapid_claims={"sub": CONTACT},
                    ttl=DUREE_VIE, timeout=15, headers={"Urgency": URGENCE}, requests_session=session)
        return None
    except WebPushException as e:
        code = e.response.status_code if e.response is not None else None
        if code in (404, 410):
            return "expire"
        log(f"envoi refusé : {e.message}"[:500])
        return f"{code} {e.response.reason or ''}".strip() if code else str(e.message)[:300]
    except Exception as e:
        return str(e)[:300]


ICI = object()


def envoyer_a_tous(titre: str, corps: str, url: str, tag: str = "", compte_id=ICI) -> tuple[int, list[str]]:
    """Envoie sur chaque appareil abonné du compte ; oublie ceux qui ne répondent plus.

    `compte_id` : None pour les admins (alertes de sécurité, Pronote) ; par défaut, le compte de la requête
    (ou les admins pour le worker, qui ne travaille pour personne en particulier)."""
    if compte_id is ICI:
        compte_id = db.compte_actuel()
    try:
        with db.pour_compte(compte_id or 1):   # sa pastille à lui : ses cartes et ses contrôles
            pastille = badge()
    except Exception:
        pastille = 0
    charge = {"titre": titre, "corps": corps, "url": url, "tag": tag, "badge": pastille}
    envoyes, erreurs = 0, []
    for abo in db.abonnements_de(compte_id):
        if compte_id is None and tag.startswith(RAPPELS) and not preferences(abo.get("compte_id"))["rappel"]:
            continue
        erreur = envoyer(abo, charge)
        if erreur == "expire":
            db.retirer_abonnement(abo["endpoint"])
            log(f"appareil désabonné retiré : {abo['appareil'] or abo['endpoint'][:40]}")
        elif erreur:
            erreurs.append(erreur)
        else:
            envoyes += 1
    return envoyes, erreurs


def _avec_edt(p: dict) -> bool:
    """Notifications calées sur l'emploi du temps : réglage du compte, et Scolarité pas coupée par l'admin."""
    from claunote import fonctions
    return bool(p.get("edt", True)) and fonctions.active("scolarite")


def _occupe(maintenant: dt.datetime, compte_id, p: dict) -> bool:
    """En cours ou au travail d'après SON emploi du temps Pronote (s'il a relié Pronote et gardé le réglage)."""
    if not _avec_edt(p):
        return False
    occupe, _ = emploi_du_temps.occupation(maintenant, emploi_du_temps._charger(compte_id))
    return bool(occupe)


def vider_file(maintenant: dt.datetime):
    """Chaque compte a ses heures de silence et son emploi du temps (son Pronote à lui).

    Avant, le silence et les cours de l'admin retenaient aussi les notifications des invités."""
    par_compte: dict = {}
    for n in db.reserver_notifications():   # chaque compte reçoit les siennes (None : les admins)
        par_compte.setdefault(n.get("compte_id"), []).append(n)
    for compte_id, file in par_compte.items():
        # Sans le droit qui va avec (Scolarité, Réviser, Actualités…), elle ne part pas : rien de Pronote sans Pronote
        interdites = [n for n in file if not autorisee(n["cle"], compte_id)]
        for n in interdites:
            db.maj_notification(n["id"], "ignore", "pas le droit qui va avec")
        file = [n for n in file if n not in interdites]
        if not file:
            continue
        p = effectives(preferences(None if compte_id in (None, 1) else compte_id), compte_id)
        if en_silence(maintenant, p):
            # Ses heures de silence à lui : elles attendent, sauf les alertes 🚨 s'il les veut aussi la nuit
            passe = [n for n in file if p.get("alertes_nuit", True) and nuit(n["cle"])]
            db.remettre_en_attente([n["id"] for n in file if n not in passe])
            if passe:
                _vider(passe, compte_id)
            continue
        if _occupe(maintenant, compte_id, p):   # en cours ou au travail : seules les urgentes partent
            db.remettre_en_attente([n["id"] for n in file if not urgente(n["cle"])])
            file = [n for n in file if urgente(n["cle"])]
        if file:
            _vider(file, compte_id)


def raison_attente(maintenant: dt.datetime, p: dict | None = None, compte_id=_COMPTE) -> str:
    """Pourquoi une notification est encore « en attente », en clair (page Notifications)."""
    p = p or preferences(compte_id)
    if en_silence(maintenant, p):
        return f"à {p['silence_fin']} (silence)"
    if _occupe(maintenant, None if compte_id is _COMPTE else compte_id, p):
        return "après le cours"
    return "dans un instant"


def nuit(cle: str) -> bool:
    return any(cle.startswith(p) for p in NUIT)


def urgente(cle: str) -> bool:
    return any(cle.startswith(p) for p in URGENTES)


def seule(cle: str) -> bool:
    return urgente(cle) or any(cle.startswith(p) for p in SEULES)


def _vider(file: list[dict], compte_id: int | None):
    # Une urgente (alerte d'actualité, cours modifié…), « L'essentiel » ou le rappel du jour part toujours seul,
    # jamais noyé dans un résumé
    urgentes = [n for n in file if seule(n["cle"])]
    file = [n for n in file if not seule(n["cle"])]
    _envoyer(urgentes, compte_id)
    if len(file) > MAX_PAR_TOUR:  # une rafale (synchro, import…) = une seule notification résumée
        envoyes, erreurs = envoyer_a_tous(
            f"{len(file)} nouveautés sur Claunote", " · ".join(n["titre"] for n in file)[:300], "/notifications",
            "resume", compte_id=compte_id)
        statut, erreur = ("envoye", None) if envoyes or not erreurs else ("erreur", " ; ".join(erreurs))
        for n in file:
            db.maj_notification(n["id"], statut, erreur)
        log(f"{len(file)} notifications regroupées en une : {statut}")
        return
    _envoyer(file, compte_id)


def _envoyer(file: list[dict], compte_id: int | None):
    for n in file:
        envoyes, erreurs = envoyer_a_tous(n["titre"], n["corps"], n["url"], n["cle"], compte_id=compte_id)
        if envoyes or not erreurs:
            db.maj_notification(n["id"], "envoye")
            log(f"envoyée : {n['titre']}" if envoyes else f"aucun appareil abonné pour : {n['titre']}")
        else:
            db.maj_notification(n["id"], "erreur", " ; ".join(erreurs))
            log(f"échec : {n['titre']} : {erreurs[0]}")


# --- Ce qu'on propose ---------------------------------------------------------

def _quand(jours: int) -> str:
    return "aujourd'hui" if jours <= 0 else "demain" if jours == 1 else f"dans {jours} jours"


def _cartes(n: int) -> str:
    return f"{n} flashcard{'s' if n > 1 else ''} à revoir (~{max(1, round(n * 12 / 60))} min)"


def _a_revoir(d: dict) -> str:
    """« 5 flashcards et 3 points de tes fiches à revoir (~2 min) » : les points sont ceux que tu as oubliés."""
    c, p = d.get("cartes") or 0, d.get("points") or 0
    if not p:
        return _cartes(c)
    bouts = ([f"{c} flashcard{'s' if c > 1 else ''}"] if c else []) + [f"{p} point{'s' if p > 1 else ''} de tes fiches"]
    return " et ".join(bouts) + f" à revoir (~{max(1, round((c + p) * 12 / 60))} min)"


AVANCE_JOURS = 7   # une même matière n'est proposée « avant le cours » qu'une fois par semaine


def avant_les_cours(aujourd_hui: dt.date) -> tuple[str, str, str] | None:
    """Parfois, la veille d'un cours : revoir les flashcards ou la fiche de cette matière.

    Une matière à la fois, au plus une fois par semaine chacune ; seulement si l'emploi du temps est connu."""
    if not _avec_edt(preferences()):
        return None
    try:
        a = emploi_du_temps.avant_les_cours(aujourd_hui)
        deja = json.loads(db.etat_valeur(db.cle_du_compte("avance_proposees")) or "{}")
    except Exception as e:
        log(f"révisions avant les cours impossibles : {e}")
        return None
    if not a or not a["suggestions"]:
        return None
    limite = (aujourd_hui - dt.timedelta(days=AVANCE_JOURS)).isoformat()
    for s in a["suggestions"]:
        if deja.get(s["matiere"], "") > limite:
            continue
        deja = {m: j for m, j in deja.items() if j > limite} | {s["matiere"]: aujourd_hui.isoformat()}
        db.etat_ecrire(db.cle_du_compte("avance_proposees"), json.dumps(deja))
        ecart = (a["date"] - aujourd_hui).days
        quand = "Demain" if ecart == 1 else JOURS_LONGS[a["date"].weekday()].capitalize()
        bouts = []
        if s["cartes"]:
            bouts.append(_cartes(s["cartes"]))
        if s["fiche"]:
            bouts.append(f"ta fiche « {s['fiche']['sujet']} » à relire")
        url = f"/cartes/session?paquet={s['paquet']}" if s["cartes"] and s["paquet"] else f"/revision/{s['fiche']['id']}"
        return (f"{quand} : {s['matiere']} à {s['debut']:%H:%M}", "Avant le cours : " + " et ".join(bouts) + ".", url)
    return None


def _points_faibles() -> tuple[str, str, str] | None:
    """La notion la plus ratée du compte du rappel (points_faibles.py), jamais bloquant pour le rappel."""
    compte_id = db.compte_actuel()
    if not compte_id:
        return None
    try:
        return points_faibles.pour_rappel(compte_id)
    except Exception:   # noqa: BLE001 — le rappel part quand même, sans cette ligne
        return None


def rappel_du_jour(aujourd_hui: dt.date) -> tuple[str, str, str] | None:
    """Le rappel quotidien le plus utile : (titre, texte, page à ouvrir), ou None s'il n'y a rien."""
    evals = [(e, (e["le"].astimezone(PARIS).date() - aujourd_hui).days)
             for e in db.evenements_a_venir("evaluation", 8, a_faire=True)]
    detail = db.a_revoir_detail(nouvelles_max=profil.nouvelles_max())   # flashcards + points de fiches oubliés
    dues = detail["cartes"] + detail["points"]
    sans_fiche = [(e, j) for e, j in evals if not e["revision_id"]]
    if sans_fiche:
        e, j = sans_fiche[0]
        suite = f" Et {_a_revoir(detail)}." if dues else ""
        return (f"Contrôle de {e['matiere']} {_quand(j)}",
                f"Pas encore de fiche : touche pour que je la prépare avec tes cours.{suite}", "/")
    campagne = db.campagne_du_jour(aujourd_hui)
    if campagne:
        jour = next((j for j in revision.jours_programme(campagne["programme"], campagne["faits"])
                     if j["date"] == aujourd_hui), None)
        reste = [t for t in jour["taches"] if not t["fait"]] if jour else []
        if reste:
            quoi = " · ".join(f"{t['matiere']} ({t['duree']} min)" for t in reste[:3])
            suite = f" Et {_a_revoir(detail)}." if dues else ""
            return f"{campagne['titre']} : programme du jour", quoi + "." + suite, f"/campagne/{campagne['id']}"
    avance = avant_les_cours(aujourd_hui)
    if avance:
        return avance
    proches = [(e, j) for e, j in evals if j <= 3 and e["revision_statut"] == "pret"]
    if dues:
        suite = f" · {proches[0][0]['matiere']} {_quand(proches[0][1])} : ta fiche est prête." if proches else ""
        titre = "Ce que tu as oublié revient" if detail["points"] and not detail["cartes"] else "Réviser maintenant"
        return titre, _a_revoir(detail) + suite, "/cartes/session"
    if proches:
        e, j = proches[0]
        return (f"Contrôle de {e['matiere']} {_quand(j)}", "Relis ta fiche, 5 minutes suffisent.",
                f"/revision/{e['revision_id']}")
    faible = _points_faibles()
    if faible:
        return faible
    nouveaux = db.nouveaux_cours_sans_revision()
    if nouveaux:
        m, n = nouveaux["matiere"], nouveaux["n"]
        return (f"Nouveaux cours en {m}",
                f"{n} cours cette semaine : je t'en fais des flashcards pour les retenir ?",
                "/reviser?" + urlencode({"matiere": m, "genre": "cartes"}))
    return None


def planifier(maintenant: dt.datetime):
    """Ajoute à la file les rappels du jour quand c'est l'heure (une seule fois par jour). Une étape en panne est
    notée et n'empêche ni les autres, ni l'envoi de la file."""
    for etape in (_planifier_admin, planifier_invites, proposer_archivage):
        try:
            etape(maintenant)
        except Exception as e:
            log(f"rappels impossibles ({etape.__name__}) : {e}")
            from claunote import erreurs
            erreurs.noter(e, "worker", "notifications")


def _planifier_admin(maintenant: dt.datetime):
    p = preferences()
    jour = maintenant.date()
    if p["rappel"] and maintenant >= moment_rappel(jour, p) and not db.notification_connue(f"rappel:{jour}"):
        with db.pour_compte(1):   # ses cartes, ses campagnes et ses cours : pas ceux des autres comptes
            r = rappel_du_jour(jour)
        if r:
            db.notifier(f"rappel:{jour}", *r)
        else:
            db.notifier(f"rappel:{jour}", "Rien à proposer aujourd'hui", statut="ignore")
    if p["rappel"] and maintenant.time() >= _heure(p["silence_fin"]):
        with db.pour_compte(1):   # ses contrôles à lui : chaque invité a les siens (planifier_invites)
            du_jour = _controles_du_jour(maintenant)
        for n in du_jour:
            db.notifier(*n)


def _controles_du_jour(maintenant: dt.datetime) -> list[tuple[str, str, str, str]]:
    """(clé, titre, texte, page) des contrôles d'aujourd'hui pas encore passés, pour le rappel du matin.

    Un contrôle annoncé dans le travail à faire n'a pas d'heure (minuit) : rappelé le matin seulement, et pas si
    l'emploi du temps donne déjà l'heure du même contrôle."""
    sortie = []
    du_jour = [(e, e["le"].astimezone(PARIS)) for e in db.evenements_a_venir("evaluation", 1, meme_passes=True, a_faire=True)]
    du_jour = [(e, le) for e, le in du_jour if le.date() == maintenant.date()]
    avec_heure = {e["matiere"] for e, le in du_jour if le.time() != dt.time(0)}
    for e, le in du_jour:
        if le.time() == dt.time(0):
            if maintenant.hour >= 12 or e["matiere"] in avec_heure:
                continue
            quand = "aujourd'hui"
        elif le > maintenant:
            quand = f"aujourd'hui à {le:%H:%M}"
        else:
            continue
        sortie.append((f"jour:{e['matiere']}:{le:%Y-%m-%dT%H:%M}", f"{e['matiere']} {quand}",
                       "Un dernier coup d'œil à ta fiche ?" if e["revision_id"] else e["titre"],
                       f"/revision/{e['revision_id']}" if e["revision_id"] else "/agenda"))
    return sortie


def planifier_invites(maintenant: dt.datetime):
    """Le rappel du jour de chaque invité abonné, à son heure et calé sur SON emploi du temps : ses flashcards,
    ses campagnes, ses contrôles Pronote s'il a relié le sien. Plus un rappel le matin d'un contrôle.

    Avant, seul l'admin d'origine en recevait. Les autres admins reçoivent déjà ceux de l'admin d'origine."""
    jour = maintenant.date()
    for compte in db.comptes():
        i = compte["id"]
        if i == 1 or compte.get("role") == "admin" or not compte.get("actif"):
            continue
        brut = preferences(i)
        p = effectives(brut, compte)
        # Le matin d'un contrôle : avec le rappel, mais il vient de Pronote (droit Scolarité, même sans Réviser)
        p["controle"] = bool(brut["rappel"]) and reglages_permis(compte)["pronote"]
        if not (p["rappel"] or p["controle"]) or not db.abonnements_de(i):
            continue
        try:
            with db.pour_compte(i):   # ses cartes, ses cours et son Pronote à lui
                _planifier_compte(maintenant, jour, i, p)
        except Exception as e:
            log(f"rappel du compte {i} impossible : {e}")


def _planifier_compte(maintenant: dt.datetime, jour: dt.date, i: int, p: dict):
    cle = f"rappel:{jour}@{i}"
    if p["rappel"] and maintenant >= moment_rappel(jour, p) and not db.notification_connue(cle):
        r = rappel_du_jour(jour)
        if r:
            db.notifier_compte(i, cle, *r)
        else:
            db.notifier_compte(i, cle, "Rien à proposer aujourd'hui", statut="ignore")
    if p.get("controle", True) and maintenant.time() >= _heure(p["silence_fin"]):
        for cle, *n in _controles_du_jour(maintenant):
            db.notifier_compte(i, f"{cle}@{i}", *n)


DIMANCHE = 6


def moment_rappel(jour: dt.date, p: dict | None = None) -> dt.datetime:
    """L'heure choisie ; calée sur l'emploi du temps, plus tôt si les cours finissent avant."""
    p = p or preferences()
    if _avec_edt(p):
        return emploi_du_temps.heure_rappel(jour, _heure(p["heure"]))[0]
    return dt.datetime.combine(jour, _heure(p["heure"]), PARIS)


def proposer_archivage(maintenant: dt.datetime):
    """Le dimanche, une fois par compte, à SON heure s'il a gardé SON rappel : le ménage proposé, s'il y a assez à
    ranger pour déranger."""
    if maintenant.weekday() != DIMANCHE:
        return
    annee, semaine, _ = maintenant.isocalendar()
    for compte in db.comptes():
        if not compte.get("actif", True):
            continue
        p = preferences(compte["id"])
        if not p["rappel"] or maintenant.time() < _heure(p["heure"]):
            continue
        cle = f"archivage:{compte['id']}:{annee}-S{semaine:02d}"
        if db.notification_connue(cle):
            continue
        try:
            with db.pour_compte(compte["id"]):   # ses révisions seulement
                props = archivage.propositions(maintenant)
        except Exception as e:
            log(f"propositions d'archivage impossibles : {e}")
            continue
        # L'admin d'origine : appareils d'avant les comptes (sans compte), comme le rappel du jour
        with db.pour_compte(None if compte["id"] == 1 else compte["id"]):
            if len(props) >= archivage.MIN_NOTIFICATION:
                db.notifier(cle, "Un peu de ménage ?", archivage.resume(props), "/archives")
            else:
                db.notifier(cle, "Rien à archiver cette semaine", statut="ignore")


def revision_prete(rev: dict):
    if preferences()["revisions"] and db.abonnements():
        db.notifier(f"revision:{rev['id']}", PRETE.get(rev["genre"], "Révision prête"), rev["sujet"],
                    f"/revision/{rev['id']}")


def oral_corrige(rev: dict, correction: dict):
    """L'oral blanc rendu vient d'être noté : la note tout de suite, le détail sur la page."""
    if preferences()["revisions"] and db.abonnements():
        note = str(correction.get("note", "?")).replace(".", ",")
        db.notifier(f"oral:{rev['id']}:{len((rev.get('oral') or {}).get('passages') or [])}",
                    f"Oral blanc noté : {note}/20", rev["sujet"], f"/revision/{rev['id']}#jury")


def campagne_prete(campagne_id: int):
    """Une seule notification, quand le programme et tous les supports de la campagne sont générés."""
    campagne = db.campagne(campagne_id)
    revs = db.revisions_campagne(campagne_id)
    if not campagne or campagne["statut"] == "en_attente" or any(r["statut"] == "en_attente" for r in revs):
        return
    if preferences()["revisions"] and db.abonnements():
        erreurs = sum(r["statut"] == "erreur" for r in revs)
        db.notifier(f"campagne:{campagne_id}", f"{campagne['titre']} est prête",
                    f"{len(revs) - erreurs} supports et ton programme jour par jour"
                    + (f" ({erreurs} en erreur, à relancer)" if erreurs else ""), f"/campagne/{campagne_id}")


def apres_synchro_pronote(documents_deposes: int = 0, compte_id: int | None = None) -> bool:
    """Nouveaux contrôles et documents des profs vus pendant la synchro Pronote du compte (sous ses droits). Faux si
    rien n'a été annoncé (premier passage, réglage coupé, aucun appareil)."""
    i = int(compte_id or db.compte_actuel() or 1)
    suffixe = "" if i == 1 else f"@{i}"
    actif = effectives(preferences(None if i == 1 else i), i)["pronote"] and bool(db.abonnements_de(None if i == 1 else i))
    # Premier passage (et, pour l'admin d'origine, clés d'avant les ids stables) : les contrôles déjà connus sont
    # notés sans être annoncés d'un coup
    premier = db.cle_du_compte("notifications_cles_stables", i)
    if not db.etat_valeur(premier):
        actif = False
        db.etat_ecrire(premier, "1")
    # Un contrôle saisi à la main n'est pas une nouvelle pour celui qui l'a saisi ; le même annoncé ensuite par Pronote
    # non plus : noté comme connu, sans sonner (ni maintenant, ni s'il supprime sa saisie plus tard)
    annonces = [(x, saisie.a_la_main(e)) for e in db.evenements_a_venir("evaluation", 60) for x in e.get("pronote") or [e]
                if not saisie.a_la_main(x)]
    for e, connu in annonces:
        le = e["le"].astimezone(PARIS)
        # Clé tirée du contenu (matière + date), jamais d'un id Pronote : ceux-là changent à chaque connexion.
        db.notifier(f"nouvelle:{e['matiere']}:{le:%Y-%m-%dT%H:%M}{suffixe}", f"Nouveau contrôle : {e['matiere']}",
                    f"{JOURS[le.weekday()]} {le:%d/%m} · {e['titre']}", "/agenda",
                    statut="attente" if actif and not connu else "ignore")
    if actif and documents_deposes:
        db.notifier(f"documents:{int(time.time())}{suffixe}", "Nouveaux documents des profs",
                    f"{documents_deposes} document{'s' if documents_deposes > 1 else ''} récupéré"
                    f"{'s' if documents_deposes > 1 else ''} sur Pronote, rangé{'s' if documents_deposes > 1 else ''} "
                    "dans tes cours d'ici quelques minutes.", "/agenda?vue=documents")
    return actif


def pronote_deconnecte(compte_id: int):
    """La connexion Pronote du compte a sauté : on le prévient une fois par jour, avec le lien pour se reconnecter."""
    jour = dt.datetime.now(PARIS).date()
    db.notifier_compte(None if compte_id == 1 else compte_id, f"pronote-expire:{jour}@{compte_id}",
                       "Pronote s'est déconnecté", "Touche pour te reconnecter avec le QR code : une minute suffit.",
                       "/agenda#reconnexion")


def pronote_bloque(compte_id: int, jusqu: dt.datetime, bloque: bool = True):
    """Pronote vient de bloquer Claunote (ou `bloque` faux : 3 échecs de suite pour ce compte) : une fois par pause,
    pour dire ce qui continue de marcher."""
    from claunote import ical
    secours = ("ton emploi du temps vient du lien iCal en attendant (sans notes ni documents)."
               if ical.lien(compte_id) else "ajoute le lien iCal de Pronote sur la page Scolarité pour garder ton emploi du temps.")
    db.notifier_compte(None if compte_id == 1 else compte_id, f"pronote-bloque:{jusqu:%Y-%m-%dT%H}@{compte_id}",
                       "Pronote bloque Claunote" if bloque else "Pronote répond mal",
                       f"Pause jusqu'à {jusqu.astimezone(PARIS):%H:%M} : {secours}",
                       "/agenda")


def import_a_confirmer(lot: str, inutiles: int):
    """Un dossier importé attend ton feu vert : fichiers à supprimer ou scans à découper."""
    if db.abonnements():
        corps = (f"{inutiles} fichier{'s' if inutiles > 1 else ''} inutile{'s' if inutiles > 1 else ''} "
                 "(code, config…) à supprimer ?" if inutiles else "Des scans à regrouper : dis-moi où couper.")
        db.notifier(f"import:{lot}:{int(time.time())}", f"Import « {lot or 'inbox'} » trié", corps, "/import")


def document_personnel(nom: str, libelle: str, supprime: bool, pages: str | None = None):
    """Garde-fou : un document personnel a été retiré avant l'IA (corbeille) ou attend ton avis."""
    if db.abonnements():
        quoi = f"Pages {pages} de « {nom} »" if pages else f"« {nom} »"
        corps = (f"{quoi} ({libelle}) : mis à la corbeille kDrive sans être lu par l'IA (récupérable 30 jours)."
                 if supprime else f"{quoi} ressemble à un document personnel ({libelle}) : à supprimer ou à analyser ?")
        db.notifier(f"sensible:{nom}:{pages or ''}:{int(time.time())}",
                    "Document personnel supprimé" if supprime else "Document personnel ?", corps, "/import")


def decoupage_fini(nom: str, documents: int):
    if db.abonnements():
        db.notifier(f"decoupage:{nom}:{int(time.time())}", "Gros scan découpé",
                    f"« {nom} » → {documents} document{'s' if documents > 1 else ''}, analysés un par un.", "/import")


def tour(maintenant: dt.datetime | None = None):
    maintenant = maintenant or dt.datetime.now(PARIS)
    if not db.abonnements():
        return
    planifier(maintenant)
    vider_file(maintenant)


def boucle():
    """Tourne à côté du worker : les analyses longues ne retardent pas les rappels."""
    try:
        repris = db.reprendre_notifications()
        if repris:
            log(f"{repris} notification(s) reprise(s) après un arrêt en plein envoi")
    except Exception as e:
        log(f"reprise de la file impossible : {e}")
    while True:
        try:
            tour()
        except Exception as e:
            log(f"erreur : {e}")
            from claunote import erreurs
            erreurs.noter(e, "worker", "notifications")
        time.sleep(INTERVALLE)
