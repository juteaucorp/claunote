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
donner 10001 /cache /secrets /jeton /maj /tunnel /fichiers   # site et worker (utilisateur claunote, app/Dockerfile)
donner 10002 /modeles                                       # service lecture (utilisateur lecture, lecture/Dockerfile)
echo "permissions vérifiées"
