<div align="center">

<img src="app/claunote/static/logo.svg" width="96" alt="Logo de Claunote : un papillon orange">

# Claunote

**Tes cours scannés, rangés et transformés en révisions par une IA,<br>
plus ta veille d'actualités triée pour toi. Sur ton propre serveur.**

[![Tests](https://github.com/juteaucorp/claunote/actions/workflows/tests.yml/badge.svg)](https://github.com/juteaucorp/claunote/actions/workflows/tests.yml)
[![CodeQL](https://github.com/juteaucorp/claunote/actions/workflows/codeql.yml/badge.svg)](https://github.com/juteaucorp/claunote/actions/workflows/codeql.yml)
[![Licence : usage personnel](https://img.shields.io/badge/licence-usage%20personnel-f97316)](LICENSE)
<br>
[![Python 3.15](https://img.shields.io/badge/python-3.15-3776ab?logo=python&logoColor=white)](app/Dockerfile)
[![Node 26 LTS](https://img.shields.io/badge/node-26_LTS-5fa04e?logo=nodedotjs&logoColor=white)](pronote/Dockerfile)
[![PostgreSQL 19](https://img.shields.io/badge/postgresql-19-4169e1?logo=postgresql&logoColor=white)](docker-compose.yml)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ed?logo=docker&logoColor=white)](docker-compose.yml)
[![Claude](https://img.shields.io/badge/IA-Claude_Opus_5.6-d97757)](https://claude.ai)
[![Auto-hébergé](https://img.shields.io/badge/auto--h%C3%A9berg%C3%A9-oui-111)](docs/installation.md)

[English](README.md) · **Français**

[Fonctions](#ce-que-fait-claunote) · [Comment ça marche](#comment-ça-marche) · [Démarrer](#démarrer-en-5-minutes) ·
[Sécurité](#sécurité) · [Documentation](#documentation)

<br>

<img src="docs/captures/apercu.png" alt="Claunote sur téléphone : L'essentiel du jour, fiche de révision, éditeur de notes, résultats" width="100%">

<sub>Données de démonstration fictives.</sub>

</div>

## En un coup d'œil

<table>
<tr>
<td width="33%" valign="top">

### 📥 Tout ranger
Tu scannes tes cahiers, tu déposes des photos ou un dossier entier mal rangé. Claunote **lit, découpe et range**
par année, matière et type, et retient chacune de tes corrections.

</td>
<td width="33%" valign="top">

### 🧠 Réviser en une phrase
« une fiche de CEJM sur le contrat pour jeudi » suffit : **fiches, quiz, flashcards, épreuves et oraux blancs qui
citent tes propres cours** `[D1]`.

</td>
<td width="33%" valign="top">

### 📰 Rester informé
Chaque matin, **les 3 à 5 infos qui comptent** dans ton domaine, en une phrase chacune. Seuls les événements graves
(grosse fuite, faille exploitée) sonnent tout de suite.

</td>
</tr>
</table>

## 📰 Actualités : ta veille sans effort

La page d'ouverture de l'appli. Tu ajoutes des sites (une simple adresse suffit, le flux RSS est trouvé tout seul),
des podcasts, des chaînes YouTube et des sujets à suivre. **Claude trie, résume et regroupe** ; toi, tu lis
seulement ce qui compte.

<p align="center">
  <img src="docs/captures/actualites-pc.jpg" alt="Page Actualités sur PC : L'essentiel, alertes, liens vers tes cours" width="900">
</p>

| | |
| --- | --- |
| 🗞️ **L'essentiel du jour** | **Les 3 à 5 infos du moment en une phrase chacune**, avec leurs sources, une explication courte de chaque sujet et des liens vers tes cours. Écrit par **Claude Opus 5.6**. |
| 🔔 **Notification du jour** | Une fois par jour, **à l'heure où tu lis d'habitude** (apprise sur 4 semaines). Heure fixe ou désactivation possibles. |
| 🚨 **Alertes rares** | Seules les infos **graves** sonnent tout de suite : fuite de données confirmée, faille critique exploitée, panne majeure. **Une seule fois par événement**. |
| 🧩 **Une info = une carte** | Le même événement repris par 3 sites devient **une seule carte**. Lecture sans pub, recherche plein texte, filtres. |
| 📚 **Lié à tes cours** | Quand un article parle d'une notion que tu as en cours (VLAN, Active Directory, RGPD…), un lien **« · ton cours »** ouvre le bon document. |

## Ce que fait Claunote

<table>
<tr><th>📚 Apprendre et réviser</th><th>🗂️ Ranger</th></tr>
<tr>
<td valign="top">

- **Fiches synthèse denses** (PDF A4 sur 3 colonnes), modifiables par une simple demande
- **Quiz, flashcards FSRS** (export Anki), épreuves blanches, **oraux blancs** avec un jury IA
- **Campagnes** : plusieurs matières d'un coup, plan jour par jour, livret PDF
- **Une question** : un chat qui lit tous tes cours et ton agenda scolaire
- **Duels de quiz en temps réel** contre un autre compte (sans IA)
- **Mémoire de l'IA par compte** : elle retient tes difficultés
- Schémas, cartes mentales, formules KaTeX, code Cisco/bash en couleur

</td>
<td valign="top">

- Scans, photos d'iPhone, PDF, Word, PowerPoint, Excel, code de TP
- Tri sans IA, **découpage des gros scans**, puis lecture et classement
- **Référentiel officiel** récupéré pour ta formation, doublons fusionnés
- Onglet **Notes** : enregistrement auto, tableaux, collage Word, **historique des versions**
- **Recherche globale** dans les notes, fiches et actualités, par les mots et par le sens
- Archivage **proposé, jamais automatique**
- **Export de toutes tes données** en zip (Markdown, JSON, CSV, Anki, OPML)

</td>
</tr>
<tr><th>🎓 Vie scolaire</th><th>📱 Au quotidien</th></tr>
<tr>
<td valign="top">

- **Pronote** : contrôles, devoirs, notes, documents des profs ; contrôles et devoirs ajoutables à la main, même sans Pronote
- Emploi du temps (iCal) avec les **jours en entreprise**, alerte si un cours bouge ou est annulé
- **Résultats** : statistiques des notes par période avec la moyenne de la classe ; simulateur (« quelle note me faut-il pour avoir 12 ? »)
- Une fiche **préparée toute seule avant chaque contrôle**

</td>
<td valign="top">

- **Appli iPhone** depuis l'écran d'accueil : notifications, **Face ID**, **mode hors ligne**
- Siri « Ma journée », menu de partage Apple « Envoyer à Claunote »
- Clair/sombre, **thèmes de saison**, icône de l'appli au choix
- **Plusieurs comptes** : invitations, droits par fonction, 🔒 privé par défaut

</td>
</tr>
</table>

## Comment ça marche

```mermaid
flowchart LR
    U["📱 Téléphone / PC"] -->|"VPN ou Cloudflare Tunnel<br/>(appareils approuvés)"| S
    subgraph VM["Ta VM Linux · Docker Compose"]
        S["Site<br/>FastAPI + HTMX"] --- DB[("PostgreSQL + pgvector<br/>séparation par compte (RLS)")]
        W["Worker<br/>tri · OCR · rangement · actualités"] --- DB
        W --- P["Service Pronote<br/>(Node)"]
        W --> L["Modèles locaux<br/>Tesseract · Ollama · Docling"]
    end
    W <-->|API REST| K[("kDrive<br/>(facultatif)")]
    W -.->|"seulement si besoin"| C["Claude Code<br/>ton forfait Claude"]
    S -.-> C
```

**Le local d'abord** : lecture, rangement et chat tournent sur le processeur du serveur. Claude intervient quand le
modèle local doute, pour créer le contenu (Opus 5.6) et pour vérifier 1 fichier sur 10. Tous les schémas :
**[docs/schemas.md](docs/schemas.md)**.

## Captures

<p align="center">
  <img src="docs/captures/sombre.png" alt="Thème sombre : Actualités, fiche de révision, résultats" width="100%">
</p>

| 📚 Cours · 🧠 Réviser · 🎨 Apparence |
| :---: |
| <img src="docs/captures/cours-reviser-apparence.png" alt="Bibliothèque par année et matière, page Réviser, Apparence avec les thèmes de saison"> |
| **🎓 Résultats** (notes Pronote par semestre) |
| <img src="docs/captures/resultats-pc.jpg" alt="Page Résultats sur PC : moyenne du semestre, comparaison avec la classe, évolution"> |

<p align="center"><sub>Données de démonstration fictives.</sub></p>

## Démarrer en 5 minutes

Il te faut **une VM Linux avec Docker** (4 vCPU · 8 Go · 40 Go conseillés, pas de GPU), **un abonnement Claude Pro
ou Max** et **un VPN** (ou Cloudflare Tunnel). kDrive Infomaniak et Pronote sont facultatifs.

```bash
git clone https://github.com/juteaucorp/claunote && cd claunote
cp .env.example .env            # remplis POSTGRES_PASSWORD et BIND_ADDR (l'IP de la VM sur ton VPN)
docker compose up -d --build    # 10 à 20 min la première fois (modèle local ~2,3 Go)
```

Ouvre `http://<IP-de-la-VM>:8000`, connecte-toi avec `admin` / `claunote` : **un assistant pas à pas** te fait
choisir ton mot de passe et le stockage (kDrive, la VM ou les deux), configurer la double authentification, coller
ton jeton Claude (`claude setup-token`) et brancher Pronote. Les jetons sont **chiffrés** et jamais réaffichés.

La mise à jour se fait **en un bouton** dans l'appli, avec **retour arrière automatique** si la nouvelle version ne
démarre pas.

➡️ Tout le détail : **[docs/installation.md](docs/installation.md)**.

## Sécurité

| | |
| --- | --- |
| 🔐 **Connexion** | Double authentification (TOTP) obligatoire pour les admins, Face ID / clés d'accès, limitation des essais, captcha Turnstile par Internet |
| 🧱 **Isolation** | Données de chaque compte séparées par la **sécurité au niveau des lignes** de PostgreSQL ; conteneurs durcis (sans root, sans privilège, réseaux séparés, la base n'a pas Internet) |
| 🤖 **IA bridée** | `claude -p` ne lit que son dossier de travail, jamais les secrets de `.env`, et ne peut ni écrire ni exécuter |
| 🌐 **Réseau** | Flux, iCal et images ne touchent jamais le réseau local (vérifié à la connexion, contre le « DNS rebinding ») |
| 🛡️ **Documents personnels** | RIB, pièces d'identité, santé : repérés **avant toute IA** et jamais envoyés à Claude |
| ✅ **À chaque PR** | Tests (plus de 1 200), `pip-audit`, `npm audit`, Bandit, CodeQL, Dependabot |

Une faille ? Voir **[SECURITY.md](SECURITY.md)**.

## Vie privée et coûts

- **Tes fichiers restent chez toi** : sur ta VM et/ou ton kDrive. Le site n'est **jamais exposé directement** sur Internet.
- **Aucune facturation à l'usage** : seul le jeton de ton forfait Claude est utilisé, une clé API serait ignorée.
  À la limite du forfait, Claunote attend ou passe en local. Rien n'est jamais acheté.
- **Modèle local** : rien ne sort de la VM ; Claude ne voit que ce que le local n'a pas su faire seul.

## Construit avec

[FastAPI](https://fastapi.tiangolo.com) · [HTMX](https://htmx.org) · [PostgreSQL](https://www.postgresql.org) +
[pgvector](https://github.com/pgvector/pgvector) · [Claude Code](https://claude.com/claude-code) ·
[Ollama](https://ollama.com) · [Docling](https://github.com/docling-project/docling) ·
[Tesseract](https://github.com/tesseract-ocr/tesseract) · [WeasyPrint](https://weasyprint.org) ·
[FSRS](https://github.com/open-spaced-repetition) · [Pawnote](https://www.npmjs.com/package/@blockshub/pawnote-lts) ·
[KaTeX](https://katex.org) · [Anime.js](https://animejs.com) · [Caddy](https://caddyserver.com) ·
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)

## Documentation

| | |
| --- | --- |
| 🛠️ **[Installer et administrer](docs/installation.md)** | Prérequis, installation, `.env`, accès, comptes, mise à jour, réglages avancés, dépannage |
| 🗺️ **[Schémas](docs/schemas.md)** | Vue d'ensemble, parcours d'un document, Actualités, local ou Claude, accès, comptes, mise à jour |
| 📋 **[Guide pas à pas](infra/SETUP.md)** | Chaque étape avec ses tests : kDrive, Pronote, iPhone, notifications, Face ID, modèles locaux |
| 🌐 **[Cloudflare Tunnel](docs/cloudflare-tunnel.md)** | Ouvrir le site par Internet sans VPN, appareils approuvés |
| 🧱 **[Conteneurs durcis](docs/securite-conteneurs.md)** | Ce que chaque conteneur peut et ne peut pas faire |
| 👩‍💻 **[Développement](docs/developpement.md)** | Tests, organisation du code, historique des étapes |

## Contribuer

Issues et pull requests bienvenues : voir **[CONTRIBUTING.md](CONTRIBUTING.md)**. Pour une faille, passe par le
**[signalement privé](SECURITY.md)** plutôt qu'une issue publique.

## Licence

Copyright © 2026 Antonin Juteau. **Gratuit pour les particuliers, en usage personnel et non commercial
uniquement** (tes propres études, chez toi). **Les entreprises et organisations** (écoles comprises) doivent
obtenir une licence commerciale : contacte l'auteur par [GitHub](https://github.com/ctrljuteau). Conditions
complètes : [LICENSE](LICENSE). Les versions publiées avant le 15 décembre 2026 restent sous licence MIT.

Fait en France 🇫🇷 pour les étudiants.
