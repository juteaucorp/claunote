#!/bin/sh
# Service « permissions » (docker-compose.yml) : lancé en root juste avant web, worker et lecture, qui ne tournent
# plus en root. Il leur donne les fichiers de leurs volumes que d'anciennes versions (en root) ont créés.
# Seuls les fichiers qui n'ont pas encore le bon propriétaire sont touchés : quasi rien après la première fois.
# -h : un lien symbolique est changé lui-même, jamais le fichier vers lequel il pointe ; -xdev : jamais un autre disque.
set -e
donner() {  # donner <uid> <dossier>...
  u="$1"; shift
  for d in "$@"; do
    [ -d "$d" ] || continue
    find "$d" -xdev ! -user "$u" -exec chown -h "$u:$u" {} +
  done
}
donner 10001 /cache /secrets /jeton /maj /tunnel /fichiers   # site et worker (utilisateur claunote, app/Dockerfile)
donner 10002 /modeles                                       # service lecture (utilisateur lecture, lecture/Dockerfile)
echo "permissions vérifiées"
