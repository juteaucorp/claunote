FROM python:3.15-slim
# Pango + polices : WeasyPrint, pour les PDF des révisions ; catdoc : texte des vieux .doc/.xls/.ppt ;
# poppler + Tesseract : lecture locale (sans IA) des scans, pour le garde-fou et le découpage des gros scans
# Graphviz : schémas des fiches et épreuves (blocs ```dot), dessinés en SVG pour le site et le PDF
# postgresql-client-19 : pg_dump, pour la sauvegarde de la base sur kDrive chaque nuit (stockage « kDrive seul »). Jamais
# plus ancien que la base (docker-compose.yml, service db) : pg_dump refuserait. Debian s'arrête à une version d'avant :
# il vient du dépôt officiel de PostgreSQL, dont la clé est prise dans un paquet signé par Debian (jamais téléchargée à part)
# SEMAINE (donnée par infra/maj/action.sh) : quand elle change, Docker refait les étapes suivantes au lieu de reprendre
# celles d'avant. Sans elle, poppler, Graphviz ou Claude Code gardaient leurs failles jusqu'à la prochaine image de Python
ARG SEMAINE=
# Robuste : 5 essais par téléchargement, délai de 30 s, aucune question ; paquets .deb gardés en cache entre
# deux constructions (BuildKit), donc un nouvel essai ne retélécharge rien
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\n' \
       > /etc/apt/apt.conf.d/80-reseau \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends curl ca-certificates \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
       catdoc poppler-utils tesseract-ocr tesseract-ocr-fra graphviz \
    && cd /tmp && apt-get download postgresql-client-common && dpkg-deb -x postgresql-client-common_*.deb pgdg \
    && install -Dm644 pgdg/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc /usr/share/keyrings/pgdg.asc \
    && rm -r pgdg postgresql-client-common_*.deb \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo "$VERSION_CODENAME")-pgdg main 19" \
       > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postgresql-client-19 \
    && pg_dump --version | grep -F ' 19.'
# Sécurité (ANSSI, « pas de root dans le conteneur ») : le site et le worker tournent sous un compte sans droits,
# claunote (uid 10001). Piraté, le site ne peut ni modifier son propre code (il appartient à root) ni toucher au
# système de l'image. Les volumes lui sont donnés au démarrage par le service « permissions » (docker-compose.yml).
# Groupe 0 et umask 002 : ses fichiers restent utilisables par l'ancienne version (root sans privilèges) si une mise
# à jour revient en arrière toute seule (#211). Le groupe 0 ne donne aucun droit système.
RUN useradd --uid 10001 --gid 0 --no-user-group --create-home --shell /usr/sbin/nologin claunote
WORKDIR /srv
COPY requirements.txt .
# Cache de téléchargement gardé entre deux constructions (BuildKit) : une dépendance ajoutée ne fait pas
# retélécharger toutes les autres
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt
# Claude Code : l'agent IA, authentifié par CLAUDE_CODE_OAUTH_TOKEN (forfait Pro). Installé pour claunote (dans son
# dossier personnel). La dernière version au moment de la construction, puis plus aucune mise à jour toute seule : celle
# qui tourne est celle qui a démarré, jamais une autre arrivée en pleine analyse.
# CLAUDE_VERSION : version précise, donnée par infra/maj/action.sh quand la dernière ne répond pas avec le forfait.
# Après les bibliothèques : changer de version ne refait que la fin de l'image
ARG CLAUDE_VERSION=
ENV DISABLE_AUTOUPDATER=1 PATH="/home/claunote/.local/bin:${PATH}"
USER claunote
RUN curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_VERSION:-latest}" && claude --version
USER root
COPY claunote ./claunote
# Bytecode préparé ici : le compte claunote n'a pas le droit d'écrire à côté du code
RUN python -m compileall -q claunote
USER claunote
# Pas d'en-tête « server: uvicorn » : rien qui renseigne un curieux sur ce qui tourne
CMD ["sh", "-c", "umask 002 && exec uvicorn claunote.main:app --host 0.0.0.0 --port 8000 --no-server-header"]
