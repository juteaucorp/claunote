"""Mode duel : un quiz en temps réel contre un autre compte, sans IA (aucun appel au forfait Claude).

    A choisit un quiz (le sien ou un quiz public) + un adversaire ──► invitation (notification push à B)
    B accepte ──► « prêt » ──► dès que les deux sont sur la page du duel : décompte, puis question par question

    décompte 5 s ─► Q1 (durée choisie, ou dès que les deux ont répondu) ─► réponse 5 s ─► Q2 … ─► résultat

Le déroulé ne dépend que de l'heure de départ et des réponses enregistrées (instant de chaque réponse) : chaque
page interroge le serveur toutes les secondes et calcule la même étape. Les questions sont copiées dans le duel à sa
création (l'adversaire ne lit rien d'autre du compte qui défie) et la bonne réponse n'est envoyée au navigateur
qu'une fois la question fermée.

Points : bonne réponse = 500 + jusqu'à 500 selon la vitesse ; mauvaise ou pas de réponse = 0.
"""
import random

DECOMPTE = 5            # secondes avant la première question
REVELATION = 5          # secondes où la bonne réponse et le choix de l'autre restent affichés
DUREES = (10, 20, 30)   # secondes par question, au choix
DUREE_DEFAUT = 20
NOMBRES = (5, 10, 20)   # questions tirées du quiz (0 : toutes)
NOMBRE_DEFAUT = 10
EXPIRE_INVITATION = 30 * 60   # invitation pas acceptée, ou acceptée sans que les deux se retrouvent
PRESENT = 6             # secondes : un joueur dont la page n'a rien demandé depuis n'est plus « là »
POINTS_BASE, POINTS_VITESSE = 500, 500


def tirer_questions(questions: list[dict], nombre: int, hasard: random.Random | None = None) -> list[dict]:
    """Questions du duel, dans un ordre tiré au sort ; nombre 0 ou trop grand : toutes."""
    hasard = hasard or random.Random()
    choisies = list(questions)
    hasard.shuffle(choisies)
    if nombre and nombre < len(choisies):
        choisies = choisies[:nombre]
    return [{k: q[k] for k in ("question", "choix", "reponse", "explication", "schema") if k in q} for q in choisies]


def _reponse(duel: dict, joueur: int, i: int) -> dict | None:
    return ((duel.get("reponses") or {}).get(str(joueur)) or {}).get(str(i))


def joueurs(duel: dict) -> tuple[int, int]:
    return duel["createur_id"], duel["adversaire_id"]


def deroule(duel: dict) -> list[dict]:
    """Pour chaque question : ouverture, fermeture (temps écoulé ou les deux ont répondu) et fin de la révélation,
    en millisecondes depuis l'epoch. Vide tant que le duel n'a pas commencé."""
    if duel.get("debut_ms") is None:
        return []
    t = duel["debut_ms"] + DECOMPTE * 1000
    etapes = []
    for i in range(len(duel["questions"])):
        ferme = t + duel["duree"] * 1000
        instants = [_reponse(duel, j, i) for j in joueurs(duel)]
        if all(instants):
            ferme = min(ferme, max(r["le"] for r in instants))
        etapes.append({"i": i, "ouvre": t, "ferme": ferme, "suite": ferme + REVELATION * 1000})
        t = ferme + REVELATION * 1000
    return etapes


def phase(duel: dict, maintenant_ms: int) -> dict:
    """Étape du duel à cet instant : decompte, question, revelation ou fini (avec la question et la fin de l'étape)."""
    etapes = deroule(duel)
    if not etapes:
        return {"etape": "attente"}
    if maintenant_ms < etapes[0]["ouvre"]:
        return {"etape": "decompte", "fin": etapes[0]["ouvre"]}
    for e in etapes:
        if maintenant_ms < e["ferme"]:
            return {"etape": "question", "i": e["i"], "ouvre": e["ouvre"], "fin": e["ferme"]}
        if maintenant_ms < e["suite"]:
            return {"etape": "revelation", "i": e["i"], "ouvre": e["ouvre"], "fin": e["suite"]}
    return {"etape": "fini", "fin": etapes[-1]["suite"]}


def points(duel: dict, joueur: int, i: int, ouvre_ms: int) -> int:
    r = _reponse(duel, joueur, i)
    if not r or r["choix"] != duel["questions"][i]["reponse"]:
        return 0
    reste = max(0.0, 1 - (r["le"] - ouvre_ms) / (duel["duree"] * 1000))
    return POINTS_BASE + round(POINTS_VITESSE * reste)


def scores(duel: dict, maintenant_ms: int) -> dict[int, dict]:
    """Points et bonnes réponses de chaque joueur, sur les questions déjà fermées (jamais la question en cours :
    l'autre ne doit pas deviner si on a juste avant la fin)."""
    res = {j: {"points": 0, "bonnes": 0} for j in joueurs(duel)}
    for e in deroule(duel):
        if maintenant_ms < e["ferme"]:
            break
        for j in res:
            p = points(duel, j, e["i"], e["ouvre"])
            res[j]["points"] += p
            res[j]["bonnes"] += p > 0
    return res


def peut_repondre(duel: dict, joueur: int, i: int, maintenant_ms: int) -> bool:
    if duel.get("statut") != "en_cours" or joueur not in joueurs(duel):
        return False
    p = phase(duel, maintenant_ms)
    return p["etape"] == "question" and p["i"] == i and _reponse(duel, joueur, i) is None


def gagnant(duel: dict, maintenant_ms: int) -> int | None:
    """Le joueur en tête (None : égalité)."""
    s = scores(duel, maintenant_ms)
    a, b = joueurs(duel)
    if s[a]["points"] == s[b]["points"]:
        return None
    return a if s[a]["points"] > s[b]["points"] else b


def adversaire_de(duel: dict, joueur: int) -> int:
    a, b = joueurs(duel)
    return b if joueur == a else a
