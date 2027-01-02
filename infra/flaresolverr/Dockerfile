# FlareSolverr (facultatif, service « flaresolverr ») avec un Chromium à jour. L'image officielle n'est refaite qu'à
# chaque version de FlareSolverr : la 3.5.2 garde le Chromium de septembre 2026 et plus de 1 000 failles graves corrigées
# depuis, pour un navigateur qui exécute le JavaScript de pages tierces, sans son bac à sable (choix de FlareSolverr).
# Debian publie les correctifs : ils sont repris ici chaque semaine (SEMAINE : voir app/Dockerfile).
# Essayé pour de vrai sur GitHub : infra/essai/navigateur.sh
FROM ghcr.io/flaresolverr/flaresolverr:v3.5.2
USER root
ARG SEMAINE=
# Error-Mode=any : sinon un miroir injoignable passe pour une réussite, et l'ancien Chromium resterait sans rien dire.
# /app/chromedriver : FlareSolverr lance celui-ci (et le modifie au démarrage), il doit suivre la version de Chromium.
RUN printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAPT::Update::Error-Mode "any";\n' \
       > /etc/apt/apt.conf.d/80-reseau \
    && apt-get update \
    && export DEBIAN_FRONTEND=noninteractive \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends chromium chromium-common chromium-driver \
    && if [ -e /usr/bin/chromedriver ]; then mv /usr/bin/chromedriver /app/chromedriver; fi \
    && chown flaresolverr:flaresolverr /app/chromedriver \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
USER flaresolverr
