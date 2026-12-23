"""Rendus gardés en mémoire : ce qui coûte à fabriquer et ne dépend QUE du texte donné (PDF, Markdown, extrait, paquet Anki).

    texte exact ──► déjà fabriqué ? ──oui──► le même résultat
                        └─non─► fabriqué, puis gardé (les plus anciens partent quand la place est prise)

Règle : la clé est le contenu entier (jamais un numéro de note, de fiche ou de compte). Un texte modifié a une autre
clé, donc rien de périmé ; et pour retrouver un rendu, il faut déjà avoir en main le texte exact, que la base n'a donné
qu'à un compte qui y a droit : la garde ne montre jamais à l'un ce qui est à l'autre. Les droits, eux, sont vérifiés
avant, à chaque demande. En mémoire du processus seulement (rien sur le disque), vidé au redémarrage."""
import functools
import sys
import threading
from collections import OrderedDict

TOUTES: list["Garde"] = []


class Garde:
    """Mémoire bornée en octets, la moins récemment utilisée partant la première."""

    def __init__(self, octets_max: int):
        self.octets_max, self.octets = octets_max, 0
        self._d: OrderedDict = OrderedDict()   # clé → (valeur, taille)
        self._verrou = threading.Lock()
        TOUTES.append(self)

    def lire(self, cle):
        with self._verrou:
            v = self._d.get(cle)
            if v is None:
                return None
            self._d.move_to_end(cle)
            return v[0]

    def garder(self, cle, valeur, taille: int):
        if taille > self.octets_max // 4:   # un géant ne chasse pas tout le reste
            return
        with self._verrou:
            ancien = self._d.pop(cle, None)
            self.octets += taille - (ancien[1] if ancien else 0)
            self._d[cle] = (valeur, taille)
            while self.octets > self.octets_max:
                self.octets -= self._d.popitem(last=False)[1][1]

    def vider(self):
        with self._verrou:
            self._d.clear()
            self.octets = 0


def garde(octets_max: int):
    """Décorateur d'une fonction pure texte → texte (arguments et résultat immuables : textes, nombres)."""
    def poser(f):
        g = Garde(octets_max)

        @functools.wraps(f)
        def gardee(*args):
            v = g.lire(args)
            if v is None:
                v = f(*args)
                if v is not None:
                    g.garder(args, v, sum(map(sys.getsizeof, args)) + sys.getsizeof(v) + 200)
            return v
        gardee.garde = g
        return gardee
    return poser


def oublier():
    for g in TOUTES:
        g.vider()
