# Installer et administrer Claunote

[← Retour au README](../README.md) · Guide pas à pas avec les tests : [infra/SETUP.md](../infra/SETUP.md) · Schémas : [schemas.md](schemas.md)

## Sommaire

- [Ce qu'il te faut](#ce-quil-te-faut)
- [Installation](#installation)
- [Le fichier .env](#le-fichier-env)
- [Ouvrir le site : VPN ou Internet](#ouvrir-le-site--vpn-ou-internet)
- [Plusieurs comptes](#plusieurs-comptes)
- [Mettre à jour](#mettre-à-jour)
- [Réglages avancés](#réglages-avancés)
- [Dépannage rapide](#dépannage-rapide)

## Ce qu'il te faut

| | Obligatoire ? | Pourquoi | Où le trouver |
| --- | --- | --- | --- |
| 🖥️ **Une VM Linux avec Docker** | **oui** | Tout tourne dedans (site, worker, base, modèles locaux) | Debian 12 / Ubuntu 24.04, **4 vCPU · 8 Go RAM · 40 Go SSD** conseillés (2 vCPU · 4 Go avec `OLLAMA_MODELE=qwen2.5:1.5b`). Aucun GPU. |
| 🤖 **Un abonnement Claude Pro (ou Max)** | **oui** | L'IA passe par Claude Code (`claude -p`) avec **le jeton de ton forfait**, pas par une clé API : **aucune facturation à l'usage** | [claude.ai](https://claude.ai), puis `claude setup-token` (voir l'étape 3) |
| ☁️ **Un kDrive Infomaniak** | **oui** | Tes scans y arrivent (`Etudes/inbox`) et y sont rangés (`Etudes/archives/…`) | [Jeton API](https://manager.infomaniak.com/v3/ng/accounts/token/list) avec le scope `drive` |
| 🔒 **Un moyen d'ouvrir le site** | **oui** | Le site n'est **jamais** exposé directement sur Internet | Ton VPN (WireGuard, OpenVPN…), ou Cloudflare Tunnel (voir [plus bas](#ouvrir-le-site--vpn-ou-internet)) |
| 🎓 **Un compte Pronote** | non | Emploi du temps, devoirs, notes, documents des profs | Se branche depuis le site (page *Scolarité*), QR code ou identifiants |
| 🌐 **Un domaine sur Cloudflare** | non | Seulement pour ouvrir le site **par Internet, sans VPN** | ~10 €/an, voir la [procédure Cloudflare](cloudflare-tunnel.md) |
| 🔑 **Un jeton GitHub** | si le dépôt est privé | Le bouton *Mise à jour* du site fait un `git pull` | [Jeton fine-grained](https://github.com/settings/personal-access-tokens/new), voir [Mettre à jour](#mettre-à-jour) |

## Installation

**Le plus simple : l'assistant du site.** Remplis seulement `POSTGRES_PASSWORD` et `BIND_ADDR` dans le `.env`,
lance `docker compose up -d --build`, ouvre le site et connecte-toi (`admin` / `claunote`) : un **assistant pas à
pas** s'ouvre (espace disque → ton compte admin → kDrive, avec « Tester » et « Créer les dossiers pour moi » →
jeton Claude, avec « Tester » → Cloudflare → Pronote). Les jetons sont **chiffrés** dans la base avec une clé gardée
à part (volume Docker `secrets`) et **jamais réaffichés**. Tout se modifie ensuite dans *Réglages → Configuration du site* ;
un réglage fait sur le site passe avant celui du `.env`.

**Où sont les fichiers** (au choix dans l'assistant) :

| Choix | Scans et cours rangés | À prévoir |
| --- | --- | --- |
| **kDrive** | sur kDrive (Infomaniak), **avec le plus possible du reste** (voir ci-dessous) | un jeton API et deux dossiers (ou « Créer les dossiers pour moi ») |
| **Sur la VM** | dans le volume Docker `fichiers` (`Inbox/`, `Etudes/`) | de la place disque et **ta propre sauvegarde** ; `FICHIERS_HOTE=/chemin` dans `.env` pour un autre disque |
| **Les deux** | sur la VM, **copie de `Etudes/` sur kDrive** toutes les heures | les deux ; la copie ne supprime jamais rien sur kDrive |

Ce choix se fait **à l'installation** : une fois des documents rangés, le site refuse d'en changer (leurs
fichiers deviendraient introuvables). Sur la VM, un document supprimé va dans `.corbeille/`, vidée après 30 jours.

**Choix kDrive : le plus possible sur kDrive.** La VM (40 Go) ne garde que ce qui doit rester sur place :

```
                kDrive : Etudes/                                  VM
                ├── <année>/<matière>/  cours + .md           ┌──────────────────────────────────┐
                ├── fiches/             PDF des révisions      │ base PostgreSQL vivante          │
                └── Claunote/                                  │   (recherche, chat, comptes)     │
                    ├── Pièces jointes/  ◄── sorties de la base │ secrets, modèles locaux          │
                    ├── Notes/<année>/<matière>/*.md  (copie)  │ cache des fichiers kDrive ouverts│
                    └── Sauvegardes/  base chaque nuit, 14 j   │   (2 Go max, CACHE_KDRIVE_MO)    │
                                                               └──────────────────────────────────┘
```

- **Pièces jointes** des révisions et campagnes : envoyées sur kDrive, la base n'en garde plus que le nom.
- **Notes** : une copie `.md` par note, refaite quand elle change (une note supprimée part à la corbeille kDrive).
- **Sauvegarde de la base** chaque nuit vers 3 h (`pg_dump`), **chiffrée** avec la clé du site (AES-256-GCM),
  les 14 dernières gardées (`SAUVEGARDES_GARDEES`) ; aucune copie ne reste sur la VM. État affiché dans
  *Réglages → Configuration du site → Stockage*.
- Une installation existante migre **toute seule** (par lots de 20 pièces et 30 notes par minute), puis la place
  des pièces dans la base est rendue au disque.
- Les autres comptes ont leur dossier `Etudes/comptes/<identifiant>/Claunote/`.
- Choix **Sur la VM** ou **Les deux** : rien de tout ça, ils restent comme avant.

Restaurer une sauvegarde (base vide ou à écraser), depuis le dossier Claunote sur la VM :

```bash
docker compose stop web worker
docker compose run --rm -T worker python -m claunote.restauration < claunote-2026-12-07.dump.chiffre
docker compose up -d web worker
```

La commande lit aussi les sauvegardes non chiffrées (`.dump`, d'avant décembre 2026). Elle restaure dans une base neuve,
la vérifie, puis la met à la place de l'ancienne : si quelque chose rate, rien n'a changé. L'ancienne base est gardée
sous le nom `<base>_avant_restauration` (il faut donc la place de deux bases sur la VM). Quand tout va bien, efface-la :

```bash
docker compose exec db sh -c 'dropdb -U "$POSTGRES_USER" "${POSTGRES_DB}_avant_restauration"'
```

**Test de restauration automatique** : une fois par mois (après 4 h), le worker télécharge la dernière sauvegarde,
la déchiffre et la restaure dans une base **jetable** (`claunote_test_restauration`, effacée ensuite), puis vérifie
tables, comptes et documents. Résultat sur *État → Sauvegardes* (bouton **Tester maintenant**), au journal Sécurité,
et par notification (réussite ou échec). `RESTAURATION_JOURS=30` règle l'intervalle.

**Santé de la VM** (*État → Santé*, admin) : processeur, mémoire, disque, conteneurs et pages les plus lentes côté
serveur, avec alertes (Actualités au-delà de `SANTE_ACTUALITES_MS=2000` ms, mémoire > `SANTE_RAM_PCT=92` % pendant
10 min, processeur > `SANTE_CPU_PCT=95` % sur 15 min, conteneur en panne). L'état des conteneurs vient du service
`maj` : après la mise à jour qui l'apporte, **une seule fois** `docker compose up -d --build maj`.

> ⚠️ **Sauvegarde le volume `secrets`** (fichier `claunote.key`) **ailleurs que sur kDrive** : sans cette clé,
> les sauvegardes kDrive sont **illisibles** (exprès : kDrive ne voit jamais la base, ni les empreintes des mots
> de passe, ni les cours et notes de chaque compte).
> `docker compose cp worker:/secrets/claunote.key ./claunote.key` puis range-la dans ton gestionnaire de mots de passe.
> **Plus simple : depuis le site**, Réglages → Serveur → Sauvegardes → **Clé de sauvegarde** (admin seul, mot de passe redemandé,
> noté au journal avec une alerte). Sur une installation neuve, remets-la **avant** de restaurer :
> `docker compose cp ./claunote.key worker:/secrets/claunote.key`.

À la main, sans l'assistant :

Les 6 étapes en schéma : [schémas → installation](schemas.md#installation-à-la-main).

**1. La VM** (en tant qu'utilisateur du groupe `docker`, pas en `sudo`) :

```bash
sudo apt install -y docker.io docker-compose-v2 git curl   # Ubuntu ; Debian 12 : voir infra/SETUP.md, section 1
git clone https://github.com/juteaucorp/claunote && cd claunote
cp .env.example .env
```

**2. kDrive** : crée un dossier `Etudes` et un dossier `inbox` dedans, puis un
[jeton API](https://manager.infomaniak.com/v3/ng/accounts/token/list) avec le scope **`drive`**.
Les identifiants se lisent dans l'adresse de kDrive web :

```
…/drive/123456/files/7890
         └─────┘       └──┘
         KDRIVE_ID      ID du dossier ouvert (Etudes, puis inbox)
```

**3. Claude** : sur la VM (ou n'importe quel PC), une seule fois :

```bash
curl -fsSL https://claude.ai/install.sh | bash   # installe Claude Code
claude setup-token                               # connexion à ton compte claude.ai → affiche un jeton (valable 1 an)
```

**4. Le `.env`** : remplis au minimum les lignes du [tableau ci-dessous](#le-fichier-env).

**5. Lancer** :

```bash
docker compose up -d --build   # site, worker, base, modèles locaux, Pronote, HTTPS, service de mise à jour
curl localhost:8000/health     # {"ok":true,"kdrive":true}
```

Le premier lancement télécharge le modèle local (~2,3 Go) : compte 10 à 20 minutes.

**6. Ouvrir** `http://<IP-VPN-de-la-VM>:8000`, se connecter (`admin` / `claunote` par défaut, **à changer
tout de suite** sur la page *Compte*), puis déposer un premier scan dans *Ajouter* ou dans `kDrive/Etudes/inbox`.

Le guide détaillé, étape par étape, avec les tests et le dépannage : **[infra/SETUP.md](../infra/SETUP.md)**
(Pronote, appli iPhone, notifications, Face ID, modèles locaux…).

## Le fichier .env

Il reste **sur ta VM** (il est ignoré par git) : ne le partage jamais, il contient tes jetons.

| Variable | À remplir ? | Valeur |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | **oui** | Un mot de passe au hasard (`openssl rand -hex 16`) |
| `BIND_ADDR` | **oui** | L'IP de la VM **sur ton VPN** : le site n'écoute que là. `127.0.0.1` si tu passes uniquement par Cloudflare Tunnel |
| `KDRIVE_TOKEN` | **oui** (ou assistant du site) | Le jeton API Infomaniak (scope `drive`) |
| `KDRIVE_ID`, `KDRIVE_ETUDES_ID`, `KDRIVE_INBOX_ID` | **oui** (ou assistant du site) | Les nombres lus dans l'adresse de kDrive web (étape 2) |
| `CLAUDE_CODE_OAUTH_TOKEN` | **oui** (ou assistant du site) | Le jeton de `claude setup-token`. Une `ANTHROPIC_API_KEY` serait **ignorée** |
| `CLAUNOTE_UTILISATEUR`, `CLAUNOTE_MOT_DE_PASSE` | conseillé | Ton identifiant et ton mot de passe (changeable ensuite sur le site) |
| `GITHUB_TOKEN` | si dépôt privé | Jeton fine-grained en **lecture seule**, pour le bouton *Mise à jour* (voir [plus bas](#mettre-à-jour)) |
| `CLAUNOTE_HOTE`, `CLAUNOTE_PUSH_CONTACT` | pour l'iPhone | Adresse VPN de la VM et ton e-mail (`mailto:…`) : appli iPhone en HTTPS et notifications |
| `COMPOSE_PROFILES=tunnel`, `CLOUDFLARE_TUNNEL_TOKEN` | pour Internet | Active Cloudflare Tunnel ([procédure](cloudflare-tunnel.md)) |
| `COMPOSE_PROFILES=…,downdetector` | non | Courbe Downdetector des pannes suivies (Actualités) lue par un navigateur sans écran (service `flaresolverr`, ~300 Mo de mémoire) ; sans lui, Downdetector refuse souvent le robot |

Pronote ne se règle pas dans le `.env` : la connexion se fait sur la page *Scolarité* du site, et **ton mot de
passe Pronote n'est jamais stocké** (seul un jeton de reconnexion l'est).

## Ouvrir le site : VPN ou Internet

Schéma des deux accès : [schémas → VPN ou Internet](schemas.md#ouvrir-le-site--vpn-ou-internet).

- **VPN** : mets l'IP de la VM sur le VPN dans `BIND_ADDR`, c'est tout. Claunote ne fournit pas de VPN :
  utilise le tien.
- **Cloudflare Tunnel** : il faut un domaine géré par Cloudflare (compte gratuit). La procédure complète
  (tunnel, route `HTTP web:8000`, règle « France seulement », approbation des appareils, dépannage) est ici :
  **[docs/cloudflare-tunnel.md](cloudflare-tunnel.md)**.

## Plusieurs comptes

Schéma des invitations et des droits : [schémas → plusieurs comptes](schemas.md#plusieurs-comptes).

- **Droits par fonctionnalité** : Bibliothèque, Déposer, Organiser, Réviser, Scolarité (Pronote), Actualités, et
  **« Forfait Claude de l'admin »**. Sans ce dernier, le compte ne consomme jamais ton abonnement : ses scans sont
  lus par les modèles locaux, et les fiches ou quiz (qui demandent Claude) lui sont refusés.
- L'admin désactive, déconnecte, limite dans le temps ou supprime un compte. Supprimé, il ne se connecte plus mais ses
  données restent, et ce qu'il avait rendu public redevient privé ; si la personne le demande, **Effacer ses données** les retire du
  site et met ses fichiers à la corbeille (stockage « Les deux » : la copie sur kDrive, sous
  `Etudes/comptes/<identifiant>/`, reste à effacer à la main). Un mot de passe oublié se refait avec un
  lien de 15 min : l'admin ne connaît jamais le mot de passe.
- Pages publiques **Conditions d'utilisation** (`/conditions`) et **Mes données** (`/tes-donnees`, RGPD) :
  acceptées à la création du compte et redemandées quand elles changent. Elles ne sont pas un conseil juridique.
- Installation d'avant les comptes : rien à faire. Ton identifiant et ton mot de passe deviennent le compte admin,
  tes données restent les tiennes, et tu n'es pas déconnecté.

## Mettre à jour

**Depuis le site** : *Plus → Réglages → Mise à jour → Tout mettre à jour*. Un badge prévient quand une
nouvelle version est sur GitHub (vérifié toutes les 6 h). Le service `maj` fait le `git pull`, reconstruit
**seulement ce qui a changé** et redémarre les services ; si la construction échoue, l'ancienne version continue
de tourner. Si la nouvelle version **ne démarre pas** (site muet ou service qui redémarre en boucle), il revient
tout seul à la version d'avant, sans rien reconstruire.

Schéma du service de mise à jour : [schémas → mise à jour](schemas.md#mise-à-jour-depuis-le-site).

**À la main**, depuis le dossier de Claunote (sans `sudo`) :

```bash
git pull
docker compose stop ollama lecture                      # libère ~4 Go le temps de construire
for s in web worker pronote lecture; do docker compose build $s || break; done
docker compose up -d
```

Une image à la fois, comme le fait le service `maj` : `docker compose up -d --build` construit **toutes les
images en même temps**, à côté d'Ollama ; PyTorch + apt + modèle chargé peuvent saturer 8 Go et faire échouer
une construction.

### Passage de PostgreSQL 16 à 19 (une seule fois)

La mise à jour qui apporte PostgreSQL 19 convertit la base **toute seule**, avant de démarrer le site :

```
volume pgdata (16) ──lecture seule──► copie jetable ──► base neuve, volume pgdata19 (19) ──► comparée ──► site démarré
        └── jamais modifié : si quoi que ce soit rate, l'ancienne version repart dessus
```

- **Durée** : quelques minutes, site coupé (2 min pour une base de 500 Mo avec 30 000 passages à chercher par le sens ;
  compte 5 à 15 min pour 1 à 3 Go). Le temps restant affiché par la page de maintenance ne le compte pas.
  Pour suivre : `docker compose logs -f conversion`.
- **Place** : deux fois la taille du volume `pgdata`, plus 1 Go. Il en manque ? La conversion refuse avant de commencer.
- **Vérifié avant de démarrer le site** : nombre de lignes et contenu de chaque table, numérotation, index, séparation des
  comptes (règles et droits). Une différence, une coupure, une base illisible : le site neuf ne démarre pas.
- **Raté depuis le site** : retour automatique à la version d'avant, rien n'est perdu. La raison :
  `docker compose exec web cat /maj/conversion.log`. Dans le journal de mise à jour, `conversion … exit 3` veut dire
  « pas assez de place » ; `4` ancienne base illisible ; `5` copie incomplète ; `6` voir juste en dessous ; `7` un autre
  PostgreSQL se sert de l'ancienne base ; `8` PostgreSQL 19 ne répond pas.
- **À la main, revenir à la version d'avant** : `git reset --keep <version>` puis
  `docker compose up -d --build --remove-orphans`. L'ancienne base repart comme elle était au moment de la conversion :
  ce qui a été ajouté depuis reste dans `pgdata19`.

**« Les bases en 16 et en 19 ont toutes les deux servi »** (code 6) : tu es revenu en arrière après plus d'une heure en 19,
puis tu as remis la version neuve. Claunote ne choisit pas à ta place. Avec le code à jour (`git pull`) :

```bash
docker compose stop web worker
docker compose run --rm conversion garder-19     # la base en 19 ; ce qui a été ajouté en 16 depuis est ignoré
docker compose run --rm conversion refaire       # OU la base en 16 ; celle en 19 est gardée sous <base>_ecartee_<date>
docker compose up -d
```

**Rendre la place de l'ancienne base**, quand tout marche depuis quelques semaines et que *État → Sauvegardes* est au vert.
Après ça, plus de retour possible à une version en PostgreSQL 16 :

```bash
docker compose rm -f conversion                  # il tient l'ancien volume
docker volume ls | grep pgdata                   # vérifie les noms : on efface pgdata, JAMAIS pgdata19
docker volume rm claunote_pgdata
docker compose up -d
```

Un essai raté puis réussi a pu laisser une base `<base>_ecartee_<date>` à côté de la bonne :
`docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -l postgres'` la montre, `dropdb` à la place de `psql … -l postgres`,
suivi de son nom, l'efface.

**Dépôt privé → `GITHUB_TOKEN`** : sans lui, la mise à jour affiche « GitHub refuse l'accès ».

1. [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new)
2. **Resource owner** : le propriétaire du dépôt (ici l'organisation **`juteaucorp`**, pas ton compte perso :
   un ancien jeton créé pour un autre propriétaire ne marche plus).
3. **Repository access** : *Only select repositories* → `claunote`.
4. **Permissions** : *Contents* → **Read-only** (rien d'autre).
5. Dans `.env` : `GITHUB_TOKEN=github_pat_…`. Il est relu à chaque action, pas besoin de redémarrer.

Si l'organisation demande une approbation des jetons, un propriétaire de l'organisation doit l'accepter
(*Settings → Personal access tokens → Pending requests*).

Tu as fait un fork ? Le service `maj` suit simplement le dépôt `origin` de ton clone.

## Réglages avancés

Tout le reste a une valeur par défaut qui marche. Chaque ligne est expliquée dans [.env.example](../.env.example),
et les réglages du quotidien se font aussi sur le site (*Activité*, *Réglages*).

| Variable | Rôle | Défaut |
| --- | --- | --- |
| `KDRIVE_TOKEN`, `KDRIVE_ID`, `KDRIVE_ETUDES_ID`, `KDRIVE_INBOX_ID` | Accès à kDrive | à remplir |
| `CLAUDE_CODE_OAUTH_TOKEN` | Jeton du forfait Claude Pro (`claude setup-token`) | à remplir |
| `CLAUDE_MODELES`, `CLAUDE_MODELE_MAX` | Un modèle par tâche (Haiku, Sonnet, Opus), plafond | voir la page *État* |
| `CLAUDE_ID_OPUS` | Identifiant exact d'Opus, utilisé pour toute création de contenu | `claude-opus-5-6` |
| `CLAUDE_ID_SONNET` | Identifiant exact de Sonnet (lecture des scans, questions) | `claude-sonnet-5-6` |
| `CLAUDE_ID_HAIKU` | Identifiant exact de Haiku (classement, tri, petites tâches) | `claude-haiku-5-5` |
| `CLAUDE_REPLI_CREATION` | `1` : si Opus est en limite, fiches/quiz faits par Sonnet au lieu d'attendre | `0` |
| `CLAUDE_PARALLELE` | Appels à Claude en même temps | `3` |
| `ANALYSE_LOCALE` | Qui fait le travail : `local` (local d'abord), `auto` (Claude d'abord), `toujours`, `jamais` (aussi sur *Activité*) | `local` |
| `OLLAMA_MODELE`, `OLLAMA_EMBED`, `LOCAL_PARALLELE` | Modèle local, modèle de recherche par le sens, analyses locales en même temps | `qwen2.5:3b`, `embeddinggemma:300m-qat-q8_0`, `1` |
| `LOCAL_CHARGE_MAX`, `LOCAL_MEMOIRE_MIN_MO`, `LOCAL_ATTENTE_MAX_MIN` | Seuils de saturation : au-delà, le surplus part chez Claude | `0.85`, `600`, `30` |
| `LOCAL_CONTROLE` | Part des analyses locales sûres que Claude contrôle quand même | `0.1` |
| `PRONOTE_INTERVALLE_H`, `PRONOTE_PREPARATION_AUTO` | Synchro Pronote, préparation automatique des contrôles | `3`, `1` |
| `PRONOTE_VERIF_MIN` | Vérification rapide (cours modifiés, nouvelles notes), en minutes ; `0` la coupe. Jamais moins de 30 : chaque vérification est une connexion à Pronote, trop rapprochées il bloque Claunote | `30` |
| `PRONOTE_VERIF_CALME_MIN` | La même, un jour sans cours ni aujourd'hui ni demain (week-end, vacances, entreprise) | `120` |
| `PRONOTE_VERIF_WEEKEND_MIN` | La même, le samedi et le dimanche (de 6 h à 22 h) | `240` |
| `PRONOTE_INTERVALLE_CREUX_H` | Synchro complète la nuit (22 h-6 h) et le week-end, en heures | `8` |
| `PRONOTE_SESSION_MIN` | Durée pendant laquelle le service Pronote garde sa session (signal de présence toutes les 10 min) au lieu de se reconnecter à chaque appel | `240` |
| `PRONOTE_CONNEXIONS_HEURE`, `PRONOTE_CONNEXIONS_JOUR` | Connexions à Pronote au plus, tous comptes confondus (une seule IP vue par Pronote) ; au-delà le service attend sans contacter Pronote | `6`, `30` |
| `CLAUNOTE_UTILISATEUR`, `CLAUNOTE_MOT_DE_PASSE` | Connexion au site (mot de passe changeable sur le site) | `admin` / `claunote` |
| `DECOUPAGE_PAGES` | Au-delà, un PDF est d'abord découpé en documents | `40` |
| `CPU_MOYENNE_MAX`, `CPU_FENETRE_MIN`, `OLLAMA_THREADS` | Budget du processeur sur la durée (pics permis, pas de VM à fond en permanence), cœurs d'Ollama | `0.6`, `15`, tous sauf un |
| `OLLAMA_GARDER`, `LECTURE_GARDER_MIN` | Mémoire : modèles déchargés après ce temps sans usage (et tout de suite si la mémoire de la VM est basse) | `5m`, `10` |
| `LECTURE_THREADS` | Cœurs du service lecture (Docling, formules, FlashRank) par calcul | `2` |
| `DB_MEMOIRE` | Mémoire réservée par PostgreSQL (`shared_buffers`) : `256MB` sur une petite VM | `512MB` |
| `DB_CACHE` | Mémoire du système que PostgreSQL peut compter comme cache disque (`effective_cache_size`) | `2GB` |
| `FSRS_RETENTION` | Part des flashcards qu'on veut encore savoir le jour où elles reviennent (plus haut = plus de révisions) | `0.9` |

## Dépannage rapide

| Symptôme | À vérifier |
| --- | --- |
| `/health` répond `"kdrive":false` | `KDRIVE_TOKEN` (scope `drive`) et `KDRIVE_ID` ; test `curl` dans [SETUP.md §2](../infra/SETUP.md#2-kdrive-via-lapi-rest-infomaniak) |
| Rien ne s'analyse | Page *État du service* : jeton Claude expiré ou limite du forfait atteinte (l'IA reprend seule à l'heure annoncée) |
| Le site ne s'ouvre pas | `BIND_ADDR` = bonne IP VPN ? `docker compose ps` puis `docker compose logs -f web` |
| « GitHub refuse l'accès » dans *Mise à jour* | `GITHUB_TOKEN` absent, expiré, ou créé pour le mauvais propriétaire |
| Mot de passe du site oublié | `docker compose exec web python -m claunote.auth reinitialiser` puis `docker compose restart web` |
| Une construction échoue (`docker compose build`) | `docker compose build web 2>&1 \| tail -40`, `df -h /` (disque plein ?), `free -h` ; construire une image à la fois (voir *Mettre à jour*) ; *Réglages → Serveur → État → Libérer de la place* |
| Erreur Cloudflare 1033 / 502 | Voir le dépannage de [docs/cloudflare-tunnel.md](cloudflare-tunnel.md) |

### Disque plein : qui prend la place ?

*État → Disque de la VM* montre la répartition (mesurée par le service `maj` chaque heure). Même en
**« kDrive seul »**, la VM garde le code et ses outils :

```
Disque de la VM (≈ 60 Go)
├── Système Ubuntu, paquets, journaux (journald)      5-10 Go   hors Docker
├── Images Docker (web/worker, lecture + PyTorch,     8-15 Go   ← anciennes versions = libérables
│   Ollama, PostgreSQL, Caddy, Pronote)
├── Cache de construction (couches pip/apt/PyTorch)   0-15 Go   ← libérable (grossit à chaque mise à jour)
├── Modèles Ollama (qwen2.5:3b + embeddinggemma)      ~2,5 Go
├── Modèles du service lecture (Docling, formules)    ~1,5 Go
├── Base de données (transcriptions, Actualités)      1-3 Go
├── Ancienne base en PostgreSQL 16 (volume pgdata)    1-3 Go    ← à effacer à la main (« Passage de PostgreSQL 16 à 19 »)
└── Cache kDrive (fichiers ouverts)                   ≤ 2 Go
```

**Libérer de la place** (et chaque mise à jour) supprime les images qu'aucun conteneur n'utilise, le cache de
construction (1 Go gardé ; 5 Go après une mise à jour) et les modèles Ollama qui ne sont plus réglés. Jamais les
volumes (base, secrets, Caddy, fichiers). Diagnostic à la main, sur la VM :

```bash
df -h /                                   # place libre
docker system df                          # images, conteneurs, volumes, cache : total et « RECLAIMABLE »
docker system df -v | less                # détail : chaque image et chaque volume
sudo du -xh --max-depth=1 / | sort -h | tail -15     # gros dossiers hors Docker
sudo journalctl --disk-usage              # journaux système ; les réduire : sudo journalctl --vacuum-size=200M
sudo apt-get clean                        # paquets .deb téléchargés
```

Le service `maj` lit son script de répartition dans le dépôt ; s'il n'a jamais été reconstruit depuis #184,
`docker compose up -d --build maj` une fois.
