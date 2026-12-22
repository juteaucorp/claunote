"""Alertes Pronote : un cours de la semaine qui change, une nouvelle note.

À chaque vérification (environ toutes les 30 min en journée, plus la synchro complète), on compare l'emploi du
temps reçu à celui de la fois d'avant, cours par cours :

    avant (gardé en base)        maintenant (Pronote)          notification
    Réseaux mar. 10:00 B12   →   Réseaux mar. 10:00 C04    →   « Changement de salle »
    Maths  mer. 8:00         →   Maths mer. 8:00 annulé    →   « Cours annulé » (Prof. absent)
    CEJM   jeu. 14:00        →   (disparu) + CEJM ven. 9:00 →  « Cours déplacé »

Un cours est reconnu par sa matière et son heure de début, jamais par son id Pronote (il change à chaque
connexion). Seuls les cours des 7 prochains jours comptent, et jamais les heures « Dispensé » (en entreprise).
Ces alertes ont la clé « edt: » : elles passent même en cours ou au travail (notifications.URGENTES).

Nouvelles notes : chaque note a une clé tirée de son contenu (matière, jour, devoir, barème, coefficient) ; celles
jamais vues partent en une notification (une seule pour plusieurs notes publiées d'un coup, vers 7 h 10 en général).
Un intitulé ou un coefficient corrigé par le prof change la clé mais pas le NOMBRE de notes de cette matière ce
jour-là : ça ne sonne pas.
Au tout premier passage, rien n'est annoncé : on note seulement ce qui existe déjà.
"""
import datetime as dt
import hashlib
import json

from claunote import db, emploi_du_temps, journal

PARIS = emploi_du_temps.PARIS
SEMAINE = dt.timedelta(days=7)
GROUPER = 3   # à partir de 3 changements le même jour (prof absent toute la journée) : une seule notification
CLE_ICAL = "ical_cours"   # relevé du lien iCal de secours (ical.CLE_RELEVE ; ical importe ce module)
MARQUE_ICAL = ":ical"     # fin de clé d'une alerte vue par le lien iCal
DEJA_HEURES = 24
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


def _date(iso):
    return emploi_du_temps._date(iso)


def _cle(c: dict) -> str:
    return f"{c.get('matiere', '')}|{_date(c['debut']):%Y-%m-%dT%H:%M}"


def _consolider(cours: list[dict]) -> dict[str, dict]:
    """Un état par cours (matière + début). Un cours annulé et son remplaçant au même créneau : le remplaçant."""
    par_cle: dict[str, list[dict]] = {}
    for c in cours or []:
        if _date(c.get("debut")) and _date(c.get("fin")):
            par_cle.setdefault(_cle(c), []).append(c)
    res = {}
    for cle, liste in par_cle.items():
        actifs = [c for c in liste if not c.get("annule")]
        base = actifs or liste
        res[cle] = {
            "matiere": base[0].get("matiere", ""), "debut": base[0]["debut"],
            "fin": max(base, key=lambda c: _date(c["fin"]))["fin"],
            "salle": ", ".join(sorted({c.get("salle") or "" for c in base} - {""})),
            "prof": ", ".join(sorted({c.get("prof") or "" for c in base} - {""})),
            "statut": next((c.get("statut") for c in base if c.get("statut")), ""),
            "annule": not actifs,
            "dispense": any(c.get("dispense") for c in liste),
        }
    return res


def _quand(debut: dt.datetime, maintenant: dt.datetime) -> str:
    ecart = (debut.date() - maintenant.date()).days
    jour = "aujourd'hui" if ecart == 0 else "demain" if ecart == 1 else f"{JOURS[debut.weekday()]} {debut:%d/%m}"
    return f"{jour} {debut:%H:%M}"


def _ou(valeur: str) -> str:
    return valeur or "aucune"


def changements(ancien: dict, nouveau: dict, maintenant: dt.datetime) -> list[dict]:
    """Cours des 7 prochains jours qui ont changé entre deux relevés : [{cle, jour, debut, titre, corps}]."""
    m = maintenant.astimezone(PARIS)
    bornes = [_date(x) for x in (ancien.get("du"), ancien.get("au"), nouveau.get("du"), nouveau.get("au"))]
    if not all(bornes):
        return []
    debut_fenetre = max(m, bornes[0], bornes[2])
    fin_fenetre = min(m + SEMAINE, bornes[1], bornes[3])
    tout_avant, tout_apres = _consolider(ancien.get("cours")), _consolider(nouveau.get("cours"))
    # « Dispensé » d'un côté ou de l'autre : en entreprise, ce cours ne te concerne pas
    entreprise = {k for k, c in (*tout_avant.items(), *tout_apres.items()) if c["dispense"]}
    dans = lambda k, c: debut_fenetre <= _date(c["debut"]) < fin_fenetre and k not in entreprise
    avant = {k: c for k, c in tout_avant.items() if dans(k, c)}
    apres = {k: c for k, c in tout_apres.items() if dans(k, c)}
    res = []

    def ajouter(c, quoi, details, etat):
        debut = _date(c["debut"])
        statut = c.get("statut") or ""
        if statut and statut.lower() not in (quoi.lower(), *[d.lower() for d in details]):
            details = [*details, statut]
        # Le moment du relevé aussi : un cours annulé, rétabli, puis annulé de nouveau sonne les trois fois
        empreinte = hashlib.sha1(json.dumps([quoi, etat, f"{m:%Y-%m-%dT%H:%M}"], sort_keys=True).encode(),
                                 usedforsecurity=False).hexdigest()[:10]
        res.append({"cle": f"edt:{_cle(c)}:{empreinte}", "jour": debut.date(), "debut": debut,
                    "matiere": c["matiere"], "quoi": quoi,
                    "titre": f"{quoi} : {c['matiere']}",
                    "corps": f"{_quand(debut, m).capitalize()}" + (f" · {' · '.join(details)}" if details else "")})

    for cle, b in apres.items():
        a = avant.get(cle)
        if a is None:
            continue
        if b["annule"] and not a["annule"]:
            ajouter(b, "Cours annulé", [b["prof"]] if b["prof"] else [], b)
            continue
        if a["annule"] and not b["annule"]:
            ajouter(b, "Cours rétabli", [f"salle {b['salle']}"] if b["salle"] else [], b)
            continue
        if b["annule"]:
            continue
        details, quoi = [], []
        if a["salle"] != b["salle"]:
            quoi.append("Changement de salle")
            details.append(f"salle {_ou(a['salle'])} → {_ou(b['salle'])}")
        if a["prof"] != b["prof"]:
            quoi.append("Changement de prof")
            details.append(f"{_ou(a['prof'])} → {_ou(b['prof'])}")
        if a["fin"] != b["fin"]:
            quoi.append("Horaire modifié")
            details.append(f"fin à {_date(b['fin']):%H:%M} au lieu de {_date(a['fin']):%H:%M}")
        if not quoi and b["statut"] and b["statut"] != a["statut"]:
            quoi.append(b["statut"])   # « Prof. absent », « Cours modifié »… sans autre changement visible
        if quoi:
            ajouter(b, quoi[0] if len(quoi) == 1 else "Cours modifié", details, b)

    # Cours disparus et apparus : la même matière des deux côtés, c'est un cours déplacé (peut-être plus loin que la
    # semaine, tant que les deux relevés vont jusque-là)
    connu = min(bornes[1], bornes[3])
    plus_loin = [c for k, c in tout_apres.items() if k not in tout_avant and k not in entreprise and not c["annule"]
                 and fin_fenetre <= _date(c["debut"]) < connu]
    partis = [c for k, c in avant.items() if k not in apres and not c["annule"]]
    arrives = [c for k, c in apres.items() if k not in avant]
    for p in partis:
        n = next((c for c in arrives + plus_loin if c["matiere"] == p["matiere"] and not c["annule"]), None)
        if n:
            (arrives if n in arrives else plus_loin).remove(n)
            ajouter(n, "Cours déplacé", [f"au lieu de {_quand(_date(p['debut']), m)}"]
                    + ([f"salle {n['salle']}"] if n["salle"] else []), {"de": p, "vers": n})
        else:
            ajouter(p, "Cours retiré", ["n'apparaît plus sur Pronote"], {"retire": p})
    for n in arrives:
        if n["annule"]:
            ajouter(n, "Cours annulé", [n["prof"]] if n["prof"] else [], n)
        else:
            ajouter(n, "Cours ajouté", [f"salle {n['salle']}"] if n["salle"] else [], n)
    return sorted(res, key=lambda r: r["debut"])


def log(msg: str):
    journal.ecrire("alertes", msg)


def _cours_dans(releve: dict, du: str | None, au: str | None) -> int:
    d, a = _date(du), _date(au)
    return sum(1 for c in releve.get("cours") or []
               if d and a and _date(c.get("debut")) and d <= _date(c["debut"]) < a and not c.get("annule"))


def _actif() -> bool:
    from claunote import notifications   # notifications importe pronote, qui importe ce module
    # Les réglages du compte suivi (avant : toujours ceux de l'admin d'origine, même pour le Pronote d'un invité)
    return bool(notifications.preferences().get("pronote", True)) and bool(db.abonnements())


def _origine() -> bool:
    return (db.compte_actuel() or 1) == 1


def _du_compte(cle: str) -> str:
    """Clé de notification propre au compte suivi. Deux élèves de la même classe ont les mêmes cours et les mêmes
    devoirs : sans ça, la clé (unique dans toute la base) prise par le premier empêchait l'alerte du second.
    L'admin d'origine garde ses clés d'avant (comme notifications.apres_synchro_pronote)."""
    return cle if _origine() else f"{cle}@{int(db.compte_actuel())}"[:400]


def _creneau(c: dict) -> str:
    """« |2026-11-23T08:00: », tel que dans la clé (changements() garde le début en heure de Paris)."""
    return f"|{c['debut']:%Y-%m-%dT%H:%M}:"


def _deja_signale(c: dict, deja: list[dict], ical: bool) -> bool:
    """Le même changement (même créneau, même genre : « Cours annulé »…) déjà signalé par l'AUTRE source : Pronote
    et le lien iCal relèvent chacun l'emploi du temps et voyaient tous deux l'annulation (deux notifications, la
    matière parfois écrite autrement). Une seconde vraie modification vue par la même source sonne toujours."""
    creneau = _creneau(c)
    return any(creneau in n["cle"] and (MARQUE_ICAL in n["cle"]) != ical
               and n["titre"].split(" : ")[0] == c["quoi"] for n in deja)


def _dater_si_repete(titre: str, corps: str, repere: str, deja: list[dict], maintenant: dt.datetime) -> str:
    """Annulé, rétabli, puis annulé de nouveau le même jour : même texte que la première fois, donc avalé par
    l'anti-doublon de la base (db.notifier, 20 h). On y ajoute l'heure. Seulement si autre chose a été dit
    entre-temps : le site et le worker qui voient le même changement au même moment ne sonnent toujours qu'une fois.
    `repere` : début de clé commun aux alertes de ce cours (ou aux alertes groupées de ce jour)."""
    dits = [(n["titre"], n["corps"]) for n in deja if n["cle"].startswith(repere)]
    dernier = dits[-1] if dits else ("", "")
    if (titre, corps) in dits[:-1] and not (dernier[0] == titre and dernier[1].startswith(corps)):
        return f"{corps} · de nouveau, vu à {maintenant.astimezone(PARIS):%H:%M}"
    return corps


def suivre_cours(cours: list[dict] | None, du: str | None, au: str | None,
                 maintenant: dt.datetime | None = None, cle: str = "pronote_cours") -> list[dict]:
    """Relevé reçu → alertes des cours modifiés ; garde le relevé pour la prochaine fois. Renvoie les changements.
    `cle` : relevé de Pronote, ou celui du calendrier iCal de secours (ical.py), jamais comparés entre eux."""
    if cours is None:   # la section a échoué : on ne conclut rien
        return []
    maintenant = maintenant or dt.datetime.now(PARIS)
    try:
        ancien = json.loads(db.etat_valeur(db.cle_du_compte(cle)) or "null")
    except ValueError:
        ancien = None
    nouveau = {"du": du, "au": au, "cours": cours}
    if isinstance(ancien, dict) and not cours and _cours_dans(ancien, du, au) >= GROUPER:
        # Emploi du temps soudain vide alors qu'il y avait des cours : Pronote a mal répondu, on attend
        log("emploi du temps reçu vide, relevé ignoré")
        return []
    trouves = changements(ancien, nouveau, maintenant) if isinstance(ancien, dict) else []
    garde = emploi_du_temps.fusionner_fenetre(ancien if isinstance(ancien, dict) else {}, cours, du, au, "cours")
    # Le passé ne sert plus : seulement à partir d'aujourd'hui
    aujourd_hui = maintenant.astimezone(PARIS).replace(hour=0, minute=0, second=0, microsecond=0)
    garde["cours"] = [c for c in garde["cours"] if (_date(c.get("debut")) or aujourd_hui) >= aujourd_hui]
    db.etat_ecrire(db.cle_du_compte(cle), json.dumps(garde))
    if trouves and _actif():
        ical = cle == CLE_ICAL
        deja = db.notifications_par_prefixe("edt:", DEJA_HEURES)
        a_dire = []
        for c in trouves:
            c["corps"] = _dater_si_repete(c["titre"], c["corps"], c["cle"].rsplit(":", 1)[0] + ":", deja, maintenant)
            if ical:
                c["cle"] += MARQUE_ICAL
            if _deja_signale(c, deja, ical):
                db.notifier(_du_compte(c["cle"]), c["titre"], c["corps"], "/agenda?vue=emploi-du-temps", statut="ignore")
                log(f"déjà signalé par {'Pronote' if ical else 'le lien iCal'} : {c['titre']}")
            else:
                a_dire.append(c)
        for jour in sorted({c["jour"] for c in a_dire}):
            du_jour = [c for c in a_dire if c["jour"] == jour]
            if len(du_jour) < GROUPER:
                for c in du_jour:
                    db.notifier(_du_compte(c["cle"]), c["titre"], c["corps"], "/agenda?vue=emploi-du-temps")
                continue
            empreinte = hashlib.sha1("".join(c["cle"] for c in du_jour).encode(), usedforsecurity=False).hexdigest()[:10]
            quand = _quand(du_jour[0]["debut"], maintenant.astimezone(PARIS)).rsplit(" ", 1)[0]
            annules = sum(c["quoi"] == "Cours annulé" for c in du_jour)
            titre = (f"{annules} cours annulés {quand}" if annules == len(du_jour)
                     else f"{len(du_jour)} cours modifiés {quand}")
            corps = " · ".join(f"{c['debut']:%H:%M} {c['matiere']} : {c['quoi'].lower()}" for c in du_jour)
            repere = f"edt:{jour}:groupe:"
            corps = _dater_si_repete(titre, corps[:300], repere, deja, maintenant)
            db.notifier(_du_compte(repere + empreinte), titre, corps, "/agenda?vue=emploi-du-temps")
            for c in du_jour:   # chaque changement est connu : l'autre source ne le redira pas seul
                db.notifier(_du_compte(c["cle"]), c["titre"], c["corps"], "/agenda?vue=emploi-du-temps", statut="ignore")
    return trouves


def cours_annules(jour: dt.date) -> list[dict]:
    """Cours annulés de ce jour (sans remplaçant au même créneau), d'après le relevé gardé le plus récent : Pronote, ou
    le lien iCal quand il a pris le relais. Pour Siri et le widget (journee.py)."""
    from claunote import pronote   # pronote importe ce module
    releves = []
    for cle in ("pronote_cours", CLE_ICAL):
        try:
            r = json.loads(db.etat_valeur(db.cle_du_compte(cle)) or "null")
        except ValueError:
            r = None
        if isinstance(r, dict) and _date(r.get("du")):
            releves.append((_date(r["du"]), (cle == CLE_ICAL) == bool(pronote.pause()), r))
    if not releves:
        return []
    recent = max(releves, key=lambda x: x[:2])[2]
    return [{**c, "debut": _date(c["debut"]), "fin": _date(c["fin"]), "statut": "Cours annulé"}
            for c in _consolider(recent.get("cours")).values()
            if c["annule"] and not c["dispense"] and _date(c["debut"]).date() == jour]


# --- Nouvelles notes ---------------------------------------------------------------

def cles_notes(notes: list[dict]) -> list[tuple[str, dict]]:
    """(clé tirée du contenu, note) : l'id Pronote change à chaque connexion."""
    vus: dict[str, int] = {}
    res = []
    for n in notes or []:
        jour = (n.get("date") or "")[:10]
        base = json.dumps([n.get("matiere"), jour, n.get("commentaire") or "", n.get("sur"), n.get("coefficient")],
                          sort_keys=True)
        vus[base] = vus.get(base, 0) + 1
        res.append((f"note:{hashlib.sha1(f'{base}#{vus[base]}'.encode(), usedforsecurity=False).hexdigest()[:16]}", n))
    return res


def _vraiment_nouvelles(liste: list[tuple[str, dict]], inconnues: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """Parmi les notes à la clé inconnue, celles qui s'ajoutent vraiment. Le prof corrige l'intitulé ou le coefficient :
    la clé est nouvelle, mais il n'y a pas une note de plus dans cette matière, ce jour-là, sur ce barème. Le nombre
    déjà vu est gardé en base ; sans lui (avant cette règle), les clés connues le donnent."""
    cle_etat = db.cle_du_compte("pronote_notes_nombre")
    try:
        vus = json.loads(db.etat_valeur(cle_etat) or "{}")
    except ValueError:
        vus = {}
    groupes: dict[str, list] = {}
    for cle, n in liste:
        base = json.dumps([n.get("matiere"), (n.get("date") or "")[:10], n.get("sur")], sort_keys=True)
        groupes.setdefault(hashlib.sha1(base.encode(), usedforsecurity=False).hexdigest()[:12], []).append((cle, n))
    pas_connues = {cle for cle, _ in inconnues}
    nouvelles, apres = [], dict(vus)
    for g, notes in groupes.items():
        neuves = [x for x in notes if x[0] in pas_connues]
        avant = max(int(vus.get(g) or 0), len(notes) - len(neuves))
        nouvelles += neuves[:max(len(notes) - avant, 0)]
        apres[g] = max(avant, len(notes))
    if apres != vus:
        db.etat_ecrire(cle_etat, json.dumps(apres))
    return nouvelles


def _libelle(n: dict) -> str:
    from claunote.pronote import libelle_note
    return libelle_note(n.get("valeur"), n.get("sur"))


def suivre_notes(notes: dict | None) -> list[dict]:
    """Notes reçues → une notification pour celles jamais vues. Renvoie les nouvelles notes (sans celles que le prof a
    seulement corrigées : autre intitulé, autre coefficient)."""
    if not notes:
        return []
    liste = [(_du_compte(cle), n) for cle, n in cles_notes(notes.get("notes"))]
    # Un invité repart d'un premier passage silencieux avec ses clés à lui (ses notes déjà connues ne sonnent pas)
    suivies = db.cle_du_compte("pronote_notes_suivies" if _origine() else "pronote_notes_suivies_compte")
    premiere_fois = not db.etat_valeur(suivies)
    actif = not premiere_fois and _actif()
    inconnues = [(cle, n) for cle, n in liste if not db.notification_connue(cle)]
    nouvelles = _vraiment_nouvelles(liste, inconnues)
    for cle, n in inconnues:
        if not any(cle == c for c, _ in nouvelles):   # corrigée par le prof : connue désormais, sans sonner
            db.notifier(cle, f"Note en {n.get('matiere')}", _libelle(n), "/agenda/resultats", statut="ignore")
    if premiere_fois:
        db.etat_ecrire(suivies, "1")
    if not nouvelles:
        return []
    if not actif:   # premier passage, ou notifications Pronote coupées : on note sans annoncer
        for cle, n in nouvelles:
            db.notifier(cle, f"Note en {n.get('matiere')}", _libelle(n), "/agenda/resultats", statut="ignore")
        return [n for _, n in nouvelles]
    if len(nouvelles) == 1:
        cle, n = nouvelles[0]
        details = [_libelle(n)]
        from claunote.pronote import libelle_note
        if n.get("moyenne_classe"):
            details.append(f"classe {libelle_note(n['moyenne_classe'])}")
        if n.get("coefficient") not in (None, 1, 1.0):
            details.append(f"coef {round(n['coefficient'], 2):g}")
        if n.get("commentaire"):
            details.append(n["commentaire"])
        db.notifier(cle, f"Nouvelle note en {n.get('matiere')}", " · ".join(details)[:300], "/agenda/resultats")
        return [n]
    corps = " · ".join(f"{n.get('matiere')} {_libelle(n)}" for _, n in nouvelles)
    empreinte = hashlib.sha1("".join(cle for cle, _ in nouvelles).encode(), usedforsecurity=False).hexdigest()[:16]
    db.notifier(_du_compte(f"note:groupe:{empreinte}"), f"{len(nouvelles)} nouvelles notes", corps[:300], "/agenda/resultats")
    for cle, n in nouvelles:   # chaque note est connue : pas ré-annoncée seule ensuite
        db.notifier(cle, f"Note en {n.get('matiere')}", _libelle(n), "/agenda/resultats", statut="ignore")
    return [n for _, n in nouvelles]
