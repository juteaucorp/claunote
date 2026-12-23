// Connexion à Pronote (via Pawnote) et extraction de ce dont Claunote a besoin :
// évaluations à venir, devoirs, notes. Le mot de passe n'est jamais gardé :
// seul le jeton de reconnexion de Pronote est stocké, et il change à chaque connexion.
import { randomUUID } from "node:crypto";
import { lookup as lookupRappel } from "node:dns";
import { lookup } from "node:dns/promises";
import { readFile, rename, rm, writeFile } from "node:fs/promises";
import { BlockList, isIP } from "node:net";
import { dirname, join } from "node:path";
import { Agent, fetch as fetchUndici } from "undici";

const JOUR = 24 * 60 * 60 * 1000;
const MAX_REDIRECTIONS = 5;

const UA_BUREAU = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0";
const MARQUE_VERSION = />PRONOTE \d+\.\d+\.\d+/u; // ce que Pawnote cherche dans la page
const AUTRES_VERSIONS = [
  // \s contient déjà l'espace insécable : le citer une 2e fois doublait le temps à chaque espace (32 espaces : 23 s, service figé)
  /PRONOTE(?:\s|&nbsp;)*(?:[-–](?:\s|&nbsp;)*)?(\d{4}\.\d+\.\d+)/u,
  /["']?version["']?\s*[:=]\s*["']?(\d{4}\.\d+\.\d+)/iu,
  /\b(20\d{2}\.\d{1,2}\.\d{1,3})\b/u,
];

const titre = (html) =>
  (html.match(/<title[^>]*>([^<]*)<\/title>/iu)?.[1] ?? "").replace(/\s+/gu, " ").trim();

const apercu = (html) =>   // le début suffit : sur une page faite exprès, le tout prendrait des secondes
  html.slice(0, 50_000).replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>/giu, " ").replace(/<[^<>]+>/gu, " ")
    .replace(/\s+/gu, " ").trim().slice(0, 300);

/**
 * Page d'accueil Pronote telle que Pawnote sait la lire, ou null.
 * Pawnote attend « >PRONOTE x.y.z » et un appel « Start(…) » ; certaines versions de Pronote
 * affichent la version autrement : on ajoute alors la marque attendue en fin de page.
 */
export function pageLisible(html) {
  if (!html.includes("Start")) return null;
  // Pawnote lit ce qu'il y a entre « Start( » et « )}catch » (espaces retirés). Depuis Pronote
  // 2026 l'appel finit par « Start ({…});} catch » : on remet la forme attendue.
  html = html.replace(/Start\s*\((\s*\{[\s\S]*?\}\s*)\)\s*;\s*\}\s*catch/u, "Start($1)} catch");
  if (MARQUE_VERSION.test(html)) return html;
  for (const motif of AUTRES_VERSIONS) {
    const version = html.match(motif)?.[1];
    if (version) return `${html}\n<!-- claunote --><span>>PRONOTE ${version}</span>`;
  }
  return null;
}

// Adresses jamais appelées : la VM, ses services Docker (base, Ollama, site…), le réseau local. Chaque compte saisit
// l'adresse de SON Pronote : sans ce garde-fou, une adresse « http://ollama:11434 » ferait sonder le réseau interne
// par ce service (et la réponse HTTP s'afficherait dans le message d'erreur).
const LOCAUX = new BlockList();
for (const [reseau, bits] of [["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16],
  ["172.16.0.0", 12], ["192.0.0.0", 24], ["192.168.0.0", 16], ["198.18.0.0", 15], ["224.0.0.0", 4], ["240.0.0.0", 4]]) {
  LOCAUX.addSubnet(reseau, bits, "ipv4");
}
for (const [reseau, bits] of [["::", 127], ["fc00::", 7], ["fe80::", 10], ["ff00::", 8]]) LOCAUX.addSubnet(reseau, bits, "ipv6");

export function adresseLocale(ip) {
  const v4 = ip.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/iu)?.[1];   // IPv4 écrite en IPv6
  if (v4) return LOCAUX.check(v4, "ipv4");
  const famille = isIP(ip);
  return famille === 0 || LOCAUX.check(ip, famille === 6 ? "ipv6" : "ipv4");
}

/** Refuse une adresse qui mène au réseau local (PRONOTE_RESEAU_LOCAL=1 : Pronote hébergé sur le réseau local). */
export async function verifierHotePublic(url, resoudre = lookup) {
  if (process.env.PRONOTE_RESEAU_LOCAL === "1") return;
  if (url.protocol !== "https:" && url.protocol !== "http:") throw new ErreurPronote("Adresse Pronote invalide.", 400);
  const hote = url.hostname.replace(/^\[|\]$/gu, "");
  let adresses;
  try {
    adresses = isIP(hote) ? [hote] : (await resoudre(hote, { all: true })).map((a) => a.address);
  } catch {
    return;   // nom introuvable : la requête échouera d'elle-même, avec le message habituel
  }
  if (!adresses.length || adresses.some(adresseLocale)) {
    throw new ErreurPronote("Cette adresse mène au réseau local : seulement un Pronote sur Internet (…index-education.net).", 400);
  }
}

/**
 * Résolution DNS utilisée AU MOMENT de la connexion : l'adresse vérifiée est celle qu'on contacte. Avec seulement
 * verifierHotePublic avant fetch, un domaine piégé (« DNS rebinding ») répondait une adresse publique à la
 * vérification, puis 127.0.0.1 ou un service Docker (base, Ollama, site) à la connexion, une milliseconde après.
 */
export function lookupPublic(hote, options, rappel) {
  if (typeof options === "function") [rappel, options] = [options, {}];
  lookupRappel(hote, { ...options, all: true }, (err, adresses) => {
    if (err) return rappel(err);
    if (process.env.PRONOTE_RESEAU_LOCAL !== "1" && (!adresses.length || adresses.some((a) => adresseLocale(a.address)))) {
      return rappel(new ErreurPronote("Cette adresse mène au réseau local : seulement un Pronote sur Internet (…index-education.net).", 400));
    }
    if (options.all) return rappel(null, adresses);
    return rappel(null, adresses[0].address, adresses[0].family);
  });
}

const AGENT_INTERNET = new Agent({ connect: { lookup: lookupPublic } });

/** fetch qui ne se connecte jamais au réseau local (adresse vérifiée à la connexion, redirections comprises). */
export const fetchInternet = (adresse, options = {}) => fetchUndici(adresse, { ...options, dispatcher: AGENT_INTERNET });

/**
 * Fetcher passé à Pawnote, qui corrige ce qui la fait échouer sur certains serveurs :
 * - Pawnote ne suit pas les redirections : on suit celles des GET (cookies compris), comme
 *   pronotepy / Home Assistant ;
 * - la page d'accueil n'est pas reconnue (version absente, page « mets à jour l'application »
 *   servie au user-agent de l'appli mobile) : on retente avec un navigateur de bureau, comme
 *   pronotepy, et si rien ne marche on garde la page dans `diagnostic` pour comprendre.
 */
export function creerFetcher({ fetch: f = fetchInternet, journal = console.log, diagnostic = null,
  verifierHote = f === fetchInternet ? verifierHotePublic : null } = {}) {
  let uaBureau = false;

  async function echange(url, methode, entetes, corps) {
    for (let saut = 0; ; saut++) {
      if (verifierHote) await verifierHote(url);   // à chaque saut : une redirection ne mène pas non plus au réseau local
      const r = await f(url.href, { redirect: "manual", headers: entetes, method: methode, body: corps });
      const lieu = r.headers.get("location");
      // Les cookies posés pendant une redirection suivent (session de l'établissement)
      const poses = r.headers.getSetCookie?.() ?? [];
      if (poses.length) {
        const cle = Object.keys(entetes).find((k) => k.toLowerCase() === "cookie") ?? "Cookie";
        entetes[cle] = [entetes[cle], ...poses.map((c) => c.split(";")[0])].filter(Boolean).join("; ");
      }
      fetcher.dernier = { methode, url: `${url.origin}${url.pathname}`, statut: r.status, lieu };
      const contenu = await r.text();
      // Page « Votre adresse IP est provisoirement suspendue » servie à n'importe quelle étape (même en HTTP 200 ou
      // 503) : c'est un blocage, quel que soit le nom de l'erreur que Pawnote en tirera
      if (IP_SUSPENDUE.test(contenu)) fetcher.dernier.suspendu = true;
      if (r.status >= 300 && r.status < 400 && lieu && methode === "GET" && saut < MAX_REDIRECTIONS) {
        journal(`pronote : ${url.origin}${url.pathname} → ${r.status} vers ${lieu}`);
        url = new URL(lieu, url);
        continue;
      }
      if (r.status >= 400) journal(`pronote : ${methode} ${url.origin}${url.pathname} → ${r.status}`);
      return { status: r.status, content: contenu, headers: r.headers };
    }
  }

  const avecUa = (entetes) => {
    if (!uaBureau) return entetes;
    const cle = Object.keys(entetes).find((k) => k.toLowerCase() === "user-agent") ?? "User-Agent";
    return { ...entetes, [cle]: UA_BUREAU };
  };

  async function fetcher(req) {
    const url = new URL(req.url.href ?? req.url);
    const methode = req.method ?? "GET";
    const entetes = { ...(req.headers instanceof Headers ? Object.fromEntries(req.headers) : req.headers) };
    let r = await echange(url, methode, avecUa(entetes), req.content);

    const accueil = methode === "GET" && /\/mobile\.[a-z]+\.html$/u.test(url.pathname);
    if (!accueil || r.status !== 200) return r;
    let lisible = pageLisible(r.content);
    if (!lisible && !uaBureau) {
      journal(`pronote : page d'accueil non reconnue (« ${titre(r.content)} »), nouvel essai en navigateur de bureau`);
      uaBureau = true;
      const r2 = await echange(url, methode, avecUa(entetes), req.content);
      if (r2.status === 200 && pageLisible(r2.content)) r = r2;
      else uaBureau = false;
      lisible = pageLisible(r.content);
    }
    if (lisible) return { ...r, content: lisible };

    fetcher.dernier = { ...fetcher.dernier, titre: titre(r.content) || apercu(r.content).slice(0, 80) };
    journal(`pronote : page d'accueil toujours non reconnue. Titre : « ${titre(r.content)} ». Début : ${apercu(r.content)}`);
    if (diagnostic) {
      try {
        await writeFile(diagnostic, r.content);
        journal(`pronote : page complète gardée dans ${diagnostic}`);
      } catch { /* diagnostic facultatif */ }
    }
    return r;
  }
  fetcher.dernier = null;
  return fetcher;
}

const MESSAGES = {
  BadCredentialsError: "Pronote a refusé la connexion : identifiants, code PIN ou QR code incorrects (ou expirés).",
  SecurityError: "Pronote demande une double authentification : connecte-toi plutôt avec le QR code.",
  AccountDisabledError: "Ce compte Pronote est désactivé.",
  SuspendedIPError: "Pronote a bloqué l'adresse IP du serveur pour un moment (trop d'essais).",
  RateLimitedError: "Pronote limite les requêtes : réessaie dans quelques minutes.",
  BusyPageError: "Pronote est indisponible pour le moment (maintenance ?).",
  PageUnavailableError: "Pronote n'a pas renvoyé sa page (adresse incorrecte, ou redirection vers l'ENT).",
  UnreachableError: "Impossible de joindre le serveur Pronote.",
};

const BLOCAGES = ["SuspendedIPError", "RateLimitedError"];
// Pronote marche, c'est la personne qui doit corriger (PIN, mot de passe, compte) : 401, pas compté comme une panne
const REFUS = ["BadCredentialsError", "SecurityError", "AccountDisabledError"];
const IP_SUSPENDUE = /adresse IP (?:est |a été )?(?:provisoirement )?suspendue|trop de (?:requêtes|connexions)/iu;

export class ErreurPronote extends Error {
  constructor(message, statut = 400) {
    super(message);
    this.statut = statut;
  }
}

export const traduire = (e, fetcher = null) => {
  if (e instanceof ErreurPronote) return e;
  let message = MESSAGES[e?.name] ?? `Erreur Pronote : ${e?.message ?? e}`;
  const d = fetcher?.dernier;
  if (d && ["PageUnavailableError", "BusyPageError"].includes(e?.name)) {
    message += ` (dernière réponse : ${d.methode} ${d.url} → HTTP ${d.statut}${d.lieu ? `, redirige vers ${d.lieu}` : ""}`
      + `${d.titre ? `, page « ${d.titre} »` : ""})`;
  }
  const err = new ErreurPronote(message, REFUS.includes(e?.name) ? 401 : 502);
  err.cause = e; // gardé pour les logs du service
  // Pronote nous voit comme une attaque (trop de connexions) : Claunote arrête d'insister et passe au calendrier iCal
  err.bloque = BLOCAGES.includes(e?.name) || [403, 429].includes(d?.statut) || Boolean(d?.suspendu);
  return err;
};

/**
 * Contenu du QR code Pronote → { avecPageConnexion, jeton, login, url }.
 * Tolère ce qu'ajoute un copier-coller : guillemets typographiques, espaces, texte autour.
 */
export function lireQr(qr) {
  if (qr && typeof qr === "object") return verifierQr(qr);
  let texte = String(qr ?? "")
    .replace(/[\u200B-\u200D\uFEFF]/gu, "")
    .replace(/[\u201C\u201D\u201E\u00AB\u00BB]/gu, '"')
    .trim();
  if (!texte.startsWith("{") && /%7B/iu.test(texte)) {
    try {
      texte = decodeURIComponent(texte);
    } catch { /* on garde tel quel */ }
  }
  const debut = texte.indexOf("{"), fin = texte.lastIndexOf("}");
  try {
    return verifierQr(JSON.parse(texte.slice(debut, fin + 1)));
  } catch (e) {
    if (e instanceof ErreurPronote) throw e;
    throw new ErreurPronote("Ce QR code n'est pas un QR code de connexion Pronote (contenu illisible).");
  }
}

function verifierQr(donnees) {
  const manquants = ["jeton", "login", "url"].filter((cle) => typeof donnees[cle] !== "string" || !donnees[cle].trim());
  if (manquants.length) {
    throw new ErreurPronote(`Ce QR code n'est pas un QR code de connexion Pronote (il manque : ${manquants.join(", ")}).`);
  }
  if (!/\/mobile\.(eleve|parent|professeur)\.html/u.test(donnees.url)) {
    throw new ErreurPronote("Ce QR code ne pointe pas vers l'espace élève mobile de Pronote.");
  }
  return { ...donnees, jeton: donnees.jeton.trim(), login: donnees.login.trim(), url: donnees.url.trim() };
}

const iso = (d) => (d instanceof Date ? d.toISOString() : null);
const note = (v) => (v ? { genre: v.kind, points: v.points } : null);

/** Ce que la VM garde de la session : de quoi se reconnecter sans mot de passe. */
const memoriser = (refresh, deviceUUID, session) => ({
  deviceUUID,
  refresh: {
    url: refresh.url, token: refresh.token, username: refresh.username,
    kind: refresh.kind, navigatorIdentifier: refresh.navigatorIdentifier,
  },
  profil: {
    nom: session.userResource?.name ?? refresh.username,
    classe: session.userResource?.className ?? null,
    etablissement: session.userResource?.establishmentName ?? null,
  },
  expire: false,
  maj_le: new Date().toISOString(),
});

export function extraireDevoirs(devoirs) {
  return devoirs.map((d) => ({
    id: d.id,
    matiere: d.subject?.name ?? "",
    description: d.description ?? "",
    pour_le: iso(d.deadline),
    fait: !!d.done,
    themes: (d.themes ?? []).map((t) => t.name),
  }));
}

export function extraireControles(edt) {
  return edt.classes
    .filter((c) => c.is === "lesson" && c.test && !c.canceled)
    .map((c) => ({
      id: c.id,
      matiere: c.subject?.name ?? "",
      debut: iso(c.startDate),
      fin: iso(c.endDate),
      profs: c.teacherNames ?? [],
      salles: c.classrooms ?? [],
      notes: c.notes ?? "",
    }));
}

const DISPENSE = /dispens/iu;

/**
 * Emploi du temps (cours, activités, retenues) : les créneaux où l'élève est occupé.
 * `dispense` : cours marqué « Dispensé » (en alternance, ce sont les heures en entreprise).
 */
export function extraireEmploiDuTemps(edt) {
  return edt.classes
    .filter((c) => !c.canceled && c.startDate instanceof Date && c.endDate instanceof Date)
    .map((c) => ({
      debut: iso(c.startDate),
      fin: iso(c.endDate),
      genre: c.is,
      matiere: c.subject?.name ?? c.title ?? "",
      salle: (c.classrooms ?? []).join(", "),
      prof: (c.teacherNames ?? []).join(", "),
      dispense: Boolean(c.exempted) || DISPENSE.test(c.status ?? ""),
      statut: c.status ?? "",
    }))
    .sort((a, b) => a.debut.localeCompare(b.debut));
}

/**
 * Tous les cours de l'emploi du temps, annulés compris, pour repérer ce qui change d'une vérification
 * à l'autre (salle, prof, cours annulé, prof absent…). `statut` : ce qu'affiche Pronote (« Prof. absent »,
 * « Changement de salle », « Cours déplacé »…).
 */
export function extraireCours(edt) {
  return edt.classes
    .filter((c) => c.is === "lesson" && c.startDate instanceof Date && c.endDate instanceof Date)
    .map((c) => ({
      debut: iso(c.startDate),
      fin: iso(c.endDate),
      matiere: c.subject?.name ?? "",
      salle: (c.classrooms ?? []).join(", "),
      prof: (c.teacherNames ?? []).join(", "),
      statut: c.status ?? "",
      annule: Boolean(c.canceled),
      dispense: Boolean(c.exempted) || DISPENSE.test(c.status ?? ""),
    }))
    .sort((a, b) => a.debut.localeCompare(b.debut));
}

/** Ce que la VM garde d'une période de notes (semestre, trimestre…) : ses dates, toutes ses notes, et les moyennes
 *  officielles de Pronote (élève, classe, plus haute et plus basse de la classe par matière). */
export function extraireNotes(apercu, periode) {
  return {
    periode: periode?.name ?? null,
    debut: iso(periode?.startDate),
    fin: iso(periode?.endDate),
    moyenne: note(apercu.overallAverage),
    moyenne_classe: note(apercu.classAverage),
    moyennes: (apercu.subjectsAverages ?? []).map((m) => ({
      matiere: m.subject?.name ?? "",
      eleve: note(m.student),
      classe: note(m.class_average),
      min: note(m.min),
      max: note(m.max),
      sur: note(m.outOf),
      couleur: m.backgroundColor ?? null,
    })),
    notes: apercu.grades.map((g) => ({
      id: g.id,
      matiere: g.subject?.name ?? "",
      date: iso(g.date),
      valeur: note(g.value),
      sur: note(g.outOf),
      moyenne_classe: note(g.average),
      min: note(g.min),
      max: note(g.max),
      coefficient: g.coefficient,
      commentaire: g.comment ?? "",
      bonus: Boolean(g.isBonus),
      facultative: Boolean(g.isOptional),
      ramenee: Boolean(g.isOutOf20),   // comptée sur 20 dans la moyenne, quel que soit son barème
    })),
  };
}

/** Périodes de notes du compte (Semestre 1, Semestre 2, Année…), dans l'ordre de Pronote. */
export const listerPeriodes = (periodes) => periodes.map((p) => ({ nom: p.name, debut: iso(p.startDate), fin: iso(p.endDate) }));

/** Nombre maximal d'autres périodes lues en plus de celle du moment lors d'une synchro complète (toutes les 3 h). */
export const MAX_AUTRES_PERIODES = 4;

/**
 * Réutilisation de la session Pronote (#280). Avant : chaque appel (synchro, chaque lot de documents, chaque
 * vérification de 30 min) = une connexion complète, soit 40 à 60 connexions par jour et par compte depuis la même
 * IP, assez pour que Pronote la suspende. Maintenant une session ouverte sert jusqu'à `duree`, entretenue par un
 * signal de présence (comme l'appli Pronote ouverte) ; ~5 connexions par jour et par compte.
 */
export const REUTILISATION = {
  duree: Number(process.env.PRONOTE_SESSION_MIN ?? 240) * 60 * 1000,      // session gardée 4 h au plus
  inactivite: 45 * 60 * 1000,                                              // sans échange depuis 45 min : refaite
  presence: Number(process.env.PRONOTE_PRESENCE_MIN ?? 10) * 60 * 1000,   // signal de présence toutes les 10 min
  entreTelechargements: 1500,                                              // ms entre deux pièces jointes
};

const attendre = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * Compte Pronote unique de Claunote, persisté dans `fichier`.
 * `pawnote` est injecté pour pouvoir tester sans serveur Pronote.
 */
export function creerCompte({ pawnote, fichier, fetch = fetchInternet, journal = console.log,
  verifierHote = fetch === fetchInternet ? verifierHotePublic : null, limiteur = null, qui = "",
  reutilisation = REUTILISATION, maintenant: horloge = () => Date.now() }) {
  let file = Promise.resolve(); // une seule opération à la fois : le jeton change à chaque connexion
  let attendent = 0;            // opérations qui attendent leur tour (un lot de documents leur cède la place)
  const enFile = (f) => {
    attendent++;
    const passer = () => {
      attendent--;
      return f();
    };
    return (file = file.then(passer, passer));
  };

  // Session ouverte gardée et réutilisée (voir REUTILISATION) : synchro + documents + vérifications = UNE connexion
  // à Pronote au lieu d'une par appel. `ouverte` : heure de la connexion ; `vue` : dernier échange réussi.
  let enCours = null;   // { session, fetcher, ouverte, vue }
  let pieces = null;    // { le, liste } : pièces des profs listées, réutilisées par les lots suivants
  let entretien = null;
  const oublier = (pourquoi) => {
    if (enCours && pourquoi) journal(`pronote : session${qui} fermée (${pourquoi})`);
    enCours = null;
    pieces = null;
    if (entretien) clearInterval(entretien);
    entretien = null;
  };
  const garder = (session, fetcher) => {
    oublier();
    const t = horloge();
    enCours = { session, fetcher, ouverte: t, vue: t };
    // Présence toutes les PRESENCE (comme l'appli Pronote ouverte) : la session ne s'éteint pas entre deux
    // vérifications. Au-delà de reutilisation.duree, on la laisse s'éteindre.
    if (typeof pawnote.presence === "function" && reutilisation.presence > 0) {
      entretien = setInterval(() => enFile(async () => {
        if (!enCours || enCours.session !== session) return;
        if (horloge() - enCours.ouverte >= reutilisation.duree) return oublier("durée maximale atteinte");
        try {
          await pawnote.presence(session);
          enCours.vue = horloge();
        } catch (e) {
          oublier(e?.name === "SessionExpiredError" ? "expirée côté Pronote" : `présence refusée : ${e?.name ?? e}`);
        }
      }), reutilisation.presence);
      entretien.unref?.();
    }
  };
  const fraiche = () => enCours && horloge() - enCours.ouverte < reutilisation.duree
    && horloge() - enCours.vue < reutilisation.inactivite;
  const nouvelleSession = () => {
    const fetcher = creerFetcher({ fetch, journal, diagnostic: join(dirname(fichier), "page-pronote.html") });
    return { session: pawnote.createSessionHandle(fetcher), fetcher };
  };

  const lire = async () => {
    try {
      return JSON.parse(await readFile(fichier, "utf8"));
    } catch {
      return null;
    }
  };
  // Écriture atomique : etat() lit le fichier sans attendre la file
  const ecrire = async (etat) => {
    await writeFile(`${fichier}.tmp`, JSON.stringify(etat, null, 2), { mode: 0o600 });
    await rename(`${fichier}.tmp`, fichier);
  };

  async function ouvrir() {
    const etat = await lire();
    if (!etat) throw new ErreurPronote("Pronote n'est pas connecté.", 409);
    if (etat.expire) throw new ErreurPronote("La connexion Pronote a expiré : reconnecte-toi.", 409);
    if (fraiche()) return enCours.session;   // déjà connecté : aucune nouvelle connexion
    oublier(enCours ? "trop ancienne" : null);
    if (limiteur) await limiteur.autoriser(qui);   // garde-fou commun à tous les comptes (même IP)
    const { session, fetcher } = nouvelleSession();
    try {
      const refresh = await pawnote.loginToken(session, { ...etat.refresh, deviceUUID: etat.deviceUUID });
      await ecrire(memoriser(refresh, etat.deviceUUID, session));
    } catch (e) {
      // Jeton refusé, compte désactivé (ou Pronote qui exige désormais la double authentification) : il faut se
      // reconnecter, le site le montre et propose le QR code. Tout REFUS s'arrête ici : Claunote ne les compte pas
      // comme des pannes, il réessaierait donc sans fin
      if (REFUS.includes(e?.name)) await ecrire({ ...etat, expire: true });
      throw traduire(e, fetcher);
    }
    garder(session, fetcher);
    return session;
  }

  /**
   * Opération sur une session ouverte. Si la session réutilisée a expiré côté Pronote, UNE nouvelle connexion
   * (limitée comme les autres) et on recommence. Un blocage repéré pendant l'opération ferme la session.
   */
  async function avecSession(faire) {
    const reprise = fraiche();
    const session = await ouvrir();
    const erreurs = [];
    let r = await faire(session, erreurs);
    if (reprise && erreurs.some((e) => e.expiree)) {
      oublier("expirée côté Pronote");
      const neuve = await ouvrir();
      erreurs.length = 0;
      r = await faire(neuve, erreurs);
    }
    if (erreurs.some((e) => e.bloque)) {
      oublier("Pronote bloque");
      const e = new ErreurPronote(erreurs.find((x) => x.bloque).message, 502);
      e.bloque = true;
      throw e;
    }
    if (enCours?.session) enCours.vue = horloge();
    return { ...r, erreurs: erreurs.map((e) => e.message) };
  }

  // Cours annulés gardés (superposés compris) : c'est ce qui permet de prévenir d'une annulation.
  // Les contrôles et les créneaux occupés, eux, les écartent.
  const emploiDuTemps = (session, debut, fin, erreurs) => section("emploi du temps", async () => {
    const brut = await pawnote.timetableFromIntervals(session, debut, fin);
    pawnote.parseTimetable(session, brut, {
      withSuperposedCanceledClasses: true, withCanceledClasses: true, withPlannedClasses: true,
    });
    return brut;
  }, erreurs);

  // Notes de la période du moment. `autres` : noms d'autres périodes à lire aussi (choisies par Claunote : en cours,
  // finies pas encore relues, à venir une fois par jour), MAX_AUTRES_PERIODES au plus.
  const notesDuMoment = (session, maintenant, erreurs, autres = []) => section("notes", async () => {
    const onglet = session.userResource.tabs.get(pawnote.TabLocation.Grades);
    if (!onglet) return null;
    const periodes = onglet.periods ?? [];
    // La plus courte des périodes en cours : « Semestre 1 » plutôt que « Année continue » qui la contient
    // Pronote donne la fin d'une période à minuit du dernier jour : ce jour-là compte encore
    const enCours = (p) => p.startDate <= maintenant && maintenant < new Date(p.endDate.getTime() + JOUR);
    const annee = (p) => (p.endDate - p.startDate) > 250 * JOUR;
    // Période « du moment » = la dernière COMMENCÉE parmi celles en cours (hors année entière) : c'est là que
    // tombent les nouvelles notes, même quand l'établissement fait se chevaucher deux semestres (S2 dès décembre)
    const periode = periodes.filter((p) => enCours(p) && !annee(p)).sort((a, b) => b.startDate - a.startDate)[0]
      ?? periodes.filter(enCours).sort((a, b) => (a.endDate - a.startDate) - (b.endDate - b.startDate))[0]
      ?? onglet.defaultPeriod ?? periodes.at(-1);
    if (!periode) return null;
    const r = extraireNotes(await pawnote.gradesOverview(session, periode), periode);
    r.periodes = listerPeriodes(periodes);
    r.autres = [];
    const voulues = new Set((Array.isArray(autres) ? autres : []).map(String));
    // « * » : Claunote ne connaît pas encore les périodes (première synchro) → toutes les autres, sauf l'année
    const choisie = (x) => voulues.has(x.name) || (voulues.has("*") && !annee(x));
    for (const p of periodes.filter((x) => x !== periode && choisie(x)).slice(0, MAX_AUTRES_PERIODES)) {
      const autre = await section(`notes ${p.name}`, async () => extraireNotes(await pawnote.gradesOverview(session, p), p), erreurs);
      if (autre) r.autres.push(autre);
    }
    return r;
  }, erreurs);

  /** Connexion QR ou identifiants : limitée comme les autres, et la session sert tout de suite à la synchro. */
  async function premiereConnexion(connecter) {
    oublier(enCours ? "nouvelle connexion" : null);
    if (limiteur) await limiteur.autoriser(qui);
    const deviceUUID = randomUUID();
    const { session, fetcher } = nouvelleSession();
    try {
      const refresh = await connecter(session, deviceUUID);
      const etat = memoriser(refresh, deviceUUID, session);
      await ecrire(etat);
      garder(session, fetcher);
      return etat.profil;
    } catch (e) {
      throw traduire(e, fetcher);
    }
  }

  async function section(nom, f, erreurs) {
    try {
      return await f();
    } catch (e) {
      const err = traduire(e, enCours?.fetcher);
      // Objet qui se lit comme un texte (message) : avecSession y retrouve l'expiration et le blocage
      erreurs.push({ message: `${nom} : ${err.message}`, expiree: e?.name === "SessionExpiredError", bloque: err.bloque,
        toString() { return this.message; } });
      return null;
    }
  }

  return {
    // Simple lecture du fichier : hors de la file, sinon la page Agenda attend la fin d'une synchro (minutes)
    etat: async () => {
      const etat = await lire();
      if (!etat) return { connecte: false };
      return { connecte: !etat.expire, expire: !!etat.expire, url: etat.refresh.url, ...etat.profil, maj_le: etat.maj_le };
    },

    connexionQr: ({ qr, pin }) => enFile(async () => {
      const donnees = lireQr(qr);
      pin = String(pin ?? "").trim();
      if (!/^\d{4}$/.test(pin)) throw new ErreurPronote("Le code PIN fait 4 chiffres.");
      // Le même identifiant d'appareil que celui gardé dans le fichier : c'est avec lui que Pronote nous reconnaît
      return premiereConnexion((session, deviceUUID) => pawnote.loginQrCode(session, { deviceUUID, pin, qr: donnees }));
    }),

    connexionIdentifiants: ({ url, username, password }) => enFile(async () => {
      if (!url || !username || !password) throw new ErreurPronote("Adresse, identifiant et mot de passe sont requis.");
      return premiereConnexion((session, deviceUUID) => pawnote.loginCredentials(session, {
        url, username, password, deviceUUID, kind: pawnote.AccountKind.STUDENT,
      }));
    }),

    deconnexion: () => enFile(() => {
      oublier("déconnexion");
      return rm(fichier, { force: true });
    }),

    /** Évaluations et devoirs des `jours` prochains jours, notes de la période en cours. */
    synchro: ({ jours = 28, maintenant = new Date(), periodes = [] } = {}) => enFile(() => avecSession(async (session, erreurs) => {
      const debut = new Date(maintenant);
      debut.setHours(0, 0, 0, 0);
      const fin = new Date(debut.getTime() + jours * JOUR);

      const devoirs = await section("devoirs", async () =>
        extraireDevoirs(await pawnote.assignmentsFromIntervals(session, debut, fin)), erreurs);

      const edt = await emploiDuTemps(session, debut, fin, erreurs);
      const controles = edt ? extraireControles(edt) : null;
      const emploi_du_temps = edt ? extraireEmploiDuTemps(edt) : null;
      const cours = edt ? extraireCours(edt) : null;
      const notes = await notesDuMoment(session, maintenant, erreurs, periodes);

      return { devoirs, controles, emploi_du_temps, cours, notes, du: iso(debut), au: iso(fin) };
    })),

    /**
     * Vérification rapide et fréquente : seulement l'emploi du temps des `jours` prochains jours et les notes,
     * pour prévenir tout de suite d'un cours modifié ou d'une nouvelle note.
     */
    verification: ({ jours = 8, maintenant = new Date() } = {}) => enFile(() => avecSession(async (session, erreurs) => {
      const debut = new Date(maintenant);
      debut.setHours(0, 0, 0, 0);
      const fin = new Date(debut.getTime() + jours * JOUR);
      const edt = await emploiDuTemps(session, debut, fin, erreurs);
      const notes = await notesDuMoment(session, maintenant, erreurs);
      return {
        emploi_du_temps: edt ? extraireEmploiDuTemps(edt) : null, cours: edt ? extraireCours(edt) : null,
        notes, du: iso(debut), au: iso(fin),
      };
    })),

    /**
     * Documents déposés par les profs (Contenu et ressources + pièces jointes du Travail à faire)
     * depuis la rentrée. Télécharge ceux dont la clé n'est pas dans `deja`, jusqu'à `maxOctets` ou DUREE_LOT (le
     * reste au lot suivant), ou jusqu'à ce qu'une autre opération attende (bouton Synchroniser).
     * La liste est demandée une fois par session : les lots suivants la reprennent (pas de nouvel appel).
     */
    documents: ({ deja = [], maxOctets = MAX_OCTETS_LOT, maintenant = new Date() } = {}) => enFile(() => avecSession(async (session, erreurs) => {
      const depart = horloge();
      const lister = async () => {
        const fin = new Date(maintenant.getTime() + 28 * JOUR);
        const rentree = session.instance?.firstDate ?? new Date(maintenant.getTime() - 120 * JOUR);
        const ressources = await section("contenu et ressources", () =>
          pawnote.resourcesFromIntervals(session, rentree, fin), erreurs);
        const devoirs = await section("travail à faire", () =>
          pawnote.assignmentsFromIntervals(session, rentree, fin), erreurs);
        const liste = listerPieces(ressources ?? [], devoirs ?? []);
        if (ressources && devoirs) pieces = { session, liste };
        return liste;
      };

      const telechargerLot = async (liste) => {
        const vus = new Set(deja);
        let octets = 0;
        let restant = 0;
        let telecharges = 0;
        let refuses = 0;
        const documents = [];
        for (const piece of liste) {
          if (vus.has(piece.cle)) continue;
          vus.add(piece.cle);
          if (piece.lien) {
            documents.push({ ...piece, url: piece.lien });
            continue;
          }
          // Au moins un fichier par lot, sinon les lots se suivraient sans avancer
          if (telecharges && (octets >= maxOctets || horloge() - depart >= DUREE_LOT || attendent > 0)) {
            restant++;
            continue;
          }
          // Un fichier à la fois, espacés comme une personne qui clique : pas de rafale de téléchargements
          if (telecharges++ && reutilisation.entreTelechargements > 0) await attendre(reutilisation.entreTelechargements);
          try {
            const r = await telechargerPiece(piece.url, { fetch, verifierHote });
            if ([401, 403].includes(r.status)) refuses++;
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            const contenu = Buffer.from(await r.arrayBuffer());
            if (contenu.length > MAX_OCTETS_FICHIER) {
              documents.push({ ...piece, url: undefined, erreur: `fichier trop gros (${Math.round(contenu.length / 1e6)} Mo)` });
              continue;
            }
            octets += contenu.length;
            documents.push({ ...piece, url: undefined, contenu: contenu.toString("base64") });
          } catch (e) {
            documents.push({ ...piece, url: undefined, erreur: `téléchargement impossible : ${e.message}` });
          }
        }
        return { documents, restant, toutRefuse: refuses > 0 && refuses === telecharges };
      };

      const gardee = pieces?.session === session;
      let lot = await telechargerLot(gardee ? pieces.liste : await lister());
      if (gardee && lot.toutRefuse) {
        // Adresses d'une session éteinte ? On redemande la liste : si la session a expiré, Pronote le dit ici et
        // avecSession se reconnecte ; sinon les adresses sont neuves. Pas d'échec compté pour des fichiers sains.
        pieces = null;
        lot = await telechargerLot(await lister());
      }
      return { documents: lot.documents, restant: lot.restant };
    })),
  };
}

/**
 * Télécharge une pièce jointe. Son adresse vient des réponses du serveur Pronote (saisi par le compte) : comme pour
 * la connexion, chaque saut est vérifié, sinon une redirection vers http://site:8000/… ou un autre service Docker
 * ferait lire le réseau interne par ce service, et la réponse finirait dans les documents du compte.
 */
export async function telechargerPiece(adresse, { fetch: f = fetchInternet, verifierHote = verifierHotePublic } = {}) {
  let url = new URL(adresse);
  for (let saut = 0; ; saut++) {
    if (url.protocol !== "https:" && url.protocol !== "http:") throw new Error("adresse refusée");
    if (verifierHote) await verifierHote(url);
    const r = await f(url.href, { headers: { "User-Agent": UA_APPLI }, redirect: "manual" });
    const lieu = r.headers.get("location");
    if (r.status >= 300 && r.status < 400 && lieu) {
      if (saut >= MAX_REDIRECTIONS) throw new Error("trop de redirections");
      url = new URL(lieu, url);
      continue;
    }
    return r;
  }
}

const MAX_OCTETS_LOT = 40e6;
const DUREE_LOT = 5 * 60 * 1000;   // Claunote attend un lot 10 min au plus (pronote.py, Client.documents) puis perd tout
const MAX_OCTETS_FICHIER = 25e6;
const UA_APPLI = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
  + "Mobile/15E148 PRONOTE Mobile APP Version/2.0.11";

const jourIso = (d) => (d instanceof Date ? d.toISOString().slice(0, 10) : "");
const texteSimple = (html) => (html ?? "").replace(/<[^>]+>/gu, " ").replace(/&nbsp;/gu, " ").replace(/\s+/gu, " ").trim();

/**
 * Pièces jointes des ressources et des devoirs. Les ids Pronote changent d'une session à l'autre :
 * la clé stable est source + matière + jour + nom du fichier.
 */
export function listerPieces(ressources, devoirs) {
  const pieces = [];
  const ajouter = (source, matiere, date, titre, categorie, fichier) => {
    const lien = fichier.kind === 0;
    pieces.push({
      cle: `${source}:${matiere}:${jourIso(date)}:${fichier.name}`,
      source, matiere, date: date instanceof Date ? date.toISOString() : null,
      titre: titre.slice(0, 200), categorie, nom: fichier.name,
      ...(lien ? { lien: fichier.url } : { url: fichier.url }),
    });
  };
  for (const r of ressources) {
    for (const c of r.contents ?? []) {
      const titre = c.title || texteSimple(c.description).slice(0, 120) || "Contenu du cours";
      for (const f of c.files ?? []) ajouter("ressource", r.subject?.name ?? "", r.startDate, titre, c.categoryText ?? "", f);
    }
  }
  for (const d of devoirs) {
    const titre = texteSimple(d.description).slice(0, 120) || "Travail à faire";
    for (const f of d.attachments ?? []) ajouter("devoir", d.subject?.name ?? "", d.deadline, titre, "Travail à faire", f);
  }
  return pieces;
}
