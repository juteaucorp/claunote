"""Session de 10 minutes (Réviser) : un seul bouton, rien à choisir, aucun appel à l'IA.

    « Commencer » ──► preparer() : cartes dues ─► questions ratées (points faibles) ─► programme du jour
                          │         repartir() : ~600 s, 12 s par carte, 40 s par question
                          ▼
    etat « seance:<compte> » (JSON) : étapes + réponses ──► une étape à la fois ──► bilan
                          │
      carte ──► FSRS (revision.repetition, revues_cartes)   question ──► reponses_quiz (points_faibles.py)

Quitter ne perd rien : chaque réponse est enregistrée tout de suite, et la session se reprend pendant 12 h.
Tout est lu pour le compte lui-même, jamais en « Tout voir ».
"""
import datetime as dt
import hashlib
import json
import secrets

from claunote import db, memoire, points, points_faibles, profil, revision

DUREE = 600             # secondes visées
CARTE_S = 12            # comme « environ N min » de Réviser
QUESTION_S = 40         # lire la question, choisir, lire l'explication
FAIBLES_S, PROGRAMME_S = 160, 150   # places gardées aux points faibles et au programme quand il y a beaucoup de cartes
REPRISE = dt.timedelta(hours=12)    # au-delà, les cartes dues ont changé : une nouvelle session
PAUSE_S = 60            # une réponse plus longue compte 60 s : téléphone posé, page quittée
PARTIES = {"cartes": "Cartes à revoir", "faibles": "Points faibles", "programme": "Programme du jour"}


def _cle(compte_id: int) -> str:
    return f"seance:{int(compte_id)}"


def _maintenant() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _lire(brut: str | None) -> dict | None:
    try:
        s = json.loads(brut or "null")
    except ValueError:
        return None
    return s if isinstance(s, dict) and s.get("etapes") else None


def _duree(etapes: list[dict]) -> int:
    return sum(CARTE_S if e["g"] == "carte" else QUESTION_S for e in etapes)


def minutes(etapes: list[dict]) -> int:
    return max(1, round(_duree(etapes) / 60))


# --- Préparer ----------------------------------------------------------------

def _remplir(choisies: list[dict], candidates: list[dict], place: int) -> list[dict]:
    """Ajoute des candidates tant qu'elles tiennent dans `place` secondes ; renvoie celles qui restent."""
    reste = list(candidates)
    while reste and _duree(reste[:1]) <= place:
        place -= _duree(reste[:1])
        choisies.append(reste.pop(0))
    return reste


def repartir(cartes: list[dict], faibles: list[dict], programme: list[dict], duree: int = DUREE) -> list[dict]:
    """Ce qui tient en `duree` secondes, dans l'ordre cartes, points faibles, programme. Une partie courte laisse sa
    place aux autres : aux cartes d'abord, puis aux points faibles, puis au programme."""
    f, p, c = [], [], []
    reste_f = _remplir(f, faibles, FAIBLES_S)
    reste_p = _remplir(p, programme, PROGRAMME_S)
    _remplir(c, cartes, duree - _duree(f) - _duree(p))
    reste_f = _remplir(f, reste_f, duree - _duree(c) - _duree(f) - _duree(p))
    _remplir(p, reste_p, duree - _duree(c) - _duree(f) - _duree(p))
    return c + f + p


def taches_du_jour(aujourdhui: dt.date) -> list[dict]:
    """Tâches du programme d'aujourd'hui pas encore cochées, avec leur campagne et leur support."""
    k = db.campagne_du_jour(aujourdhui)
    if not k:
        return []
    jours = revision.jours_programme(k["programme"], k["faits"], db.revisions_campagne(k["id"]))
    jour = next((j for j in jours if j["date"] == aujourdhui), None)
    return [{**t, "campagne": k["id"]} for t in (jour or {}).get("taches", []) if not t["fait"]]


def _du_programme(aujourdhui: dt.date) -> list[dict]:
    etapes = []
    for t in taches_du_jour(aujourdhui):
        lien = t["revision"]
        if not lien or lien["statut"] != "pret":
            continue
        rev = {"p": "programme", "t": t["cle"]}
        if lien["genre"] == "quiz":
            n = len(points_faibles.lire_questions(db.revision(lien["id"]) or {}))
            etapes += [{"g": "question", "rev": lien["id"], "i": i, **rev} for i in range(min(n, 5))]
        elif lien["genre"] in ("fiche", "cartes"):
            if lien["genre"] == "fiche":   # comme « Me tester » de la fiche : ses points deviennent des cartes
                db.synchroniser_points(lien["id"], points.extraire((db.revision(lien["id"]) or {}).get("contenu") or ""))
            etapes += [{"g": "carte", "id": k["id"], **rev} for k in db.cartes_a_revoir(10, lien["id"])]
    return etapes


def _cle_etape(e: dict) -> tuple:
    return ("carte", e["id"]) if e["g"] == "carte" else ("question", e["rev"], e["i"])


def preparer(compte_id: int) -> list[dict]:
    """Les étapes d'une nouvelle session ; vide s'il n'y a rien à réviser."""
    dues = [{"g": "carte", "id": k["id"], "p": "cartes"}
            for k in db.cartes_a_revoir(DUREE // CARTE_S, nouvelles_max=profil.nouvelles_max(compte_id))]
    faibles = [{"g": "question", "rev": q["revision_id"], "i": q["question"], "p": "faibles"}
               for q in points_faibles.questions_a_refaire(compte_id)]
    deja = {_cle_etape(e) for e in dues + faibles}
    programme = []
    for e in _du_programme(_maintenant().astimezone(revision.PARIS).date()):
        if _cle_etape(e) not in deja:
            deja.add(_cle_etape(e))
            programme.append(e)
    return repartir(dues, faibles, programme)


def en_cours(compte_id: int, frais: bool = False) -> dict | None:
    """La session de ce compte, si elle a servi il y a moins de 12 h (finie ou non : voir « finie »)."""
    s = _lire((db.etat_frais if frais else db.etat_valeur)(_cle(compte_id)))
    return s if s and _maintenant() - dt.datetime.fromisoformat(s["vu"]) < REPRISE else None


def finie(s: dict) -> bool:
    return len(s["faits"]) >= len(s["etapes"])


def commencer(compte_id: int) -> bool:
    """Reprend la session en cours, sinon en prépare une. Faux : rien à réviser. Deux appuis : une seule session."""
    maintenant = _maintenant().isoformat()
    avant = (_lire(db.etat_frais(_cle(compte_id))) or {}).get("id")
    vue = en_cours(compte_id, frais=True)
    if vue and not finie(vue) and etape(compte_id, vue):
        db.etat_modifier(_cle(compte_id), lambda brut: json.dumps({**s, "vu": maintenant, "arret": False})
                         if (s := _lire(brut)) else None)
        return True
    with db.pour_compte(compte_id):
        etapes = preparer(compte_id)
    if not etapes:
        return False
    neuve = json.dumps({"id": secrets.token_urlsafe(6), "le": maintenant, "vu": maintenant, "etapes": etapes, "faits": {},
                        "secondes": 0})
    # Une autre session posée entre-temps (deuxième appui) : on la garde
    db.etat_modifier(_cle(compte_id), lambda brut: neuve if (_lire(brut) or {}).get("id") == avant else None)
    return True


def arreter(compte_id: int):
    db.etat_modifier(_cle(compte_id), lambda brut: json.dumps({**s, "arret": True}) if (s := _lire(brut)) else None)


# --- Avancer -----------------------------------------------------------------

def _question(rev: dict | None, i: int) -> dict | None:
    """La question si elle peut encore être posée (quiz supprimé, archivé ou en train d'être refait : non)."""
    if not rev or rev["genre"] != "quiz" or rev["statut"] != "pret" or rev.get("archive_le"):
        return None
    questions = points_faibles.lire_questions(rev)
    q = questions[i] if 0 <= i < len(questions) else None
    return q if isinstance(q, dict) and q.get("choix") else None


def empreinte(q: dict) -> str:
    """La question affichée : si l'IA refait le quiz pendant qu'on répond, le même numéro désigne une autre question."""
    return hashlib.sha256(json.dumps([q.get("question"), q.get("choix")]).encode()).hexdigest()[:16]


def etape(compte_id: int, s: dict) -> dict | None:
    """L'étape à montrer : {"n", "carte"} ou {"n", "question", "rev"}, plus "reste". Ce qui n'est plus à revoir
    (supprimé, archivé, revu ailleurs) est sauté. None : tout est fait."""
    with db.pour_compte(compte_id):
        a_faire = [(n, e) for n, e in enumerate(s["etapes"]) if str(n) not in s["faits"]]
        dues = db.cartes_encore_dues([e["id"] for _, e in a_faire if e["g"] == "carte"])
        revs = {i: db.revision(i) for i in {e["rev"] for _, e in a_faire if e["g"] == "question"}}
        valables = [(n, e) for n, e in a_faire
                    if (e["id"] in dues if e["g"] == "carte" else _question(revs[e["rev"]], e["i"]))]
        if not valables:
            return None
        n, e = valables[0]
        vue = {"n": n, "partie": PARTIES[e["p"]], "reste": len(valables), "encore": bool(e.get("e"))}
        if e["g"] == "carte":
            return {**vue, "carte": db.carte_en_session(e["id"])}
        q = _question(revs[e["rev"]], e["i"])
        return {**vue, "rev": revs[e["rev"]], "question": q, "vue": empreinte(q)}


def correction(compte_id: int, s: dict, n: int) -> dict | None:
    """La question n° n déjà répondue, avec le choix fait."""
    fait = s["faits"].get(str(n))
    if not fait or "c" not in fait or n >= len(s["etapes"]):
        return None
    e = s["etapes"][n]
    with db.pour_compte(compte_id):
        rev = db.revision(e["rev"])
    q = _question(rev, e["i"])
    return {"n": n, "partie": PARTIES[e["p"]], "rev": rev, "question": q, "choix": fait["c"], "juste": fait["j"]} if q else None


def repondre(compte_id: int, jeton: str, n: int, *, note: int | None = None, choix: int | None = None, vue: str = "",
             noter_carte=None) -> bool:
    """Enregistre la réponse à l'étape n. Faux : ignorée (déjà répondue, autre session, réponse impossible).
    `noter_carte(carte, note, vue)` : celle des flashcards (pages/reviser.py), même calcul et mêmes gardes."""
    s = en_cours(compte_id, frais=True)
    if not s or s["id"] != jeton or not 0 <= n < len(s["etapes"]):
        return False
    e, carte, rev, q = s["etapes"][n], None, None, None
    with db.pour_compte(compte_id):
        if e["g"] == "carte":
            carte = db.carte(e["id"])
            if note not in revision.NOTES or carte is None:
                return False
            fait = {"j": note >= 3}
        else:
            rev = db.revision(e["rev"])
            q = _question(rev, e["i"])
            if q is None or (vue and vue != empreinte(q)) or choix is None or not 0 <= choix < len(q["choix"]):
                return False
            fait = {"j": choix == q.get("reponse"), "c": choix}
        maintenant, appliquee = _maintenant(), []

        def poser(brut):
            s = _lire(brut)
            if not s or s["id"] != jeton or str(n) in s["faits"]:
                return None
            appliquee.append(1)
            ecart = (maintenant - dt.datetime.fromisoformat(s["vu"])).total_seconds()
            s["faits"][str(n)] = fait
            if e["g"] == "carte" and not fait["j"] and not e.get("e"):   # ratée : elle repasse une fois à la fin
                s["etapes"].append({**e, "e": 1})
            s.update(secondes=s["secondes"] + int(max(0, min(ecart, PAUSE_S))), vu=maintenant.isoformat(), arret=False)
            return json.dumps(s)
        db.etat_modifier(_cle(compte_id), poser)
        if not appliquee:
            return False
        if carte:
            noter_carte(carte, note, vue)
        else:
            points_faibles.noter_question(compte_id, rev, e["i"], fait["j"])
            # La mémoire règle ou retient une question d'après son texte : on ne lui montre que celle-ci
            memoire.essayer(memoire.apres_quiz, {**rev, "contenu": json.dumps([q])}, [] if fait["j"] else [0], compte_id)
    return True


# --- Bilan -------------------------------------------------------------------

def bilan(compte_id: int, s: dict) -> dict:
    """Ce qui a été fait : au premier essai, ce qui reste à revoir, et les tâches du programme bien entamées."""
    premieres = [(n, e) for n, e in enumerate(s["etapes"]) if str(n) in s["faits"] and not e.get("e")]
    sues = sum(1 for n, _ in premieres if s["faits"][str(n)]["j"])
    rates = [e for n, e in premieres if not s["faits"][str(n)]["j"]]
    lignes = []
    with db.pour_compte(compte_id):
        for e in rates[:6]:
            if e["g"] == "carte":
                k = db.carte_en_session(e["id"])
                lignes += [{"texte": k["recto"], "sujet": k["sujet"], "lien": None}] if k else []
            else:
                rev = db.revision(e["rev"])
                q = _question(rev, e["i"])
                lignes += [{"texte": q["question"], "sujet": rev["sujet"], "lien": f"/revision/{rev['id']}"}] if q else []
        touchees = {e["t"] for _, e in premieres if e.get("t")}
        taches = [{**t, "entamee": t["cle"] in touchees}
                  for t in taches_du_jour(_maintenant().astimezone(revision.PARIS).date())]
    par_partie = [(PARTIES[p], sum(1 for _, e in premieres if e["p"] == p)) for p in PARTIES]
    return {"total": len(premieres), "sues": sues, "a_revoir": lignes, "autres": len(rates) - len(lignes),
            "taches": taches, "parties": [(nom, n) for nom, n in par_partie if n],
            "minutes": max(1, round(s["secondes"] / 60))}


def propositions(compte: dict, peut, plusieurs: bool) -> dict:
    """Rien à réviser : quand la prochaine carte revient, et ce qu'on peut faire d'utile, selon ses droits.
    `peut(droit)` : comptes.peut pour ce compte."""
    from claunote import comptes
    with db.pour_compte(compte["id"]):
        prochaine, essais = db.prochaine_echeance(), db.supports_a_essayer()
        cours = bool(db.niveaux_matieres_comptes())
        publiques = db.partages_revisions() if plusieurs else []
    idees = []
    if essais["quiz"]:
        idees.append(("quiz", "Faire un quiz pas encore essayé", essais["quiz"]["sujet"], f"/revision/{essais['quiz']['id']}"))
    if essais["fiche"]:
        idees.append(("fiche", "Te tester sur une fiche", essais["fiche"]["sujet"], f"/revision/{essais['fiche']['id']}#memoriser"))
    if cours and comptes.niveau_forfait(compte) != "aucun":
        idees.append(("cartes", "Créer des flashcards", "À partir d'un de tes cours, elles reviendront ici toutes seules",
                      "/reviser/nouvelle?genre=cartes"))
    if not cours and peut("deposer"):
        idees.append(("deposer", "Déposer un cours", "Une photo ou un PDF : tout part de là", "/deposer"))
    if publiques:
        idees.append(("public", "Lire un support partagé", publiques[0]["sujet"], f"/partages/revision/{publiques[0]['id']}"))
    return {"prochaine": prochaine if prochaine and prochaine > _maintenant() else None, "idees": idees[:3]}
