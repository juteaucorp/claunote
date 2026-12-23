#!/bin/bash
# Service « conversion » (docker-compose.yml) : passe la base de PostgreSQL 16 à 19, une seule fois, avant le site.
#
#   volume pgdata (16) ──lecture seule──► copie jetable ──► serveur 16 local (sans réseau)
#                                                              │ pg_dump | pg_restore, en une transaction
#   volume pgdata19 (service db) ◄── nom définitif + marque ◄── comparaison ◄── <base>_conversion
#                                      (d'un seul coup)         (inventaire.sql)
#
# - L'ancien volume est monté en LECTURE SEULE : la base en 16 reste telle quelle, un retour arrière la retrouve.
# - Le site attend la fin de ce service, et la base n'existe sous son vrai nom qu'une fois complète et vérifiée : il ne
#   peut pas démarrer sur une base vide ou à moitié remplie. Un échec bloque le démarrage (donc : retour arrière).
# - Coupé au milieu : la base inachevée (<base>_conversion) est effacée et tout est refait au démarrage suivant.
# - Lancé à chaque « docker compose up » : déjà converti, il s'arrête en moins d'une seconde.
# - Après un retour arrière, la base en 16 a resservi : la conversion est refaite (l'autre base est mise de côté, pas
#   effacée). Si les DEUX ont servi, il refuse de choisir : voir docs/installation.md.
#
# Codes de sortie (visibles dans le journal de mise à jour : « conversion … exit N ») :
#   3 pas assez de place   4 ancienne base illisible   5 copie incomplète ou différente   6 deux bases qui ont servi
#   7 l'ancienne base sert encore   8 PostgreSQL 19 ne répond pas ou dans un état inattendu   1 autre
set -uo pipefail
ANCIEN=${CONVERSION_ANCIEN:-/var/lib/postgresql/data}
TRAVAIL=${CONVERSION_TRAVAIL:-/var/tmp/conversion}
BIN=${CONVERSION_BIN:-/usr/lib/postgresql/16/bin}
RAPPORT=${CONVERSION_RAPPORT:-/maj/conversion.log}   # relisible après un retour arrière, qui efface ce conteneur
ICI=$(cd "$(dirname "$0")" && pwd)
BASE=$POSTGRES_DB; TEMPO="${BASE}_conversion"
ATTENTE=${CONVERSION_ATTENTE:-180}
export PGUSER=$POSTGRES_USER PGCONNECT_TIMEOUT=10
CHOIX=${1:-}
DEBUT=$SECONDS; SUIVI=""; JOURNAL=""

dire() {
  local l; l="$(date '+%d/%m %H:%M:%S') [$((SECONDS - DEBUT)) s] $*"
  echo "$l"; JOURNAL+="$l"$'\n'
}
rapport() {   # fichier neuf puis renommé : un lien posé là par un autre service est remplacé, jamais suivi
  local f; f=$(mktemp "$(dirname "$RAPPORT")/.conversion.XXXXXX" 2>/dev/null) || return 0
  { printf '%s' "$JOURNAL" > "$f" && chmod 644 "$f" && mv -f "$f" "$RAPPORT"; } 2>/dev/null || rm -f "$f"
}
echec() {   # echec <code> <raison>
  dire "ÉCHEC : $2"
  dire "Rien n'a changé dans l'ancienne base (PostgreSQL 16)."
  rapport; exit "$1"
}
ranger() {
  [ -n "$SUIVI" ] && kill "$SUIVI" 2>/dev/null
  [ -f "$TRAVAIL/data/postmaster.pid" ] && "$BIN/pg_ctl" -D "$TRAVAIL/data" -m immediate -w stop > /dev/null 2>&1
  rm -rf "$TRAVAIL"
}
trap ranger EXIT
trap 'exit 1' INT TERM
go() { awk -v o="$1" 'BEGIN {printf "%.1f Go", o / 1024 / 1024 / 1024}'; }

neuf() { PGHOST=${CONVERSION_HOTE:-db} PGPORT=${CONVERSION_PORT:-5432} PGPASSWORD=$POSTGRES_PASSWORD "$@"; }
vieux() { PGHOST=$TRAVAIL PGPORT=5432 "$@"; }
# sql_neuf / sql_vieux <base> [options psql…] : une réponse brute, arrêt à la première erreur
sql_neuf() { local b=$1; shift; neuf psql -XAtq -v ON_ERROR_STOP=1 -v base="$BASE" -v tempo="$TEMPO" -d "$b" "$@"; }
sql_vieux() { local b=$1; shift; vieux psql -XAtq -v ON_ERROR_STOP=1 -v base="$BASE" -d "$b" "$@"; }
existe() { [ "$(sql_neuf postgres -v b="$1" <<< "SELECT count(*) FROM pg_database WHERE datname = :'b'")" = 1 ]; }
nb_tables() {
  sql_neuf "$1" -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p') AND n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'"
}
# État de l'ancienne base : ce fichier change dès qu'un serveur s'en sert (démarrage, arrêt, point de contrôle)
empreinte() { if [ -f "$ANCIEN/global/pg_control" ]; then md5sum < "$ANCIEN/global/pg_control" | cut -d' ' -f1; else echo vide; fi; }

# --- 1. Où en est-on ? ---------------------------------------------------------------------------------------------
[ "$BASE" != postgres ] || echec 8 "POSTGRES_DB=postgres n'est pas géré : ce nom est réservé à PostgreSQL."
t=$SECONDS   # par le réseau exprès : au tout premier démarrage, l'image répond d'abord en local seulement
until erreur=$(sql_neuf postgres -c "SELECT 1" 2>&1); do
  [ $((SECONDS - t)) -lt "$ATTENTE" ] || echec 8 "PostgreSQL 19 ne répond pas : $(tail -1 <<< "$erreur")"
  sleep 1
done
[ "$(sql_neuf postgres -c "SELECT current_setting('server_version_num')::int / 10000")" = 19 ] \
  || echec 8 "le service db n'est pas en PostgreSQL 19."
# Marque rangée hors de la base du site : une restauration (claunote.restauration) remplace celle-ci en entier
sql_neuf postgres -c "SET client_min_messages = error; CREATE TABLE IF NOT EXISTS claunote_conversion (
    base text PRIMARY KEY, le timestamptz NOT NULL DEFAULT now(), origine text NOT NULL,
    empreinte text NOT NULL, contenu text NOT NULL)" || echec 8 "marque de conversion impossible à créer."
marque=$(sql_neuf postgres <<< "SELECT empreinte FROM claunote_conversion WHERE base = :'base'") || echec 8 "marque de conversion illisible."

contenu=""   # contenu <dossier vide> : rien, ou seulement ce que le système de fichiers y met
[ -d "$ANCIEN" ] && contenu=$(ls -A "$ANCIEN" | grep -vx lost+found)
if [ -n "$marque" ]; then
  existe "$BASE" || echec 8 "la base « $BASE » a déjà été convertie mais n'existe plus en PostgreSQL 19."
  if [ "$marque" = "$(empreinte)" ] || [ -z "$contenu" ]; then echo "Base déjà en PostgreSQL 19 : rien à faire."; exit 0; fi
  if [ "$CHOIX" = garder-19 ]; then
    sql_neuf postgres -v e="$(empreinte)" <<< "UPDATE claunote_conversion SET empreinte = :'e' WHERE base = :'base'" || echec 8 "marque non écrite."
    dire "Base en PostgreSQL 19 gardée, celle en 16 ignorée."; rapport; exit 0
  fi
  dire "La base en PostgreSQL 16 a resservi depuis la conversion (retour arrière ?)."
fi

# Seul endroit où la base du site prend son vrai nom : les noms et la marque changent ensemble, ou pas du tout
installer() {   # installer <origine> <contenu>
  local cote=""
  if existe "$BASE"; then
    if [ "$(nb_tables "$BASE")" = 0 ]; then
      sql_neuf postgres <<< 'DROP DATABASE :"base" WITH (FORCE)' || return 1
    else   # seulement après un retour arrière : la base de l'essai précédent est gardée sous un autre nom
      cote="${BASE}_ecartee_$(date +%Y%m%d_%H%M%S)"
      sql_neuf postgres <<< "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = :'base'" > /dev/null
    fi
  fi
  sql_neuf postgres -v cote="$cote" -v origine="$1" -v contenu="$2" -v e="$(empreinte)" <<SQL || return 1
BEGIN;
${cote:+ALTER DATABASE :"base" RENAME TO :"cote";}
ALTER DATABASE :"tempo" RENAME TO :"base";
INSERT INTO claunote_conversion (base, origine, empreinte, contenu) VALUES (:'base', :'origine', :'e', :'contenu')
  ON CONFLICT (base) DO UPDATE SET le = now(), origine = excluded.origine, empreinte = excluded.empreinte, contenu = excluded.contenu;
COMMIT;
CHECKPOINT;
SQL
  if [ -n "$cote" ]; then dire "Base de l'essai précédent mise de côté : $cote"; fi
}

if [ -z "$marque" ] && existe "$BASE" && [ "$(nb_tables "$BASE")" != 0 ]; then
  [ -z "$contenu" ] || echec 6 "la base « $BASE » existe déjà en PostgreSQL 19, avec des données et sans marque de conversion : je n'y touche pas."
  sql_neuf postgres <<< "INSERT INTO claunote_conversion (base, origine, empreinte, contenu) VALUES (:'base', 'déjà là', 'vide', '')" \
    || echec 8 "marque non écrite."
  dire "Base déjà remplie en PostgreSQL 19, aucune ancienne base : gardée."; exit 0
fi
sql_neuf postgres <<< 'SET client_min_messages = error; DROP DATABASE IF EXISTS :"tempo" WITH (FORCE)' \
  || echec 8 "reste d'une conversion coupée impossible à effacer."

if [ -z "$contenu" ]; then
  sql_neuf postgres <<< 'CREATE DATABASE :"tempo"' && installer "installation neuve" "" || echec 8 "création de la base impossible."
  dire "Installation neuve : base créée, rien à convertir."; exit 0
fi

# --- 2. L'ancienne base : lisible, au repos, et assez de place -----------------------------------------------------------
[ -f "$ANCIEN/PG_VERSION" ] && [ -f "$ANCIEN/global/pg_control" ] || echec 4 "l'ancien volume contient des fichiers, mais pas une base PostgreSQL lisible."
[ "$(cat "$ANCIEN/PG_VERSION")" = 16 ] || echec 4 "l'ancienne base est en PostgreSQL $(cat "$ANCIEN/PG_VERSION"), pas 16."
[ -z "$(ls -A "$ANCIEN/pg_tblspc" 2>/dev/null)" ] || echec 4 "l'ancienne base range des tables hors de son volume (tablespace) : à convertir à la main."
rm -rf "$TRAVAIL"; mkdir -p "$TRAVAIL" && chmod 700 "$TRAVAIL" || echec 1 "dossier de travail impossible à créer."
taille=$(du -sb "$ANCIEN" | cut -f1)
besoin=$((taille * 2 + ${CONVERSION_MARGE_MO:-1024} * 1024 * 1024))   # la copie jetable + la base neuve + le journal de PostgreSQL
libre=$(($(df -Pk "$TRAVAIL" | awk 'NR == 2 {print $4}') * 1024))
[ "$libre" -ge "$besoin" ] || echec 3 "pas assez de place : $(go "$libre") libres, il en faut $(go "$besoin") (l'ancienne base fait $(go "$taille")). Libère de la place, puis relance la mise à jour."
dire "Conversion de la base ($(go "$taille")) de PostgreSQL 16 à 19 ; $(go "$libre") libres, $(go "$besoin") nécessaires."

touch "$TRAVAIL/avant"; avant=$(empreinte)
erreur=$(cp -a "$ANCIEN" "$TRAVAIL/data" 2>&1) || echec 4 "l'ancienne base n'a pas pu être copiée (disque plein ou abîmé ?) : $(head -1 <<< "$erreur")"
if [ "$(empreinte)" != "$avant" ] || [ -n "$(find "$ANCIEN" -type f -newer "$TRAVAIL/avant" -print -quit)" ]; then
  echec 7 "un autre PostgreSQL se sert de l'ancienne base pendant la copie : arrête-le d'abord."
fi
dire "Copie jetable prête."
chmod 700 "$TRAVAIL/data"; rm -f "$TRAVAIL/data/postmaster.pid"   # resté après un arrêt brutal ; sa reprise se fait sur la copie
echo "local all all trust" > "$TRAVAIL/hba"
if ! "$BIN/pg_ctl" -D "$TRAVAIL/data" -l "$TRAVAIL/serveur.log" -w -t 600 start -o "-c listen_addresses='' \
    -c unix_socket_directories='$TRAVAIL' -c port=5432 -c hba_file='$TRAVAIL/hba' -c ssl=off -c archive_mode=off -c autovacuum=off \
    -c fsync=off -c shared_preload_libraries='' -c logging_collector=off -c log_destination=stderr -c shared_buffers=128MB" > /dev/null; then
  tail -20 "$TRAVAIL/serveur.log"
  echec 4 "l'ancienne base ne démarre pas : $(grep -E 'FATAL|PANIC|ERROR' "$TRAVAIL/serveur.log" | tail -1)"
fi
[ "$(sql_vieux postgres <<< "SELECT count(*) FROM pg_database WHERE datname = :'base'")" = 1 ] \
  || echec 4 "pas de base « $BASE » dans l'ancien volume (POSTGRES_DB a changé dans .env ?)."

inventaire() { "$1" psql -Xq -v ON_ERROR_STOP=1 -d "$2" -f "$ICI/inventaire.sql"; }
inventaire vieux "$BASE" > "$TRAVAIL/avant.txt" || echec 4 "l'ancienne base n'a pas pu être lue en entier."
contenu=$(md5sum < "$TRAVAIL/avant.txt" | cut -d' ' -f1)
dire "Ancienne base lue : $(grep -c '^table ' "$TRAVAIL/avant.txt") tables, $(awk '/^table / {n += $4} END {print n + 0}' "$TRAVAIL/avant.txt") lignes."

# --- 3. Les deux bases ont-elles servi ? -----------------------------------------------------------------------------------
if [ -n "$marque" ] && [ "$CHOIX" != refaire ]; then
  if [ "$contenu" = "$(sql_neuf postgres <<< "SELECT contenu FROM claunote_conversion WHERE base = :'base'")" ]; then
    sql_neuf postgres -v e="$(empreinte)" <<< "UPDATE claunote_conversion SET empreinte = :'e' WHERE base = :'base'" || echec 8 "marque non écrite."
    dire "Elle a été démarrée mais n'a pas changé : la base en PostgreSQL 19 reste la bonne."; rapport; exit 0
  fi
  # Le worker note une mesure par minute (sante_mesures) : combien de temps la base en 19 a-t-elle vraiment servi ?
  dernier=$(sql_neuf "$BASE" -c "SELECT greatest((SELECT max(le) FROM sante_mesures), (SELECT max(le) FROM sante_pages))") \
    && servi=$(sql_neuf postgres -v d="$dernier" <<< "SELECT coalesce(ceil(extract(epoch FROM nullif(:'d', '')::timestamptz - le) / 60), 0)
        FROM claunote_conversion WHERE base = :'base'") \
    || echec 6 "les bases en 16 et en 19 ont toutes les deux des données : à toi de choisir laquelle garder (docs/installation.md)."
  [ "$servi" -lt 60 ] || echec 6 "les bases en 16 et en 19 ont toutes les deux servi (19 : $servi min après la conversion) : à toi de choisir laquelle garder (docs/installation.md)."
  dire "La base en 19 n'avait servi que le temps de l'essai : conversion refaite depuis la base en 16."
fi

# --- 4. Transfert, en une seule transaction ----------------------------------------------------------------------------
# Rôles : communs au serveur, absents de pg_dump. Le compte principal existe déjà (créé avec le mot de passe du .env)
sql_vieux postgres -c "SELECT format('DO \$r\$ BEGIN CREATE ROLE %I; EXCEPTION WHEN duplicate_object THEN NULL; END \$r\$;', rolname)
    FROM pg_roles WHERE rolname NOT LIKE 'pg\_%' AND rolname <> current_user" > "$TRAVAIL/roles.sql" \
  && moi=$(sql_vieux postgres -c "SELECT quote_ident(current_user)") \
  && vieux "$BIN/pg_dumpall" --roles-only > "$TRAVAIL/roles-tous.sql" || echec 4 "rôles de l'ancienne base illisibles."
awk -v m="$moi" '/^CREATE ROLE / {next} index($0, "ALTER ROLE " m " WITH ") == 1 {next} /^\\/ {next} {print}' "$TRAVAIL/roles-tous.sql" >> "$TRAVAIL/roles.sql"
sql_neuf postgres -c "SET client_min_messages = error" -f "$TRAVAIL/roles.sql" > /dev/null || echec 5 "rôles non recréés."
# Même langue de tri qu'avant ; réglages propres à la base (ALTER DATABASE … SET), eux aussi absents de pg_dump
sql_vieux "$BASE" -v tempo="$TEMPO" > "$TRAVAIL/base.sql" <<'SQL' || echec 4 "réglages de l'ancienne base illisibles."
SELECT format('CREATE DATABASE %I TEMPLATE template0 ENCODING %L LC_COLLATE %L LC_CTYPE %L;', :'tempo', pg_encoding_to_char(encoding),
              datcollate, datctype) FROM pg_database WHERE datname = :'base';
SELECT format('ALTER %s DATABASE %I SET %I TO %L;', CASE WHEN setrole = 0 THEN '' ELSE format('ROLE %I IN', pg_get_userbyid(setrole)) END,
              :'tempo', split_part(r, '=', 1), substr(r, strpos(r, '=') + 1))
FROM pg_db_role_setting, unnest(setconfig) r WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = :'base');
SQL
sql_neuf postgres -f "$TRAVAIL/base.sql" || echec 5 "base neuve impossible à créer."

total=$(sql_vieux postgres <<< "SELECT pg_database_size(:'base')")
( while sleep "${CONVERSION_SUIVI:-30}" > /dev/null; do   # « docker compose logs -f conversion » pendant l'attente
    fait=$(sql_neuf postgres <<< "SELECT pg_database_size(:'tempo')") && echo "   … $(go "$fait") écrits (l'ancienne base en fait $(go "$total")) [$((SECONDS - DEBUT)) s]"
  done ) 2>/dev/null & SUIVI=$!
# maintenance_work_mem : index des vecteurs construits en mémoire, sous les 256 Mo partagés du service db (shm_size)
export PGOPTIONS="-c maintenance_work_mem=200MB -c synchronous_commit=off -c statement_timeout=0 -c lock_timeout=0"
vieux "$BIN/pg_dump" --format=custom --compress=0 "$BASE" | neuf "$BIN/pg_restore" --exit-on-error --single-transaction --dbname "$TEMPO"
codes=("${PIPESTATUS[@]}")
unset PGOPTIONS
kill "$SUIVI" 2>/dev/null; wait "$SUIVI" 2>/dev/null; SUIVI=""
[ "${codes[*]}" = "0 0" ] || echec 5 "transfert interrompu (pg_dump : ${codes[0]}, pg_restore : ${codes[1]}) ; disque plein ? L'erreur exacte est juste au-dessus dans « docker compose logs conversion »."
dire "Données transférées."

# --- 5. Vérifier, puis mettre en place ------------------------------------------------------------------------------------
inventaire neuf "$TEMPO" > "$TRAVAIL/apres.txt" || echec 5 "la base neuve n'a pas pu être relue."
# Un rôle de plus sur le serveur 19 (créé depuis à la main) n'est pas une perte ; un rôle en moins, si
grep '^rôle ' "$TRAVAIL/apres.txt" | grep -vxFf "$TRAVAIL/avant.txt" > "$TRAVAIL/en-plus.txt"
if [ -s "$TRAVAIL/en-plus.txt" ]; then
  grep -vxFf "$TRAVAIL/en-plus.txt" "$TRAVAIL/apres.txt" > "$TRAVAIL/a.txt"; mv "$TRAVAIL/a.txt" "$TRAVAIL/apres.txt"
fi
if ! diff "$TRAVAIL/avant.txt" "$TRAVAIL/apres.txt" > "$TRAVAIL/ecarts.txt"; then
  dire "$(grep -c '^[<>]' "$TRAVAIL/ecarts.txt") différences (< avant, > après) : $(grep '^[<>]' "$TRAVAIL/ecarts.txt" | cut -c1-200 | head -10)"
  echec 5 "la base neuve n'est pas identique à l'ancienne."
fi
dire "Vérifiée : $(wc -l < "$TRAVAIL/avant.txt") points identiques (lignes et contenu de chaque table, séquences, index, règles et droits)."
sql_neuf "$TEMPO" -c "VACUUM ANALYZE" || echec 5 "statistiques de la base neuve non calculées."
installer "PostgreSQL 16" "$contenu" || echec 8 "mise en place de la base neuve impossible."
dire "Base en PostgreSQL 19 en place, en $((SECONDS - DEBUT)) s. L'ancienne reste dans le volume pgdata (docs/installation.md pour l'effacer plus tard)."
autres=$(sql_vieux postgres <<< "SELECT string_agg(datname, ', ') FROM pg_database WHERE NOT datistemplate AND datname NOT IN ('postgres', :'base')")
[ -z "$autres" ] || dire "Non reprises, toujours dans l'ancien volume : $autres."
rapport
