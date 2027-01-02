#!/bin/bash
# La mise à jour essayée dans de vrais conteneurs (GitHub, .github/workflows/conteneurs.yml), avec les mêmes commandes
# Docker que « Tout mettre à jour » (infra/maj/action.sh, dont l'enchaînement est essayé par app/tests/test_action_maj.py) :
#
#   version d'avant (PostgreSQL 16) ──► cette version (conversion) ──► relance ──► retour arrière ──► nouvelle mise à jour
#                                            └─► Claude Code remis à une version précise, jeton refusé reconnu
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
# La version d'avant ne démarrait pas avec ces lignes vides (corrigé depuis) ; sur la VM, elles sont remplies
sed -i -E 's/^(KDRIVE_(ID|ETUDES_ID|INBOX_ID))=$/\1=0/' "$AVANT/.env"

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
page_notes() {   # la page Notes, connecté en admin (session créée dans le conteneur : la connexion exige le code 2FA)
  local cookie
  cookie=$(dc "$1" exec -T web python -c 'from claunote import auth, db
cle = (db.secret_session() + (db.etat_valeur("session_generation") or "")).encode()
print(auth.COOKIE + "=" + auth.creer_session(cle, db.compte(1)))' | tail -1)
  # Sans -L : une redirection vers la connexion est un échec, pas une page
  curl -fsS -b "$cookie" http://127.0.0.1:8000/notes > /tmp/notes.html
  grep -q "Note 2000" /tmp/notes.html || { echo "La page Notes ne montre pas les notes."; head -c 600 /tmp/notes.html; return 1; }
  echo "La page Notes montre les notes."
}
worker_travaille() {   # en marche, sans redémarrage, et il écrit dans la base (une mesure par minute)
  local c n; c=$(dc "$1" ps -q worker)
  for _ in $(seq 60); do
    n=$(sql "$1" "SELECT count(*) FROM sante_mesures WHERE le > '$2'")
    [ "$n" = 0 ] || break
    sleep 3
  done
  [ "$n" != 0 ] || { echo "Le worker n'écrit rien dans la base."; return 1; }
  attendu "Worker" "running 0" "$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$c")"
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
demarre=$(date -u +%FT%TZ)
dc "$APRES" up -d --remove-orphans db web worker
vivant
echo "Construction : $((construit - debut)) s ; site coupé : moins de $((SECONDS - construit)) s."
dc "$APRES" logs --no-log-prefix conversion
attendu "PostgreSQL" 19 "$(version "$APRES")"
attendu "Notes" "$notes" "$(sql "$APRES" "$EMPREINTE")"
page_notes "$APRES"
worker_travaille "$APRES" "$demarre"
dc "$APRES" exec -T web pg_dump --version

titre "Claude Code : revenir à une version précise, et reconnaître un forfait refusé"
# Ce que fait « Tout mettre à jour » quand la dernière version ne répond plus (verifier_claude, infra/maj/action.sh)
neuve=$(dc "$APRES" exec -T web claude --version)
essai=0
dc "$APRES" run --rm --no-deps -T -e CLAUDE_CODE_OAUTH_TOKEN=faux web python -m claunote.essai_claude < /dev/null || essai=$?
attendu "Jeton faux refusé (code de fin)" 3 "$essai"
CLAUDE_VERSION=2.1.358 dc "$APRES" build web
attendu "Version demandée" "2.1.358 (Claude Code)" "$(dc "$APRES" run --rm --no-deps -T web claude --version < /dev/null)"
dc "$APRES" build web
attendu "La dernière de nouveau" "$neuve" "$(dc "$APRES" run --rm --no-deps -T web claude --version < /dev/null)"

titre "Relance : rien à refaire"
dc "$APRES" up -d --force-recreate conversion
attendu "Code de fin" 0 "$(docker wait "$(dc "$APRES" ps -aq conversion)")"
dc "$APRES" logs --no-log-prefix --tail 1 conversion | grep -F "rien à faire"

titre "Retour à la version d'avant"
dc "$AVANT" up -d --build --remove-orphans db web worker
vivant
attendu "PostgreSQL" 16 "$(version "$AVANT")"
attendu "Notes" "$notes" "$(sql "$AVANT" "$EMPREINTE")"
sql "$AVANT" "INSERT INTO notes (compte_id, titre) SELECT min(id), 'Écrite après le retour' FROM comptes"
notes=$(sql "$AVANT" "$EMPREINTE")

titre "Nouvelle mise à jour, avec ce qui a été écrit entre-temps"
demarre=$(date -u +%FT%TZ)
dc "$APRES" up -d --build --remove-orphans db web worker
vivant
dc "$APRES" logs --no-log-prefix conversion
attendu "PostgreSQL" 19 "$(version "$APRES")"
attendu "Notes" "$notes" "$(sql "$APRES" "$EMPREINTE")"
page_notes "$APRES"
worker_travaille "$APRES" "$demarre"
titre "Tout est bon"
