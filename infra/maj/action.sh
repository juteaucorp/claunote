#!/bin/sh
# Une action demandée depuis le site. Écrit son avancement dans /maj/etat.json (lu par le site)
# et son détail sur la sortie (/maj/journal.log).
action="$1"
ETAT=/maj/etat.json
. "$DEPOT/infra/maj/sur.sh"   # écritures dans /maj sans suivre de lien (voir sur.sh)
# Journal lisible par le site (qui ne tourne plus en root), même lancé par un ancien boucle.sh qui le crée en 600.
# Par /proc/self/fd/1 : le fichier réellement ouvert pour la sortie, jamais un lien posé à la place de journal.log.
[ -f /proc/self/fd/1 ] && chmod 644 /proc/self/fd/1 2>/dev/null
PROPRIO=$(stat -c %u:%g "$DEPOT")   # propriétaire du dossier Claunote sur la VM
# git tourne en root : il passe même si des fichiers de .git appartiennent à root (un ancien « sudo git pull »)
# ou à un autre utilisateur. Ensuite, rendre() redonne tout au propriétaire du dossier.
# safe.directory : sans ça, git refuse un dépôt qui n'appartient pas à root.
printf '[safe]\n\tdirectory = *\n' > /tmp/.gitconfig
# Dépôt privé : jeton GitHub lu dans le .env de la VM (GITHUB_TOKEN), donné à git par un assistant
# d'identification ; il n'est jamais écrit dans un fichier ni dans le journal.
GITHUB_TOKEN=$(sed -n 's/^GITHUB_TOKEN=//p' "$DEPOT/.env" 2>/dev/null | tail -1 | tr -d "\"' \r")
export GITHUB_TOKEN
if [ -n "$GITHUB_TOKEN" ]; then cat >> /tmp/.gitconfig <<'FIN'
[credential "https://github.com"]
	helper = "!f() { echo username=x-access-token; echo \"password=$GITHUB_TOKEN\"; }; f"
FIN
fi
git_() { HOME=/tmp GIT_TERMINAL_PROMPT=0 git "$@"; }
# Le dépôt a déménagé de ctrljuteau/claunote vers l'organisation juteaucorp : une VM clonée depuis
# l'ancienne adresse est repointée (même forme https ou ssh). Les forks gardent leur propre origin.
ancien=$(git_ -C "$DEPOT" remote get-url origin 2>/dev/null)
case "$ancien" in *github.com[:/]ctrljuteau/claunote*)
  git_ -C "$DEPOT" remote set-url origin "$(echo "$ancien" | sed 's#ctrljuteau/claunote#juteaucorp/claunote#')"
  chown "$PROPRIO" "$DEPOT/.git/config"
  echo "== dépôt GitHub repointé : $(git_ -C "$DEPOT" remote get-url origin)" ;;
esac
rendre() {  # .git et les fichiers suivis par git (jamais .env) reviennent au propriétaire du dossier
  chown -R "$PROPRIO" "$DEPOT/.git"
  git_ ls-files -z | xargs -0 -r chown -h "$PROPRIO" 2>/dev/null
  return 0
}
maintenant() { date -Iseconds; }
ecrire() {  # ecrire <filtre jq> [args jq...] : modifie l'état sans perdre le reste
  f="$1"; shift
  [ -L "$ETAT" ] && rm -f "$ETAT"   # jamais lire au travers d'un lien posé par un autre service
  { jq "$@" "$f" "$ETAT" 2>/dev/null || jq -n "$@" "{} | $f"; } | sur "$ETAT"
}
fin() {  # fin <ok|erreur> <message>
  appliquer_interrupteurs   # demandes faites sur le site PENDANT l'action (« appliqué à la fin »), succès ou échec
  ecrire '.statut=$s | .message=$m | .fin=$t | .fin_estimee=null' --arg s "$1" --arg m "$2" --arg t "$(maintenant)"
  publier
  echo "== $2"
  [ "$1" = ok ] || exit 1
}
# Tunnel Cloudflare allumé depuis le site (Réglages → Configuration du site) : le profil « tunnel » est actif pour
# toutes les commandes docker compose (comme COMPOSE_PROFILES=tunnel dans .env), donc aussi aux mises à jour.
profil_tunnel() {  # relu à chaque demande : le tunnel peut être allumé ou éteint pendant une action
  if [ ! -f /maj/tunnel_actif ]; then unset COMPOSE_PROFILES; return 0; fi   # le .env seul compte
  profils=$(sed -n 's/^COMPOSE_PROFILES=//p' "$DEPOT/.env" 2>/dev/null | tail -1 | tr -d "\"' \r")
  case ",$profils," in *,tunnel,*) ;; *) profils="${profils:+$profils,}tunnel" ;; esac
  export COMPOSE_PROFILES="$profils"
}
profil_tunnel
appliquer_tunnel() {  # demande ponctuelle du site : (re)démarre cloudflared avec le nouveau jeton, ou l'arrête
  [ -f /maj/tunnel_relancer ] || return 0
  rm -f /maj/tunnel_relancer
  profil_tunnel
  if [ -f /maj/tunnel_actif ]; then
    echo "== tunnel Cloudflare allumé depuis le site : (re)démarrage de cloudflared"
    docker compose up -d --force-recreate cloudflared
  else
    echo "== tunnel Cloudflare éteint depuis le site : arrêt de cloudflared"
    docker compose --profile tunnel stop cloudflared
  fi
  return 0
}
services() {   # tout sauf ce service-ci (et sauf les modèles locaux s'ils sont éteints)
  if [ -f /maj/locaux_eteints ]; then docker compose config --services | grep -vx -e maj -e ollama -e lecture
  else docker compose config --services | grep -vx maj; fi
}
# Jamais touchés : les volumes (base, secrets, Caddy, modèles, fichiers) et les images des conteneurs, même arrêtés
# (modèles locaux éteints). Seules les images qu'aucun conteneur n'utilise partent (anciennes versions de
# web/worker/lecture, ancienne Ollama ou PostgreSQL après une montée de version).
elaguer() {  # elaguer <cache gardé, ex. 5gb>
  docker image prune -af > /dev/null 2>&1
  # Option selon la version de Docker : --reserved-space (Docker 28+), --keep-storage avant ; sinon > 7 jours
  docker builder prune -af --reserved-space "$1" > /dev/null 2>&1 \
    || docker builder prune -af --keep-storage "$1" > /dev/null 2>&1 \
    || docker builder prune -af --filter until=168h > /dev/null 2>&1
  return 0
}
modeles_inutiles() {  # modèles Ollama téléchargés qui ne sont plus ceux réglés (ancien modèle après un changement)
  [ -n "$(docker compose ps -q --status running ollama 2>/dev/null)" ] || return 0
  m1=$(sed -n 's/^OLLAMA_MODELE=//p' "$DEPOT/.env" 2>/dev/null | tail -1 | tr -d "\"' \r")
  m2=$(sed -n 's/^OLLAMA_EMBED=//p' "$DEPOT/.env" 2>/dev/null | tail -1 | tr -d "\"' \r")
  # nomic-embed-text, l'ancien modèle par défaut resté dans des .env, est remplacé d'office (app/claunote/modele_sens.py)
  case "$m2" in ''|nomic-embed-text|nomic-embed-text:latest) m2=embeddinggemma:300m-qat-q8_0 ;; esac
  garder=$(printf '%s\n%s\n' "${m1:-qwen2.5:3b}" "$m2")
  docker compose exec -T ollama ollama list 2>/dev/null | awk 'NR > 1 {print $1}' | while read -r m; do
    [ -n "$m" ] || continue
    if echo "$garder" | grep -qxF -e "$m" -e "${m%:latest}"; then continue; fi
    echo "== modèle Ollama inutilisé supprimé : $m"
    docker compose exec -T ollama ollama rm "$m" < /dev/null > /dev/null 2>&1
  done
  return 0
}
DEBUT=$(date +%s)
duree() { s=$(( $(date +%s) - ${1:-$DEBUT} )); [ $s -ge 60 ] && echo "$((s / 60)) min $((s % 60)) s" || echo "$s s"; }
etape() { echo "== $1 ($(duree))"; ecrire '.message=$m' --arg m "$1"; publier; }

# Temps restant d'une mise à jour, d'après la durée des précédentes (/maj/durees.json : 10 dernières de chaque étape).
# Écrit dans l'état (page Mise à jour, bandeau de tous les comptes) et dans infra/maintenance/etat-maj.json, que Caddy
# et le relais servent à la page de maintenance (/__maintenance/etat.json) même quand le site est arrêté.
#
#   construction de chaque service ─▶ redémarrage ─▶ vérification     fin estimée = maintenant + reste des étapes
DUREES=/maj/durees.json
PUBLIC="$DEPOT/infra/maintenance/etat-maj.json"
estime() {  # estime <clé, ex. build.web> <secondes par défaut> : médiane des 5 dernières fois
  [ -L "$DUREES" ] && rm -f "$DUREES"   # jamais lire au travers d'un lien posé par un autre service
  v=$(jq -r --arg c "$1" 'getpath($c | split(".")) // [] | .[-5:] | sort
        | if length == 0 then empty else .[length / 2 | floor] end' "$DUREES" 2>/dev/null)
  case "$v" in ''|*[!0-9]*) echo "$2" ;; *) echo "$v" ;; esac
}
estime_build() {  # estime_build <service> : premières fois sans historique, ordre de grandeur de chaque image
  case "$1" in web) d=240 ;; worker) d=60 ;; lecture) d=600 ;; pronote) d=120 ;; *) d=120 ;; esac
  estime "build.$1" "$d"
}
prevoir() {  # prevoir <secondes restantes> : fin estimée de l'action en cours
  [ "$1" -ge 15 ] 2>/dev/null || set -- 15
  ecrire '.fin_estimee=$f' --arg f "$(date -Iseconds -d "@$(( $(date +%s) + $1 ))")"
  publier
}
publier() {  # copie publique (aucun détail technique) pour la page de maintenance, lisible par Caddy
  [ -d "$DEPOT/infra/maintenance" ] || return 0
  f=$(mktemp "$DEPOT/infra/maintenance/.etat-maj.XXXXXX") || return 0
  jq '(.statut == "en_cours" and (.action == "mettre_a_jour" or .action == "redemarrer")) as $e
       | if $e then {en_cours: true, debut, fin_estimee, etape: .message} else {en_cours: false} end' "$ETAT" > "$f" 2>/dev/null || echo '{"en_cours": false}' > "$f"
  chmod 644 "$f" && mv -f "$f" "$PUBLIC"
}
retenir() {  # retenir <clé> <secondes> : ajoute une durée mesurée à l'historique
  t=$(mktemp /tmp/durees.XXXXXX)
  { jq --arg c "$1" --argjson d "$2" 'setpath($c | split("."); ((getpath($c | split(".")) // []) + [$d])[-10:])' \
      "$DUREES" 2>/dev/null || jq -n --arg c "$1" --argjson d "$2" 'setpath($c | split("."); [$d])'; } > "$t"
  [ -s "$t" ] && sur "$DUREES" < "$t"
  rm -f "$t"
}

# Ce qui tourne vraiment : pour chaque service, la version du code avec laquelle il a été construit et
# (re)démarré la dernière fois, notée dans le volume maj. On compare le code à CETTE version, pas à celle
# d'avant le git pull : un « git pull » fait à la main ou une mise à jour qui avait échoué ne laissent
# plus l'ancien code tourner sous un « Mis à jour ».
MARQUES=/maj/construit
if [ -L "$MARQUES" ]; then rm -f "$MARQUES"; fi
mkdir -p "$MARQUES"
# Modèles locaux éteints depuis le site (page Analyses) : Ollama et lecture restent arrêtés, jamais reconstruits
LOCAUX="ollama lecture"
locaux_eteints() { [ -f /maj/locaux_eteints ]; }
if locaux_eteints; then CONSTRUITS="web worker pronote"; else CONSTRUITS="web worker lecture pronote"; fi
# Facultatif (profil « downdetector ») : seulement s'il est allumé, et sa construction ratée n'arrête pas la mise à jour
if services 2>/dev/null | grep -qx flaresolverr; then CONSTRUITS="$CONSTRUITS flaresolverr"; fi
dossier_de() {
  case "$1" in web|worker) echo "app/" ;; lecture) echo "lecture/" ;; pronote) echo "pronote/" ;;
               caddy|flaresolverr) echo "infra/$1/" ;; esac
}
a_jour() {  # a_jour <service> : vrai si ce qui tourne correspond au code actuel du dépôt
  base=$(cat "$MARQUES/$1" 2>/dev/null) || return 1        # jamais noté : on ne sait pas, donc non
  git_ cat-file -e "$base^{commit}" 2>/dev/null || return 1
  changes=$(git_ diff --name-only "$base" HEAD)
  echo "$changes" | grep -qx "docker-compose.yml" && return 1
  ! echo "$changes" | grep -q "^$(dossier_de "$1")"
}
image_perimee() {  # image_perimee <service> : construite il y a plus de RAFRAICHIR_JOURS (ou date inconnue)
  # À refaire même sans code neuf, pour prendre les correctifs de sécurité de son image de base (Node, Python, Debian,
  # OpenSSL…). Le tag (node:26-slim…) ne bouge pas, mais son contenu si : sans ça, la VM gardait pour toujours la
  # version téléchargée la première fois (ex. Node 26 sans les 17 failles corrigées en 26.15.0, décembre 2026).
  [ -z "$(find "$MARQUES/$1.image" -mtime -"${RAFRAICHIR_JOURS:-7}" 2>/dev/null)" ]
}
export SEMAINE=$(date +%G-%V)   # web, worker, flaresolverr : paquets Debian repris chaque semaine (app/Dockerfile)
images_perimees() { for svc in $CONSTRUITS; do image_perimee "$svc" && printf '%s ' "$svc"; done; }
a_installer() {  # services dont la version en service est en retard sur le code de la VM
  for svc in $CONSTRUITS caddy; do a_jour "$svc" || printf '%s ' "$svc"; done
}
en_service() {  # commit que le site fait vraiment tourner ; rien si on ne sait pas
  base=$(cat "$MARQUES/web" 2>/dev/null) && git_ cat-file -e "$base^{commit}" 2>/dev/null && echo "$base"
}
noter_installe() { for svc in $CONSTRUITS caddy; do git_ rev-parse HEAD | sur "$MARQUES/$svc"; done; }

appliquer_locaux() {  # l'interrupteur du site : arrête les modèles locaux, ou les relance sur demande
  if locaux_eteints; then
    if [ -n "$(docker compose ps -q --status running $LOCAUX 2>/dev/null)" ]; then
      echo "== modèles locaux éteints depuis le site : arrêt de $LOCAUX"
      docker compose stop $LOCAUX
    fi
  elif [ -f /maj/locaux_allumer ]; then
    rm -f /maj/locaux_allumer
    echo "== modèles locaux rallumés depuis le site"
    if ! a_jour lecture || image_perimee lecture; then   # le code a pu changer pendant qu'il était éteint
      docker compose build --pull lecture && git_ rev-parse HEAD | sur "$MARQUES/lecture" && date -Iseconds | sur "$MARQUES/lecture.image"
    fi
    docker compose up -d $LOCAUX
  fi
}
appliquer_interrupteurs() { appliquer_locaux; appliquer_tunnel; }   # au début et à la fin de chaque action

releve() {  # processeur et mémoire de chaque conteneur, pour la page Analyses
  conso=$(docker stats --no-stream --format '{{json .}}' 2>/dev/null \
    | jq -c '{nom: (.Name | sub("^[^-]+-"; "") | sub("-[0-9]+$"; "")), cpu: .CPUPerc, mem: (.MemUsage | split(" / ")[0])}' \
    | jq -s . 2>/dev/null) || return 0
  [ -n "$conso" ] && ecrire '.conso=$c | .conso_le=$t' --argjson c "$conso" --arg t "$(maintenant)"
  return 0
}

decrire() {  # version installée et nouveautés disponibles sur GitHub
  if ! erreur=$(git_ fetch --quiet origin 2>&1); then
    echo "$erreur"; rendre
    raison=$(echo "$erreur" | tail -1)
    case "$erreur" in *Username*|*Authentication*|*"403"*|*"not found"*)
      raison="GitHub refuse l'accès (dépôt privé) : ajoute GITHUB_TOKEN dans le .env de la VM." ;; esac
    return 1
  fi
  amont=$(git_ rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || echo origin/main)
  nouveautes=$(git_ log --format='%h%x09%cI%x09%s' "HEAD..$amont" | head -50 \
    | jq -R 'split("\t") | {id: .[0], le: .[1], titre: .[2]}' | jq -s .)
  ecrire '.version={id: $id, le: $le, titre: $titre, branche: $b} | .nouveautes=$n | .retard=($n|length)
          | .modifs_locales=$ml | .verifie=$t | .a_installer=($ai | split(" ") | map(select(. != "")))
          | .images_perimees=($ip | split(" ") | map(select(. != "")))' \
    --arg ai "$(a_installer)" --arg ip "$(images_perimees)" \
    --arg id "$(git_ rev-parse --short HEAD)" --arg le "$(git_ log -1 --format=%cI)" \
    --arg titre "$(git_ log -1 --format=%s)" --arg b "$(git_ rev-parse --abbrev-ref HEAD)" \
    --argjson n "$nouveautes" --argjson ml "$(git_ status --porcelain --untracked-files=no | wc -l | tr -d ' ')" \
    --arg t "$(maintenant)"
  rendre   # fetch et status ont pu écrire dans .git en root
}

# Retour arrière automatique. Avant de construire, l'image en service de chaque service reconstruit est gardée
# sous un autre nom (claunote-precedent/<service>:avant, aucune copie : un simple nom de plus). Après le
# redémarrage, la santé est vérifiée ; si la nouvelle version ne démarre pas, le code revient au commit d'avant
# et chaque service reprend son ancienne image, sans rien reconstruire (une minute au lieu de dix).
#
#   git pull ─▶ garder images ─▶ build ─▶ up -d ─▶ santé OK ? ── oui ─▶ noter, élaguer, « Mis à jour »
#                                                      └── non ─▶ git reset --keep <avant> + anciennes images + up -d
SAUVES=""   # « service=image » gardés pour un retour arrière
garder_images() {  # garder_images <services…>
  for svc in "$@"; do
    c=$(docker compose ps -aq "$svc" 2>/dev/null | head -1)
    [ -n "$c" ] || continue   # pas de conteneur (service jamais lancé) : rien à garder
    nom=$(docker inspect -f '{{.Config.Image}}' "$c" 2>/dev/null) || continue
    id=$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null) || continue
    if docker tag "$id" "claunote-precedent/$svc:avant" 2>/dev/null; then SAUVES="$SAUVES $svc=$nom"; fi
  done
}
images_neuves() {  # vrai si au moins une image gardée a été remplacée depuis (mise de côté ne veut pas dire changée)
  for p in $SAUVES; do
    [ "$(docker image inspect -f '{{.Id}}' "claunote-precedent/${p%%=*}:avant" 2>/dev/null)" \
      = "$(docker image inspect -f '{{.Id}}' "${p#*=}" 2>/dev/null)" ] || return 0
  done
  return 1
}
oublier_images() {  # le nom en plus seulement : l'image part ensuite avec les autres anciennes (elaguer)
  for p in $SAUVES; do docker rmi "claunote-precedent/${p%%=*}:avant" > /dev/null 2>&1; done
  SAUVES=""
}
# Claude Code neuf : essayé avec le vrai forfait AVANT le redémarrage (app/claunote/essai_claude.py). S'il ne répond plus,
# la version en service est gardée et tout le reste est mis à jour ; la suivante sera essayée à la prochaine mise à jour.
#
#   image neuve ─▶ autre version de Claude Code ? ─ non ─▶ rien à essayer
#                     └─ oui ─▶ « Réponds OK » ─ répond ─▶ adoptée
#                                  └─ refuse ─▶ image refaite avec la version en service ─ répond ─▶ gardée
#                                                  └─ refuse aussi ─▶ la version n'y est pour rien (jeton expiré…) : la neuve
CLAUDE_GARDE=""   # phrase du message de fin quand une version est gardée
version_claude() { grep -oE '^[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.-]*' | head -1; }
essai_claude() {  # essai_claude <service> : 0 répond, 3 refuse, autre : on ne sait pas ; $raison_claude dit pourquoi
  sortie=$(docker compose run --rm --no-deps -T "$1" python -m claunote.essai_claude < /dev/null 2>&1); code=$?
  raison_claude=$(echo "$sortie" | tail -1 | cut -c1-300)
  echo "== essai de Claude Code $2 : ${raison_claude:-aucune réponse} (code $code)"
  return $code
}
verifier_claude() {  # verifier_claude <service qui vient d'être construit> ; faux si l'image n'a pas pu être refaite
  neuve=$(docker compose run --rm --no-deps -T "$1" claude --version < /dev/null 2>/dev/null | version_claude)
  ancienne=$(docker compose exec -T web claude --version < /dev/null 2>/dev/null | version_claude)
  [ -n "$neuve" ] && [ "$neuve" = "$ancienne" ] && return 0
  etape "Essai de Claude Code ${neuve:-(version inconnue)} avec ton forfait…"
  essai_claude "$1" "${neuve:-?}"; code=$?
  [ $code = 0 ] && { ecrire '.claude=null'; return 0; }
  [ $code = 3 ] && [ -n "$ancienne" ] || return 0   # on ne sait pas, ou aucune version où revenir : la neuve
  raison_neuve=$raison_claude
  etape "Claude Code $neuve ne répond pas : retour à la version ${ancienne}…"
  export CLAUDE_VERSION="$ancienne"   # vaut aussi pour le worker, construit juste après
  docker compose build "$1" || return 1
  if essai_claude "$1" "$ancienne"; then
    CLAUDE_GARDE=" Claude Code reste en version $ancienne : la ${neuve:-nouvelle} ne répond pas avec ton forfait."
    ecrire '.claude={gardee: $g, refusee: $n, raison: $r, le: $t}' --arg g "$ancienne" --arg n "$neuve" \
      --arg r "$raison_neuve" --arg t "$(maintenant)"
    return 0
  fi
  echo "== l'ancienne version ne répond pas non plus : le problème vient d'ailleurs (jeton expiré ?), la neuve est gardée"
  unset CLAUDE_VERSION
  ecrire '.claude=null'
  docker compose build "$1"
}
# Services sans lesquels Claunote ne marche pas (Ollama et lecture peuvent être éteints depuis le site)
CRITIQUES="web worker pronote"
etat_de() {  # « running 0 » : état du conteneur et nombre de redémarrages automatiques
  c=$(docker compose ps -aq "$1" 2>/dev/null | head -1)
  [ -n "$c" ] && docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$c" 2>/dev/null
}
site_repond() {  # /vivant : le site répond et joint la base (demandé de l'intérieur du conteneur web)
  docker compose exec -T web python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/vivant', timeout=5)" > /dev/null 2>&1
}
sante_ok() {  # vrai si le site répond et que rien ne redémarre en boucle ; sinon $panne dit pourquoi
  panne=""
  t=$(date +%s)
  until site_repond; do   # le démarrage (mise à jour de la base) peut prendre un moment
    if [ $(( $(date +%s) - t )) -ge "${ATTENTE_SANTE:-300}" ]; then
      panne="le site ne répond pas au bout de $(duree $t)"; return 1
    fi
    sleep 5
  done
  vus=$(for s in $CRITIQUES; do echo "$s $(etat_de "$s")"; done)
  sleep "${OBSERVATION_SANTE:-45}"   # un service qui plante au démarrage redémarre plusieurs fois pendant ce temps
  for s in $CRITIQUES; do
    e=$(etat_de "$s")
    case "$e" in running*) ;; *) panne="$s ne tourne pas (${e:-aucun conteneur})"; return 1 ;; esac
    [ "$s $e" = "$(echo "$vus" | grep "^$s ")" ] || { panne="$s redémarre en boucle"; return 1; }
  done
  site_repond || { panne="le site ne répond plus"; return 1; }
}
raison_conversion() {  # raison_conversion <depuis> : pourquoi le passage de la base à PostgreSQL 19 a échoué, s'il a échoué
  # Écrite par le service « conversion » (infra/postgres/convertir.sh), que le retour arrière efface avec son journal
  f=/maj/conversion.log
  [ -f "$f" ] && [ ! -L "$f" ] && [ "$(stat -c %Y "$f")" -ge "$1" ] || return 0
  sed -n 's/.*ÉCHEC : //p' "$f" | tail -1 | cut -c1-300
}
revenir() {  # revenir <commit d'avant> <commit refusé> : appelé quand la nouvelle version ne démarre pas
  pourquoi="$panne"
  if [ "$1" = "$2" ] && ! images_neuves; then   # ni code ni image neufs : rien à défaire, la panne vient d'ailleurs
    docker compose logs --no-color --tail=30 $CRITIQUES 2>&1 | tail -90
    oublier_images
    fin erreur "Après le redémarrage, $pourquoi. Aucune version neuve installée, donc pas de retour arrière : voir le journal."
  fi
  etape "La nouvelle version ne démarre pas ($pourquoi) : retour à la version d'avant…"
  echo "== derniers messages des services (pour comprendre la panne) :"
  docker compose logs --no-color --tail=30 $CRITIQUES 2>&1 | tail -90
  # --keep : revient au commit d'avant sans jamais effacer une modification faite à la main sur la VM
  # Index relu d'abord : rendre() a changé la date des fichiers (chown), et git les croirait modifiés à la main
  git_ update-index -q --refresh
  git_ reset --keep "$1"; code=$?; rendre
  for p in $SAUVES; do docker tag "claunote-precedent/${p%%=*}:avant" "${p#*=}"; done
  docker compose up -d --no-build --remove-orphans $(services)
  if [ -n "$relancer" ]; then docker compose restart $relancer; fi
  ecrire '.retour={de: $de, vers: $vers, raison: $r, le: $t}' --arg de "$(echo "$2" | cut -c1-7)" \
    --arg vers "$(echo "$1" | cut -c1-7)" --arg r "$pourquoi" --arg t "$(maintenant)"
  decrire
  [ $code = 0 ] || fin erreur "La nouvelle version ne démarrait pas ($pourquoi). Anciennes images remises, mais le code n'a pas pu revenir en arrière sur la VM (modification à la main ? voir le journal)."
  if sante_ok; then
    oublier_images
    fin erreur "Retour arrière automatique : la nouvelle version ne démarrait pas ($pourquoi). La version $(echo "$1" | cut -c1-7) tourne de nouveau, rien n'est perdu."
  fi
  fin erreur "La nouvelle version ne démarrait pas et l'ancienne non plus après le retour arrière ($panne) : voir le journal."
}

# Pendant l'action, la boucle du service ne signe plus sa présence (/maj/vu) : on la signe ici, dans un
# fichier à part, toutes les 10 s. Sans ça, le site croyait le service arrêté au bout d'une minute et
# proposait une commande à lancer à la main… en pleine mise à jour.
( while :; do date -Iseconds | sur /maj/action-vu; sleep 10; done ) &
BATTEMENT=$!
EN_PAUSE=""   # services mis en pause pour la construction : toujours relancés à la sortie, même après un échec
trap 'kill $BATTEMENT 2>/dev/null; rm -f /maj/action-vu; [ -n "$EN_PAUSE" ] && ! locaux_eteints && docker compose up -d $EN_PAUSE >/dev/null 2>&1; publier' EXIT

ecrire '.action=$a | .statut="en_cours" | .debut=$t | .fin=null | .message=null | .fin_estimee=null' \
  --arg a "$action" --arg t "$(maintenant)"
publier
echo "== $action ($(maintenant))"
appliquer_interrupteurs
case "$action" in
  verifier)
    releve
    decrire || fin erreur "Vérification impossible : $raison"
    fin ok "Vérifié." ;;
  mettre_a_jour)
    decrire || fin erreur "Récupération impossible, rien n'a été changé : $raison"
    avant=$(git_ rev-parse HEAD)
    git_ pull --ff-only; ok=$?; rendre
    [ $ok = 0 ] || fin erreur "git pull refusé, rien n'a été changé (fichier modifié à la main sur la VM ? voir le journal)."
    apres=$(git_ rev-parse HEAD)
    # « avant » = la version en service, pas celle d'avant ce git pull : si un clic précédent a récupéré le code puis
    # échoué, les deux diffèrent, et la base serait migrée sans copie, sans version où revenir. Une version en service
    # hors de cette branche (changée à la main) ne sert qu'à chercher les migrations : y revenir casserait la branche.
    service=$(en_service)
    if [ -n "$service" ] && git_ merge-base --is-ancestor "$service" "$apres"; then avant="$service"; fi
    construire="" ; relancer="" ; CONSTRUITES=""
    for svc in $CONSTRUITS; do
      if ! a_jour "$svc" || image_perimee "$svc"; then construire="$construire $svc"; fi
    done
    # Caddyfile changé : « up -d » ne le voit pas, il faut redémarrer (le relais du tunnel aussi, s'il tourne)
    if ! a_jour caddy; then
      relancer="caddy"
      [ -n "$(docker compose ps -q relais 2>/dev/null)" ] && relancer="caddy relais"
    fi
    reste=$(( $(estime redemarrage 40) + $(estime sante 60) ))
    for svc in $construire; do reste=$(( reste + $(estime_build "$svc") )); done
    prevoir "$reste"
    if [ -n "$construire" ]; then
      # Mémoire basse : Ollama (~2,3 Go) et le service lecture (~1,5 Go) en pause le temps de construire ;
      # « up -d » plus bas les relance. Une construction (pip, PyTorch) à côté de tout le reste peut sinon
      # saturer la VM.
      libre=$(awk '/MemAvailable/ {print int($2 / 1024)}' /proc/meminfo)
      if [ "${libre:-0}" -lt 3000 ] && ! locaux_eteints; then
        echo "== mémoire libre : $libre Mo → Ollama et le service lecture en pause pendant la construction"
        docker compose stop ollama lecture >/dev/null 2>&1 && EN_PAUSE="ollama lecture"
      fi
      # Construire d'abord : le site reste en ligne pendant la construction, coupé seulement au redémarrage.
      # Un service à la fois : plusieurs constructions en parallèle multiplient la mémoire utilisée.
      garder_images $construire   # pour revenir en une minute si la nouvelle version ne démarre pas
      t=$(date +%s)
      MESURES=""   # « service=secondes » retenus une fois la mise à jour réussie
      claude_vu=""
      for svc in $construire; do
        etape "Construction de $svc…"
        prevoir "$reste"
        ts=$(date +%s)
        # --pull : image de base retéléchargée si elle a reçu des correctifs (sinon celle en cache, pour toujours)
        if ! docker compose build --pull "$svc"; then
          # Une ancienne image suffit à FlareSolverr ; sa date n'est pas notée, donc nouvel essai à la prochaine mise à jour
          if [ "$svc" = flaresolverr ] && docker image inspect "$(docker compose config --images flaresolverr)" > /dev/null 2>&1; then
            echo "== construction de flaresolverr ratée : l'image d'avant reste en service"; continue
          fi
          oublier_images; fin erreur "Échec de la construction de $svc : l'ancienne version tourne toujours."
        fi
        case "$svc" in web|worker)   # même image pour les deux : un seul essai
          if [ -z "$claude_vu" ]; then
            verifier_claude "$svc" || { oublier_images; fin erreur "Claude Code $neuve ne répond pas avec ton forfait, et l'image n'a pas pu être refaite avec la version $ancienne : l'ancienne version tourne toujours."; }
            claude_vu=oui
          fi ;;
        esac
        CONSTRUITES="$CONSTRUITES $svc"   # date notée une fois la santé vérifiée (RAFRAICHIR_JOURS)
        MESURES="$MESURES $svc=$(( $(date +%s) - ts ))"
        reste=$(( reste - $(estime_build "$svc") ))
      done
      echo "== construit en $(duree $t)"
    else
      echo "== rien à reconstruire : ce qui tourne correspond déjà au code"
    fi
    # Images prises telles quelles (Caddy, PostgreSQL, cloudflared, Ollama) : correctifs de sécurité de leur tag
    # (caddy:2.11-alpine reçoit les 2.11.x, pgvector:pg19 les 19.x). Gardées d'abord pour le retour arrière.
    # Docker Hub injoignable : on continue avec celles déjà là.
    etape "Correctifs de sécurité des images…"
    tirees=$(docker compose config --format json 2>/dev/null \
      | jq -r '.services | to_entries[] | select(.value.build == null) | .key' | grep -vx maj)
    tirees=$(for svc in $tirees; do services | grep -qx "$svc" && printf '%s ' "$svc"; done)
    if [ -n "$tirees" ]; then
      garder_images $tirees
      docker compose pull --quiet $tirees || echo "== images non retéléchargées (Docker Hub injoignable ?) : on garde celles-ci"
    fi
    # Nouvelle migration de la base (app/claunote/migrations) : copie de la base AVANT que le nouveau code ne la
    # modifie au démarrage. Les migrations n'enlèvent jamais rien (l'ancien code marche sur la nouvelle base, d'où
    # un retour arrière sans danger) : cette copie est le filet si une migration abîme des données. 3 gardées.
    # Version en service inconnue : copie aussi, par prudence.
    if [ -z "$service" ] || [ -n "$(git_ diff --name-only "$service" "$apres" -- app/claunote/migrations)" ]; then
      etape "Copie de la base avant sa mise à jour…"
      # Dossier à root seul (700) : le site, qui écrit aussi dans /maj, ne peut ni y lire la copie ni y poser un lien
      [ -L /maj/sauvegardes ] && rm -f /maj/sauvegardes
      mkdir -p /maj/sauvegardes && chown 0:0 /maj/sauvegardes && chmod 700 /maj/sauvegardes
      copie="/maj/sauvegardes/avant-$(echo "$apres" | cut -c1-7).dump"
      tmp=$(mktemp /maj/sauvegardes/.copie.XXXXXX)
      if docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$tmp" && [ -s "$tmp" ]; then
        chmod 600 "$tmp" && mv -f "$tmp" "$copie"
        echo "== base copiée dans $copie ($(du -h "$copie" | cut -f1))"
        ecrire '.copie_base=$c' --arg c "$copie"
        ls -1t /maj/sauvegardes/avant-*.dump 2>/dev/null | tail -n +4 | xargs -r rm -f
      else
        rm -f "$tmp"
        oublier_images
        fin erreur "Copie de la base impossible avant sa mise à jour : rien n'a été redémarré, l'ancienne version tourne toujours."
      fi
    fi
    etape "Redémarrage des services modifiés…"
    prevoir $(( $(estime redemarrage 40) + $(estime sante 60) ))
    t=$(date +%s)
    # up -d ne recrée que les conteneurs dont l'image ou la configuration a changé
    if ! docker compose up -d --remove-orphans $(services); then
      docker compose logs --no-color --tail=40 conversion 2>/dev/null
      panne=$(raison_conversion "$t")
      panne="${panne:+base de données non convertie : }${panne:-échec du redémarrage}"; revenir "$avant" "$apres"
    fi
    if [ -n "$relancer" ] && ! docker compose restart $relancer; then
      panne="échec du redémarrage de $relancer"; revenir "$avant" "$apres"
    fi
    echo "== redémarré en $(duree $t)"
    d_redemarrage=$(( $(date +%s) - t ))
    etape "Vérification que la nouvelle version démarre bien…"
    prevoir "$(estime sante 60)"
    t=$(date +%s)
    sante_ok || revenir "$avant" "$apres"
    retenir sante $(( $(date +%s) - t ))
    retenir redemarrage "$d_redemarrage"
    for m in ${MESURES:-}; do retenir "build.${m%%=*}" "${m#*=}"; done
    echo "== santé OK : le site répond, $CRITIQUES tournent sans redémarrer"
    oublier_images
    ecrire '.retour=null'
    for svc in $CONSTRUITES; do date -Iseconds | sur "$MARQUES/$svc.image"; done
    noter_installe   # seulement ici : une étape ratée plus haut sera refaite à la prochaine mise à jour
    # Anciennes images (toutes celles qu'aucun conteneur n'utilise) et cache de construction : rendus à chaque
    # mise à jour, sans attendre « Libérer de la place ». Chaque construction du service lecture laisse ~2 Go
    # (PyTorch, Docling) : seuls les 5 Go les plus récents du cache sont gardés (pas de retéléchargement).
    elaguer 5gb
    sh "$DEPOT/infra/maj/disque.sh" force
    decrire
    installes=$(echo $CONSTRUITES $relancer)
    if [ "$avant" = "$apres" ]; then
      quoi="rien de neuf sur GitHub, version $(echo "$apres" | cut -c1-7) installée"
    else
      quoi="$(echo "$avant" | cut -c1-7) → $(echo "$apres" | cut -c1-7)"
    fi
    fin ok "Mis à jour en $(duree) : $quoi$([ -n "$installes" ] && echo " (reconstruits : $installes)").$CLAUDE_GARDE" ;;
  redemarrer)
    prevoir "$(estime redemarrage 40)"
    t=$(date +%s)
    docker compose restart web worker || fin erreur "Échec du redémarrage (voir le journal)."
    retenir redemarrage $(( $(date +%s) - t ))
    fin ok "Site et worker redémarrés." ;;
  nettoyer)
    avant=$(df -h / | awk 'NR==2 {print $4}')
    etape "Anciennes images et cache de construction…"
    # 1 Go de cache gardé : la mise à jour suivante ne retélécharge que PyTorch au pire (~200 Mo)
    elaguer 1gb
    etape "Anciens modèles Ollama…"
    modeles_inutiles
    sh "$DEPOT/infra/maj/disque.sh" force
    fin ok "Nettoyé : espace libre $avant → $(df -h / | awk 'NR==2 {print $4}')." ;;
esac
