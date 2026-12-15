"""Carnet de configs SISR (B6) : une config d'équipement est une note de genre « config ».

    Notes › Configs ──▶ config (switch, routeur, pare-feu…) en bloc ```cisco (couleurs Cisco IOS, code_couleur.py)
                          ├─ versions + « ce qui a changé » : l'historique des notes (#216), sans rien de plus
                          ├─ « Explique cette config » ──▶ fiche (Opus) qui lit la config ligne par ligne
                          └─ « Flashcards des commandes » ──▶ paquet : commande ↔ ce qu'elle fait
"""
from claunote import db

MODELE = """**Équipement :** SW1 · Cisco Catalyst 2960
**Contexte :** TP VLAN, salle B12

```cisco
hostname SW1
!
vlan 10
 name ADMIN
!
interface FastEthernet0/1
 switchport mode access
 switchport access vlan 10
!
end
```
"""

CONSIGNE_EXPLIQUE = (
    "La note jointe est une configuration d'équipement réseau (option SISR du BTS SIO). Explique-la à l'élève : "
    "d'abord en 3 lignes ce que fait l'équipement une fois configuré, puis bloc par bloc, chaque commande et son "
    "effet (mode de configuration, valeurs importantes). Signale les erreurs, les oublis classiques et les risques de "
    "sécurité (mots de passe en clair, telnet, ports inutilisés ouverts…) avec la commande qui corrige. Termine par "
    "les commandes « show » pour vérifier. Ne réécris pas la config entière.")
CONSIGNE_CARTES = (
    "La note jointe est une configuration d'équipement réseau (option SISR du BTS SIO). Fais des flashcards des "
    "commandes qu'elle utilise : au recto, ce qu'on veut faire (« Mettre le port Fa0/1 dans le VLAN 10 »), au verso "
    "la commande exacte avec le mode où la taper (« (config-if)# switchport access vlan 10 »). Une carte par commande "
    "utile, sans doublon ; ajoute les commandes « show » qui vérifient.")


def _sujet(note: dict) -> str:
    return (note.get("titre") or "").strip() or "Configuration"


def expliquer(note: dict) -> int:
    return db.creer_revision("fiche", f"Explication de la config « {_sujet(note)} »", [], consigne=CONSIGNE_EXPLIQUE,
                             note_ids=[note["id"]], niveau=note.get("niveau"), matiere=note.get("matiere"))


def flashcards(note: dict) -> int:
    return db.creer_revision("cartes", f"Commandes de « {_sujet(note)} »", [], consigne=CONSIGNE_CARTES,
                             note_ids=[note["id"]], niveau=note.get("niveau"), matiere=note.get("matiere"))
