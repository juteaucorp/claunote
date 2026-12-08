#!/bin/sh
# Répartition du disque par Docker, pour la page État → Disque de la VM (lue par le site dans /maj/disque.json).
# Lancé par conteneurs.sh au plus une fois par heure (« docker system df -v » mesure chaque volume : quelques
# secondes), et tout de suite après « Libérer de la place » ou une mise à jour (disque.sh force).
# Lecture seule : rien n'est supprimé ici.
cd "$DEPOT" || exit 0
SORTIE=/maj/disque.json
if [ "$1" != force ] && [ -f "$SORTIE" ] && [ -z "$(find "$SORTIE" -mmin +60 2>/dev/null)" ]; then exit 0; fi
# Totaux : une ligne JSON par type (Images, Containers, Local Volumes, Build Cache) avec Size et Reclaimable
totaux=$(docker system df --format '{{json .}}' 2>/dev/null | jq -s . 2>/dev/null)
# Détail : chaque image et chaque volume avec sa taille
detail=$(docker system df -v --format json 2>/dev/null | jq -c '{Images: [(.Images // [])[] | {Repository, Tag, Size,
  UniqueSize, Containers}], Volumes: [(.Volumes // [])[] | {Name, Size, Links}],
  BuildCache: ((.BuildCache // []) | length)}' 2>/dev/null)
[ -n "$totaux" ] || exit 0
. "$DEPOT/infra/maj/sur.sh"   # écritures dans /maj sans suivre de lien (voir sur.sh)
sortie=$(jq -n --arg le "$(date -Iseconds)" --arg projet "$(basename "$DEPOT")" --argjson t "$totaux" \
  --argjson d "${detail:-null}" '{le: $le, projet: $projet, totaux: $t, detail: $d}') && printf '%s\n' "$sortie" | sur "$SORTIE"
exit 0
