#!/bin/bash
# Essai de « Tout mettre à jour » dans de vrais conteneurs (GitHub, .github/workflows/conteneurs.yml) :
#
#   version d'avant (PostgreSQL 16) ──► cette version (conversion) ──► relance ──► retour arrière ──► nouvelle mise à jour
#
# JAMAIS sur la VM : il crée puis efface des volumes. Il refuse donc de tourner ailleurs que sur GitHub.
#   bash infra/essai/mise-a-jour.sh <dossier de la version d'avant> <dossier de cette version>
set -euo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Réservé à GitHub Actions : cet essai efface des volumes."; exit 1; }
AVANT=$(cd "$1" && pwd); APRES=$(cd "$2" && pwd)
export COMPOSE_PROJECT_NAME=claunote-essai   # même nom pour les deux versions : elles partagent leurs volumes, comme sur la VM

dc() { local d=$1; shift; docker compose --project-directory "$d" -f "$d/docker-compose.yml" "$@"; }
titre() { echo; echo "=== $*"; }
bilan() {
  local code=$?
  if [ $code != 0 ]; then
    titre "ÉCHEC : état et journaux"
    dc "$APRES" ps -a || true
    dc "$APRES" logs --tail 80 db conversion permissions web worker || true
  fi
  dc "$APRES" down -v --remove-orphans > /dev/null 2>&1 || true
  exit $code
}
trap bilan EXIT

for d in "$AVANT" "$APRES"; do
  sed -e 's/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=essai/' "$d/.env.example" > "$d/.env"
  echo "STOCKAGE=local" >> "$d/.env"
done

sql() { dc "$1" exec -T db psql -U claunote -d claunote -XAtq -v ON_ERROR_STOP=1 -c "$2"; }
vivant() {   # le site répond et joint sa base, comme le vérifie le service maj
  for _ in $(seq 90); do
    if curl -fsS -o /dev/null http://127.0.0.1:8000/vivant 2> /dev/null; then echo "Le site répond."; return; fi
    sleep 2
  done
  echo "Le site ne répond pas après 3 minutes."; return 1
}
attendu() { [ "$2" = "$3" ] || { echo "$1 : « $3 » au lieu de « $2 »."; return 1; }; echo "$1 : $3"; }
version() { sql "$1" "SELECT current_setting('server_version_num')::int / 10000"; }
page() {   # une page, connecté en admin
  local jar; jar=$(mktemp)
  curl -fsS -o /dev/null -c "$jar" -H "Origin: http://127.0.0.1:8000" --data-urlencode utilisateur=admin \
    --data-urlencode mot_de_passe=claunote http://127.0.0.1:8000/connexion
  curl -fsSL -b "$jar" -c "$jar" -o /dev/null -w '%{http_code}' "http://127.0.0.1:8000$1"
}

titre "Version d'avant, en PostgreSQL 16"
dc "$AVANT" up -d --build db web
vivant
attendu "PostgreSQL" 16 "$(version "$AVANT")"
sql "$AVANT" "INSERT INTO notes (compte_id, titre, contenu)
  SELECT (SELECT min(id) FROM comptes), 'Note ' || n, repeat('élève à Noël, 5 € · ', 50) || n FROM generate_series(1, 2000) n"
EMPREINTE="SELECT count(*) || ' ' || md5(string_agg(titre || contenu, '' ORDER BY id)) FROM notes"
notes=$(sql "$AVANT" "$EMPREINTE")

titre "Mise à jour vers cette version"
debut=$SECONDS
dc "$APRES" build web worker pronote
construit=$SECONDS
dc "$APRES" up -d db web worker
vivant
echo "Construction : $((construit - debut)) s ; site coupé : moins de $((SECONDS - construit)) s."
dc "$APRES" logs --no-log-prefix conversion
attendu "PostgreSQL" 19 "$(version "$APRES")"
attendu "Notes" "$notes" "$(sql "$APRES" "$EMPREINTE")"
attendu "Page Notes" 200 "$(page /notes)"
sleep 20
attendu "Redémarrages du worker" 0 "$(docker inspect -f '{{.RestartCount}}' "$(dc "$APRES" ps -q worker)")"
dc "$APRES" exec -T web pg_dump --version

titre "Relance : rien à refaire"
dc "$APRES" up -d --force-recreate conversion
attendu "Code de fin" 0 "$(docker wait "$(dc "$APRES" ps -aq conversion)")"
dc "$APRES" logs --no-log-prefix --tail 1 conversion | grep -F "rien à faire"

titre "Retour à la version d'avant"
dc "$AVANT" up -d --build db web
vivant
attendu "PostgreSQL" 16 "$(version "$AVANT")"
attendu "Notes" "$notes" "$(sql "$AVANT" "$EMPREINTE")"
sql "$AVANT" "INSERT INTO notes (compte_id, titre) SELECT min(id), 'Écrite après le retour' FROM comptes"
notes=$(sql "$AVANT" "$EMPREINTE")

titre "Nouvelle mise à jour, avec ce qui a été écrit entre-temps"
dc "$APRES" up -d --build db web worker
vivant
dc "$APRES" logs --no-log-prefix conversion
attendu "PostgreSQL" 19 "$(version "$APRES")"
attendu "Notes" "$notes" "$(sql "$APRES" "$EMPREINTE")"
titre "Tout est bon"
