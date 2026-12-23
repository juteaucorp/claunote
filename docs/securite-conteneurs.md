# Sécurité des conteneurs

Claunote suit les recommandations de l'ANSSI pour Docker ([fiche technique « Docker »](https://cyber.gouv.fr/sites/default/files/2020/12/docker_fiche_technique.pdf)).
Tout est dans `docker-compose.yml` et les `Dockerfile`, verrouillé par `app/tests/test_conteneurs_durcis.py`.

| Recommandation | Claunote |
|---|---|
| Pas de root dans le conteneur | site et worker : `claunote` (uid 10001) ; lecture : `lecture` (10002) ; Pronote : `node` ; cloudflared : `nonroot` ; conversion : `postgres`. Restent root (images officielles) : PostgreSQL au démarrage (puis `postgres`), Caddy, Ollama, maj — sans aucun privilège système sauf ceux listés plus bas. |
| Capacités Linux au minimum | `cap_drop: ALL` partout sauf maj. Rendues : PostgreSQL `CHOWN DAC_READ_SEARCH FOWNER SETGID SETUID` (passer à l'utilisateur postgres), Caddy `NET_BIND_SERVICE` (port 443), permissions `CHOWN DAC_READ_SEARCH`. |
| Pas de gain de privilèges | `no-new-privileges` sur tous les services. |
| Système de fichiers en lecture seule | caddy, cloudflared, pronote, permissions (`read_only` + `tmpfs` pour `/tmp`). Pas le site ni le worker : Claude Code écrit sa configuration et ses mises à jour dans son dossier personnel. |
| Ressources bornées | `pids_limit` partout. Pas de limite de mémoire dure : une analyse tuée en plein milieu (OOM) coûterait plus qu'elle ne protège. |
| Réseaux cloisonnés | voir le schéma en tête de `docker-compose.yml` : `base` et `services` sans Internet ; la base ne voit que le site et le worker ; Caddy et cloudflared ne voient que le site. |
| Ports | publiés sur `BIND_ADDR` (IP du VPN), jamais `0.0.0.0`. |
| Pas de socket Docker monté | sauf **maj** : il reconstruit et redémarre les services, ce qui demande le socket (équivalent root sur la VM). Il n'exécute que 4 actions fixes (`infra/maj/boucle.sh`) et écrit dans `/maj` sans suivre de lien (`infra/maj/sur.sh`). `/maj` est à root et « collant » (1777) : le site y dépose ses demandes, sans pouvoir remplacer un fichier du service maj, ni lire les copies de la base (`infra/permissions.sh`). |

## Service « permissions »

Les anciennes versions tournaient en root : les fichiers déjà dans les volumes lui appartiennent. Avant chaque
démarrage de web, worker et lecture, ce petit service (image Caddy déjà présente, aucun réseau, disque en lecture
seule) donne ces fichiers au bon utilisateur, puis s'arrête (`exited (0)`, normal, caché de la page État). Il ne
touche qu'aux fichiers qui n'ont pas encore le bon propriétaire : presque rien après la première fois.

Si `FICHIERS_HOTE` pointe vers un dossier de la VM, ses fichiers passent à l'uid 10001 : pour les modifier à la main
sur la VM, `sudo` ou `sudo setfacl -R -m u:$USER:rwX /chemin`.

## Service « conversion »

Lancé avant web et worker, il passe la base de PostgreSQL 16 à 19 la première fois, puis s'arrête (`exited (0)`, normal,
caché de la page État). Utilisateur `postgres`, aucun privilège système, réseau `base` seulement, et l'ancienne base
montée en **lecture seule** : [docs/installation.md](installation.md#passage-de-postgresql-16-à-19-une-seule-fois).

## Pas fait (et pourquoi)

- **userns-remap** (root du conteneur = utilisateur sans droits sur la VM) : réglage du démon Docker pour toute la
  VM ; il change le propriétaire de tous les volumes de toutes les piles. À faire seulement sur une VM neuve.
- **Socket Docker de maj derrière un proxy filtrant** : `docker compose build/up` a besoin de presque toute l'API.
- **Disque en lecture seule pour web/worker** : voir plus haut (Claude Code).
