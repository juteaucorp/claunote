#!/bin/sh
# État des conteneurs de Claunote pour la page État → Santé (lu par le site dans /maj/conteneurs.json).
# Lancé chaque minute par boucle.sh, relu dans le dépôt à chaque fois (il suit les mises à jour du code).
# Lecture seule : docker compose ps et docker stats ne changent rien.
set -e
cd "$DEPOT"
ps=$(docker compose ps -a --format json 2>/dev/null | jq -s 'map(if type == "array" then .[] else . end)
  | map({Name, Service, State, Health, Status, ExitCode})')
stats=$(docker stats --no-stream --format '{{json .}}' 2>/dev/null | jq -s 'map({Name, CPUPerc, MemUsage, MemPerc})')
. "$DEPOT/infra/maj/sur.sh"   # écritures dans /maj sans suivre de lien (voir sur.sh)
jq -n --arg le "$(date -Iseconds)" --argjson ps "${ps:-[]}" --argjson stats "${stats:-[]}" \
  '{le: $le, ps: $ps, stats: $stats}' | sur /maj/conteneurs.json
# Répartition du disque (images, volumes, cache) : au plus une fois par heure, sans gêner l'état des conteneurs
sh "$DEPOT/infra/maj/disque.sh" || true
