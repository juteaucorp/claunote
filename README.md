<div align="center">

<img src="app/claunote/static/logo.svg" width="96" alt="Claunote logo: an orange butterfly">

# Claunote

**Your scanned class notes, organized and turned into revision material by AI,<br>
plus a news feed sorted for you. Self-hosted on your own server.**

[![Tests](https://github.com/juteaucorp/claunote/actions/workflows/tests.yml/badge.svg)](https://github.com/juteaucorp/claunote/actions/workflows/tests.yml)
[![CodeQL](https://github.com/juteaucorp/claunote/actions/workflows/codeql.yml/badge.svg)](https://github.com/juteaucorp/claunote/actions/workflows/codeql.yml)
[![License: personal use only](https://img.shields.io/badge/license-personal%20use%20only-f97316)](LICENSE)
<br>
[![Python 3.15](https://img.shields.io/badge/python-3.15-3776ab?logo=python&logoColor=white)](app/Dockerfile)
[![Node 26 LTS](https://img.shields.io/badge/node-26_LTS-5fa04e?logo=nodedotjs&logoColor=white)](pronote/Dockerfile)
[![PostgreSQL 19](https://img.shields.io/badge/postgresql-19-4169e1?logo=postgresql&logoColor=white)](docker-compose.yml)
[![Docker Compose](https://img.shields.io/badge/docker-compose-2496ed?logo=docker&logoColor=white)](docker-compose.yml)
[![Claude](https://img.shields.io/badge/AI-Claude_Opus_5.6-d97757)](https://claude.ai)
[![Self-hosted](https://img.shields.io/badge/self--hosted-yes-111)](docs/installation.md)

**English** · [Français](README.fr.md)

[Features](#features) · [How it works](#how-it-works) · [Quick start](#quick-start) ·
[Security](#security) · [Docs](#documentation)

<br>

<img src="docs/captures/apercu.png" alt="Claunote on a phone: news briefing, revision sheet, note editor, grades" width="100%">

<sub>Fictional demo data.</sub>

</div>

> [!NOTE]
> The app interface and the AI-generated content are **in French** for now (it was built for French students,
> with a [Pronote](https://www.index-education.com/fr/logiciel-gestion-vie-scolaire.php) integration).
> This README is the English overview; the detailed docs are in French.

## At a glance

<table>
<tr>
<td width="33%" valign="top">

### 📥 File everything
Scan your notebooks, drop photos from your phone or a whole messy folder. Claunote **reads, splits and files**
them by year, subject and type, and learns from every correction.

</td>
<td width="33%" valign="top">

### 🧠 Revise in one sentence
"a summary sheet on employment contracts for Thursday" is enough: **sheets, quizzes, flashcards, mock exams and
orals that cite your own notes** `[D1]`.

</td>
<td width="33%" valign="top">

### 📰 Stay informed
Every morning, **the 3 to 5 stories that matter** in your field, one sentence each. Only serious events
(major leak, exploited flaw) ring right away.

</td>
</tr>
</table>

## 📰 News: your daily briefing with no effort

The app opens on this page. Add websites (a plain address is enough, the RSS feed is found automatically),
podcasts, YouTube channels and topics to follow. **Claude sorts, summarizes and groups** the articles; you only
read what matters.

<p align="center">
  <img src="docs/captures/actualites-pc.jpg" alt="News page on desktop: the essentials, alerts, links to your classes" width="900">
</p>

| | |
| --- | --- |
| 🗞️ **Today's essentials** | **The 3 to 5 stories of the moment, one sentence each**, with sources, "to do" items and links to your classes. Written by **Claude Opus 5.6**. |
| 🔔 **Daily notification** | Once a day, **at the time you usually read** (learned over 4 weeks). Fixed time or off, if you prefer. |
| 🚨 **Rare alerts** | Only **serious** events ring right away: confirmed data leak, actively exploited critical flaw, major outage. **Once per event**. |
| 🧩 **One story = one card** | The same event covered by 3 sites becomes **a single card**. Ad-free reader mode, full-text search, filters. |
| 📚 **Linked to your notes** | When an article mentions a concept from your classes (VLAN, Active Directory, GDPR…), a **"your notes"** link opens the right document. |

## Features

<table>
<tr><th>📚 Learn and revise</th><th>🗂️ Organize</th></tr>
<tr>
<td valign="top">

- **Dense summary sheets** (3-column A4 PDF), editable with a simple request
- **Quizzes, FSRS flashcards** (Anki export), mock exams, **mock orals** with an AI jury
- **Campaigns**: several subjects at once, day-by-day plan, PDF booklet
- **Ask a question**: a chat that reads all your notes and your school calendar
- **Real-time quiz duels** against another account (no AI)
- **AI memory per account**: it remembers what you struggle with
- Diagrams, mind maps, KaTeX formulas, colored Cisco/bash code

</td>
<td valign="top">

- Scans, iPhone photos, PDF, Word, PowerPoint, Excel, lab code
- Rule-based pre-sorting, **huge scans split**, then reading and filing
- **Official syllabus** fetched per curriculum, duplicates merged
- **Notes** tab: autosave, tables, Word paste, **version history**
- **Global search** across notes, sheets and news, by words and by meaning
- Archiving **suggested, never automatic**
- **Export all your data** as a zip (Markdown, JSON, CSV, Anki, OPML)

</td>
</tr>
<tr><th>🎓 School life</th><th>📱 Everyday use</th></tr>
<tr>
<td valign="top">

- **Pronote**: tests, homework, grades, teacher documents
- Timetable (iCal) with **work-study days**, alerts when a class moves or is cancelled
- **Results**: grade statistics per term with class averages
- A sheet **prepared automatically before each test**

</td>
<td valign="top">

- **iPhone app** from the home screen: push notifications, **Face ID**, **offline mode**
- Siri "My day", Apple share sheet "Send to Claunote"
- Light/dark, **seasonal themes**, app icon of your choice
- **Multiple accounts**: invitations, per-feature permissions, 🔒 private by default

</td>
</tr>
</table>

## How it works

```mermaid
flowchart LR
    U["📱 Phone / PC"] -->|"VPN or Cloudflare Tunnel<br/>(approved devices only)"| S
    subgraph VM["Your Linux VM · Docker Compose"]
        S["Website<br/>FastAPI + HTMX"] --- DB[("PostgreSQL + pgvector<br/>row-level security per account")]
        W["Worker<br/>sort · OCR · file · news"] --- DB
        W --- P["Pronote service<br/>(Node)"]
        W --> L["Local models<br/>Tesseract · Ollama · Docling"]
    end
    W <-->|REST API| K[("kDrive<br/>(optional)")]
    W -.->|"only when needed"| C["Claude Code<br/>your Claude plan"]
    S -.-> C
```

**Local first**: reading, filing and chat run on the server's CPU. Claude steps in when the local model is
unsure, for content creation (Opus 5.6) and to spot-check 1 file in 10. More diagrams:
**[docs/schemas.md](docs/schemas.md)** (French).

## Screenshots

<p align="center">
  <img src="docs/captures/sombre.png" alt="Dark mode: news, revision sheet, grades" width="100%">
</p>

| 📚 Library · 🧠 Revise · 🎨 Appearance |
| :---: |
| <img src="docs/captures/cours-reviser-apparence.png" alt="Library by year and subject, Revise page, Appearance settings with seasonal themes"> |
| **🎓 Results** (Pronote grades per term) |
| <img src="docs/captures/resultats-pc.jpg" alt="Results page on desktop: term average, class comparison, trend"> |

<p align="center"><sub>Fictional demo data.</sub></p>

## Quick start

You need **a Linux VM with Docker** (4 vCPU · 8 GB RAM · 40 GB disk recommended, no GPU), **a Claude Pro or Max
subscription** and **a VPN** (or Cloudflare Tunnel). Infomaniak kDrive and Pronote are optional.

```bash
git clone https://github.com/juteaucorp/claunote && cd claunote
cp .env.example .env            # set POSTGRES_PASSWORD and BIND_ADDR (the VM's IP on your VPN)
docker compose up -d --build    # 10 to 20 min the first time (local model ~2.3 GB)
```

Open `http://<VM-IP>:8000` and sign in with `admin` / `claunote`: **a step-by-step wizard** has you choose your
password and storage (kDrive, the VM or both), set up two-factor authentication, paste your Claude token
(`claude setup-token`) and connect Pronote. Tokens are **encrypted** and never shown again.

Updates are **one button** in the app, with an **automatic rollback** if the new version does not start.

➡️ Full details: **[docs/installation.md](docs/installation.md)** (French).

## Security

| | |
| --- | --- |
| 🔐 **Sign-in** | Two-factor authentication (TOTP) required for admins, Face ID / passkeys, rate limiting, Cloudflare Turnstile over the Internet |
| 🧱 **Isolation** | Each account's data separated by PostgreSQL **row-level security**; hardened containers (no root, no capabilities, separate networks, the database has no Internet) |
| 🤖 **AI sandbox** | `claude -p` only reads its own working folder, never `.env` secrets, cannot write or run anything |
| 🌐 **Network** | Feeds, iCal and images never reach the local network (checked at connection time, against DNS rebinding) |
| 🛡️ **Personal documents** | Bank details, ID documents, health records are detected **before any AI** and never sent to Claude |
| ✅ **Every PR** | Tests (1,200+), `pip-audit`, `npm audit`, Bandit, CodeQL, Dependabot |

Found a vulnerability? See **[SECURITY.md](SECURITY.md)**.

## Privacy and costs

- **Your files stay with you**: on your VM and/or your kDrive. The site is **never exposed directly** to the Internet.
- **No pay-per-use billing**: only your Claude subscription token is used; an API key would be ignored.
  When the plan limit is reached, Claunote waits or switches to local models. Nothing is ever purchased.
- **Local model**: nothing leaves the VM; Claude only sees what the local model couldn't handle on its own.

## Built with

[FastAPI](https://fastapi.tiangolo.com) · [HTMX](https://htmx.org) · [PostgreSQL](https://www.postgresql.org) +
[pgvector](https://github.com/pgvector/pgvector) · [Claude Code](https://claude.com/claude-code) ·
[Ollama](https://ollama.com) · [Docling](https://github.com/docling-project/docling) ·
[Tesseract](https://github.com/tesseract-ocr/tesseract) · [WeasyPrint](https://weasyprint.org) ·
[FSRS](https://github.com/open-spaced-repetition) · [Pawnote](https://www.npmjs.com/package/@blockshub/pawnote-lts) ·
[KaTeX](https://katex.org) · [Anime.js](https://animejs.com) · [Caddy](https://caddyserver.com) ·
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)

## Documentation

The detailed docs are in French.

| | |
| --- | --- |
| 🛠️ **[Install and administer](docs/installation.md)** | Requirements, installation, `.env`, access, accounts, updates, advanced settings, troubleshooting |
| 🗺️ **[Diagrams](docs/schemas.md)** | Overview, document lifecycle, News, local vs Claude, access, accounts, updates |
| 📋 **[Step-by-step guide](infra/SETUP.md)** | Each step with its checks: kDrive, Pronote, iPhone, notifications, Face ID, local models |
| 🌐 **[Cloudflare Tunnel](docs/cloudflare-tunnel.md)** | Reach the site over the Internet without a VPN, approved devices |
| 🧱 **[Container hardening](docs/securite-conteneurs.md)** | What each container may and may not do |
| 👩‍💻 **[Development](docs/developpement.md)** | Tests, code layout, project history |

## Contributing

Issues and pull requests are welcome: see **[CONTRIBUTING.md](CONTRIBUTING.md)**. For a vulnerability, please
use **[private reporting](SECURITY.md)** rather than a public issue.

## License

Copyright © 2026 Antonin Juteau. **Free for individuals, for personal and non-commercial use only** (your own
studies, at home). **Companies and organizations** (schools included) need a commercial license: contact the
author through [GitHub](https://github.com/ctrljuteau). Full terms: [LICENSE](LICENSE). Versions published before
15 December 2026 remain under the MIT License.

Made in France 🇫🇷 for students.
