#!/bin/sh
# Service « permissions » (docker-compose.yml) : lancé en root juste avant web, worker et lecture, qui ne tournent
# plus en root. Il leur donne les fichiers de leurs volumes que d'anciennes versions (en root) ont créés.
# Seuls les fichiers qui n'ont pas encore le bon propriétaire sont touchés : quasi rien après la première fois.
# -h : un lien symbolique est changé lui-même, jamais le fichier vers lequel il pointe ; -xdev : jamais un autre disque.
#
# Groupe 0 (root) avec les mêmes droits que le propriétaire : si une mise à jour revient toute seule à l'ancienne
# version (#211), celle-ci tourne en root SANS privilèges (cap_drop ALL : pas de passe-droit sur les fichiers des
# autres) et retrouve ses fichiers par le groupe. Le groupe 0 ne donne aucun droit système.
set -e
donner() {  # donner <uid> <dossier>...
  u="$1"; shift
  for d in "$@"; do
    [ -d "$d" ] || continue
    find "$d" -xdev \( ! -user "$u" -o ! -group 0 \) -exec chown -h "$u:0" {} +
    # jamais chmod sur un lien (il changerait le fichier pointé) : dossiers et fichiers seulement
    find "$d" -xdev -type d ! -perm -070 -exec chmod g+rwx {} +
    find "$d" -xdev -type f ! -perm -060 -exec chmod g+rw {} +
  done
}
donner 10001 /cache /secrets /jeton /tunnel /fichiers   # site et worker (utilisateur claunote, app/Dockerfile)
donner 10002 /modeles                                       # service lecture (utilisateur lecture, lecture/Dockerfile)

# /maj : le site y dépose ses demandes, mais le service maj (root, avec le socket Docker) y écrit aussi. Le dossier est à
# root et « collant » (1777, comme /tmp) : chacun y crée des fichiers, personne ne renomme ni n'efface ceux d'un autre. Quand
# il était au site, un site piraté pouvait échanger le dossier provisoire de infra/maj/sur.sh contre un lien, et faire écrire
# par root une commande dans action.sh : root sur la VM.
# construit/ (versions en service) et sauvegardes/ (copies de la base) : à root seul, créés ici avant que le site ne démarre.
if [ -d /maj ]; then
  chown 0:0 /maj; chmod 1777 /maj
  for d in construit sauvegardes; do
    if [ -L "/maj/$d" ]; then rm -f "/maj/$d"; fi
    mkdir -p "/maj/$d"
  done
  chown -h 0:0 /maj/construit /maj/sauvegardes; chmod 755 /maj/construit; chmod 700 /maj/sauvegardes
  # « || true » : le service maj écrit ici toutes les 3 s, un fichier provisoire peut disparaître pendant le parcours
  find /maj -xdev ! -user 0 -exec chown -h 0:0 {} + || true
  # Aucun lien n'a de raison d'être ici. Laissé, il serait à root et le site ne pourrait plus l'enlever : un « vu » ou un
  # « demande.tmp » qui mène ailleurs bloquait la page Mise à jour pour de bon. Après le chown : ce service n'a pas le droit
  # d'écrire dans le dossier fermé (700) d'un autre.
  find /maj -xdev -type l -exec rm -f {} + || true
  find /maj -xdev -path /maj/sauvegardes -prune -o -type f -exec chmod 644 {} + || true   # lus par le site
  for f in demande demande.tmp locaux_eteints locaux_allumer tunnel_actif tunnel_relancer; do   # ses demandes (maj.py)
    if [ -f "/maj/$f" ] && [ ! -L "/maj/$f" ]; then chown -h 10001:0 "/maj/$f"; fi
  done
  # Compte rendu du service conversion (utilisateur postgres de l'image) : il le remplace à chaque conversion
  if [ -f /maj/conversion.log ] && [ ! -L /maj/conversion.log ]; then chown -h 999:0 /maj/conversion.log; fi
fi
echo "permissions vérifiées"
