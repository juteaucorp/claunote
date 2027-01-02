#!/bin/bash
# Le navigateur de Downdetector (service flaresolverr, infra/flaresolverr/Dockerfile) essayé pour de vrai, avec les réglages
# de docker-compose.yml : il se construit, son Chromium est le dernier de Debian, il démarre et exécute le JavaScript d'une page.
# JAMAIS sur la VM (il efface le service). Il refuse donc de tourner ailleurs que sur GitHub.
set -euo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Réservé à GitHub Actions."; exit 1; }
cd "$(dirname "$0")/../.."
export COMPOSE_PROJECT_NAME=claunote-navigateur COMPOSE_PROFILES=downdetector
sed -e 's/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=essai/' .env.example > .env
bilan() {
  local code=$?
  [ $code = 0 ] || docker compose logs --tail 60 flaresolverr || true
  docker compose down -v > /dev/null 2>&1 || true
  exit $code
}
trap bilan EXIT
dans() { docker compose exec -T flaresolverr "$@"; }
numero() { grep -oE '[0-9]+(\.[0-9]+){3}' | head -1; }

SEMAINE=$(date +%G-%V) docker compose build --pull flaresolverr
image=$(docker compose config --images flaresolverr)
officielle=$(sed -n 's/^FROM //p' infra/flaresolverr/Dockerfile)
avant=$(docker run --rm --entrypoint chromium "$officielle" --version 2> /dev/null | numero)
echo "=== Chromium de l'image officielle : $avant"

docker compose up -d --no-build flaresolverr
chromium=$(dans chromium --version 2> /dev/null | numero)
pilote=$(dans /app/chromedriver --version | numero)
echo "=== Chromium : $chromium, chromedriver : $pilote"
[ "$chromium" = "$pilote" ] || { echo "Chromium et chromedriver n'ont pas la même version."; exit 1; }
[ "$(printf '%s\n' "$avant" "$chromium" | sort -V | tail -1)" = "$chromium" ] || { echo "Chromium plus ancien que l'officiel."; exit 1; }
# Plus aucun correctif de Chromium en attente chez Debian
attente=$(docker run --rm --user root --entrypoint sh "$image" -c 'apt-get update -qq && apt-get -s upgrade | grep "^Inst chromium"' || true)
[ -z "$attente" ] || { echo "Correctifs oubliés : $attente"; exit 1; }
[ "$(dans id -u)" != 0 ] || { echo "Le navigateur tourne en root."; exit 1; }

# Une page servie dans le conteneur : son texte n'existe qu'une fois le JavaScript exécuté
dans sh -c 'mkdir -p /tmp/page && cat > /tmp/page/index.html' <<'PAGE'
<title>essai</title><p id="a">non</p><script>document.getElementById("a").textContent = "calcul " + 6 * 7</script>
PAGE
docker compose exec -d flaresolverr python -m http.server 8377 --bind 127.0.0.1 --directory /tmp/page
for _ in $(seq 60); do dans curl -fs http://127.0.0.1:8191/ 2> /dev/null | grep -q ready && break; sleep 1; done
reponse=$(dans curl -sS -m 60 -H 'Content-Type: application/json' http://127.0.0.1:8191/v1 \
  -d '{"cmd": "request.get", "url": "http://127.0.0.1:8377/", "maxTimeout": 40000}')
echo "$reponse" | jq -e '.status == "ok" and (.solution.response | contains("calcul 42"))' > /dev/null \
  || { echo "Page mal lue : $(echo "$reponse" | head -c 800)"; exit 1; }
echo "=== Page lue, JavaScript exécuté, par $(echo "$reponse" | jq -r .solution.userAgent)"
