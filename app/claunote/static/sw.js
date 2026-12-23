// Claunote hors ligne (voir app/claunote/hors_ligne.py) : fiches, flashcards et notes lisibles sans réseau.
//   page ouverte ─► gardée si le site dit X-Claunote-Hors-Ligne (jamais Réglages, Comptes, Sécurité…)
//   appli ouverte ─► message { synchroniser } ─► /hors-ligne/paquet.json ─► fiches, campagnes, notes changées
//   compte différent (X-Claunote-Compte), déconnexion, session expirée ─► tout ce qui est gardé est effacé
const VERSION = "claunote-v13";
const PAGES = "claunote-pages";
const META = "claunote-meta";             // l'empreinte du compte à qui sont les pages gardées
const CLE_COMPTE = "/__claunote/compte";
const MANIFESTE = "/__claunote/manifeste"; // ce que le téléchargement a gardé (titres, versions), lu par /hors-ligne
const BASE = ["/hors-ligne", "/static/logo.svg", "/static/icone-192.png", "/static/htmx.min.js", "/static/vendor/anime.min.js"];
const PARALLELE = 3;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(BASE).then(() => c.match("/hors-ligne"))
    .then((r) => r && r.text().then(garderFichiers))).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((cles) => Promise.all(cles.filter((k) => k !== VERSION && k !== PAGES && k !== META).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Une seule écriture à la fois : un effacement (changement de compte) ne croise jamais une page qu'on range
let file = Promise.resolve();
let generation = 0;   // change à chaque effacement : un téléchargement en cours s'arrête
const enFile = (f) => (file = file.then(f, f).catch(() => {}));

function effacer() {
  generation += 1;
  return caches.delete(PAGES);
}

// Les pages gardées sont à un seul compte : un autre compte (ou une première fois) = on repart de zéro
async function memeCompte(rep) {
  const e = rep.headers.get("X-Claunote-Compte");
  if (!e) return true;
  const meta = await caches.open(META);
  const avant = await meta.match(CLE_COMPTE);
  if (avant && (await avant.text()) === e) return true;
  await effacer();
  await meta.put(CLE_COMPTE, new Response(e));
  return false;
}

function sansAncre(url) { const u = new URL(url); u.hash = ""; return u.href; }

// Une page relue sans réseau a besoin de son style et de ses scripts (/static/…?v=…). Ouverte normalement, elle les a
// déjà fait garder ; téléchargée d'avance (ou à la toute première visite, avant que ce script serve les pages), non.
let fichiers = Promise.resolve();   // hors de la file des pages : un réseau lent ne retarde jamais un effacement
async function garderFichiers(texte) {
  const cache = await caches.open(VERSION);
  const adresses = new Set([...texte.matchAll(/(?:href|src)="(\/static\/[^"]+\?v=[^"]+)"/g)].map((m) => m[1]));
  await Promise.all([...adresses].map(async (a) => {
    try {
      if (await cache.match(a)) return;
      const rep = await fetch(a);
      if (rep.ok && aGarder(rep)) await rangerFichier(cache, new Request(new URL(a, self.location.origin)), rep);
    } catch (_) {}   // le réseau est parti : la prochaine page le reprendra
  }));
}

// « immutable » : le site dit que c'est bien le fichier de cette version. Une vieille page qui demande sa version d'avant
// reçoit la nouvelle : gardée à cette adresse, elle reviendrait au retour arrière d'une mise à jour
const aGarder = (rep) => (rep.headers.get("Cache-Control") || "").includes("immutable");

// Les versions d'avant du même fichier partent : sans ça, chaque mise à jour ajoutait ses scripts au cache
// de l'iPhone (jamais vidé, VERSION ne change pas à chaque mise à jour)
async function rangerFichier(cache, req, rep) {
  await cache.put(req, rep);
  const url = new URL(req.url);
  for (const k of await cache.keys()) {
    const u = new URL(k.url);
    if (u.pathname === url.pathname && u.search !== url.search) await cache.delete(k);
  }
}

// La page est rangée avec l'heure où elle a été vue (affichée en haut quand on la relit sans réseau)
async function ranger(url, rep) {
  const entetes = new Headers(rep.headers);
  entetes.set("X-Claunote-Garde-Le", new Date().toISOString());
  const corps = await rep.blob();
  await (await caches.open(PAGES)).put(sansAncre(url), new Response(corps, { status: 200, headers: entetes }));
  if ((entetes.get("Content-Type") || "").startsWith("text/html")) fichiers = fichiers.then(() => corps.text()).then(garderFichiers).catch(() => {});
}

const gardable = (rep) => rep.ok && !rep.redirected && rep.headers.get("X-Claunote-Hors-Ligne") === "1";
// Page de connexion servie par le réseau, sans compte : la session est finie. Une page ouverte n'y arrive pas
// « redirigée » (le navigateur suit lui-même le renvoi et demande /connexion à part) : on regarde donc l'adresse
const versConnexion = (rep) => (rep.redirected || rep.ok) && !!rep.url && new URL(rep.url).pathname.startsWith("/connexion")
  && !rep.headers.get("X-Claunote-Compte");

function garder(url, rep) {
  return enFile(async () => {
    if (versConnexion(rep)) return effacer();   // déconnecté (ou « déconnecter partout ») : rien ne reste lisible
    await memeCompte(rep);
    if (gardable(rep)) await ranger(url, rep);
  });
}

// Sans réseau : la page gardée, marquée « hors ligne » (base.html montre un bandeau avec l'heure de la version)
async function marquer(rep) {
  const le = (rep.headers.get("X-Claunote-Garde-Le") || "").replace(/[^0-9TZ:.\-]/g, "");
  const texte = await rep.text();
  const meta = `<meta name="claunote-hors-ligne" content="${le}">`;
  const entetes = new Headers(rep.headers);
  entetes.set("Content-Type", "text/html; charset=utf-8");
  return new Response(texte.replace(/<head[^>]*>/i, (m) => m + meta), { status: 200, headers: entetes });
}

async function horsLigne(url) {
  const pages = await caches.open(PAGES);
  const u = new URL(url);
  // Réviser les cartes sans réseau : la page qui sait le faire, gardée sans ?paquet=… (elle le lit dans son adresse)
  const cle = ["/cartes/session", "/cartes/hors-ligne"].includes(u.pathname) ? new URL("/cartes/hors-ligne", u).href : sansAncre(url);
  // Scolarité, et un cours (Texte / Original, « Corriger ») : tout est dans la même page, n'importe laquelle convient
  const gardee = (await pages.match(cle, { ignoreVary: true }))
    || (/^\/(agenda|doc\/\d+)$/.test(u.pathname) && (await pages.match(cle, { ignoreVary: true, ignoreSearch: true })));
  if (gardee) return marquer(gardee);
  return (await caches.match("/hors-ligne")) || new Response("Hors ligne", { status: 503 });
}

// Téléchargement de tout ce qui doit rester lisible : seulement ce qui a changé depuis la dernière fois
let telechargement = null;
async function telecharger() {
  const gen = generation;
  const r = await fetch("/hors-ligne/paquet.json", { credentials: "same-origin", cache: "no-store" });
  if (versConnexion(r)) { await enFile(effacer); return; }
  if (!r.ok || r.redirected) return;
  await enFile(() => memeCompte(r));
  // La page « Pas de connexion » suit les mises à jour du site (ses scripts changent d'adresse, sw.js rarement)
  await fetch("/hors-ligne", { credentials: "same-origin", cache: "no-store" })
    .then((rep) => rep.ok && !rep.redirected && caches.open(VERSION).then((c) => c.put("/hors-ligne", rep.clone())
      .then(() => rep.text()).then(garderFichiers))).catch(() => {});
  const paquet = await r.json();
  const pages = await caches.open(PAGES);
  const ancien = await pages.match(MANIFESTE).then((m) => (m ? m.json() : null)).catch(() => null);
  const avant = new Map(((ancien && ancien.pages) || []).map((p) => [p.url, p.v]));
  const garde = [];
  const aFaire = [];
  for (const p of paquet.pages || []) {
    const url = new URL(p.url, self.location.origin).href;
    if (avant.get(p.url) === p.v && await pages.match(url)) garde.push(p);
    else aFaire.push(p);
  }
  let i = 0;
  const suivant = async () => {
    while (i < aFaire.length && gen === generation) {
      const p = aFaire[i++];
      try {
        const rep = await fetch(p.url, { credentials: "same-origin", headers: { "X-Claunote-Prechargement": "1" } });
        if (versConnexion(rep)) { await enFile(effacer); return; }
        if (gardable(rep) && gen === generation) {
          await enFile(async () => { if (gen === generation && await memeCompte(rep)) await ranger(rep.url, rep); });
          garde.push(p);
        }
      } catch (_) { if (avant.has(p.url) && await pages.match(new URL(p.url, self.location.origin).href)) garde.push({ ...p, v: avant.get(p.url) }); }
    }
  };
  await Promise.all(Array.from({ length: PARALLELE }, suivant));
  if (gen !== generation) return;
  // Ce qui n'existe plus (fiche supprimée, note archivée) part de l'appareil
  const restent = new Set((paquet.pages || []).map((p) => p.url));
  await enFile(async () => {
    if (gen !== generation) return;
    const c = await caches.open(PAGES);
    for (const url of avant.keys()) if (!restent.has(url)) await c.delete(new URL(url, self.location.origin).href);
  });
  let cartes = (ancien && ancien.cartes) || 0;
  if (paquet.cartes) {
    try {
      const rep = await fetch(paquet.cartes, { credentials: "same-origin", cache: "no-store" });
      if (gardable(rep)) {
        cartes = ((await rep.clone().json()).cartes || []).length;
        await enFile(async () => { if (gen === generation && await memeCompte(rep)) await ranger(rep.url, rep); });
      }
    } catch (_) {}
  }
  await fichiers;
  if (gen !== generation) return;
  await enFile(async () => {
    if (gen !== generation) return;
    await (await caches.open(PAGES)).put(MANIFESTE, new Response(JSON.stringify({ le: Date.now(), pages: garde, cartes }),
                                                               { headers: { "Content-Type": "application/json" } }));
  });
}

// Préchargement : la page enverra l'adresse dès que le doigt touche un onglet (~150 ms avant le clic)
const precharges = new Map();
self.addEventListener("message", (e) => {
  if (e.data && e.data.synchroniser) {
    if (!telechargement) telechargement = telecharger().catch(() => {}).finally(() => { telechargement = null; });
    e.waitUntil(telechargement);
    return;
  }
  if (e.data && e.data.effacer) { e.waitUntil(enFile(effacer)); return; }
  const url = e.data && e.data.precharger;
  if (typeof url !== "string" || precharges.has(url) || new URL(url).origin !== location.origin) return;
  precharges.set(url, fetch(url, { credentials: "same-origin" }).catch(() => null));
  setTimeout(() => precharges.delete(url), 8000);  // pas plus vieux que quelques secondes
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== "GET") precharges.clear();   // une action change les pages : celles demandées avant datent d'avant
  if (req.method === "POST" && url.pathname === "/deconnexion") {
    e.waitUntil(enFile(effacer));  // rien ne reste lisible après la déconnexion
    return;
  }
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/static/")) {
    // Fichiers fixes : le cache d'abord ; une adresse versionnée (?v=…) ne change jamais, elle est gardée pour
    // le hors ligne et les pages suivantes
    e.respondWith(caches.match(req).then((r) => r || fetch(req).then((rep) => {
      // KaTeX (formules) : sans version, mais ne change jamais ; gardé pour les fiches relues sans réseau
      if (rep.ok && (aGarder(rep) || url.pathname.startsWith("/static/vendor/"))) {
        const copie = rep.clone();
        caches.open(VERSION).then((c) => rangerFichier(c, req, copie)).catch(() => {});
      }
      return rep;
    // Page gardée avant une mise à jour : elle demande l'ancienne version du script, l'appareil n'a que la nouvelle
    }).catch(() => caches.match(req, { ignoreSearch: true }).then((r2) => r2 || Response.error()))));
    return;
  }
  if (url.pathname === "/cartes/hors-ligne.json") {
    // Les flashcards : le réseau d'abord (état à jour), celles gardées sans réseau
    e.respondWith(fetch(req).then((r) => { e.waitUntil(garder(req.url, r.clone())); return r; })
      .catch(() => caches.open(PAGES).then((c) => c.match(sansAncre(req.url)))
        .then((r) => r || new Response('{"cartes": null}', { status: 503, headers: { "Content-Type": "application/json" } }))));
    return;
  }
  if (req.mode === "navigate") {
    // Pages : le réseau d'abord (ou la page déjà demandée au toucher du lien), la dernière version vue si le VPN est coupé
    const avance = precharges.get(req.url);
    precharges.delete(req.url);
    const reseau = avance
      ? avance.then((r) => (r && r.ok && !r.redirected ? r : fetch(req)))
      : fetch(req);
    e.respondWith(reseau.then((r) => {
      e.waitUntil(garder(req.url, r.clone()).then(() => fichiers));
      return r;
    }).catch(() => horsLigne(req.url)));
  }
});

// Notifications push : le serveur envoie {titre, corps, url, tag, badge}
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { corps: e.data && e.data.text() }; }
  const badge = Number.isInteger(d.badge) && self.navigator.setAppBadge
    ? (d.badge ? self.navigator.setAppBadge(d.badge) : self.navigator.clearAppBadge()).catch(() => {})
    : Promise.resolve();
  e.waitUntil(Promise.all([badge, self.registration.showNotification(d.titre || "Claunote", {
    body: d.corps || "", tag: d.tag || undefined, icon: "/static/icone-192.png",
    data: { url: d.url || "/" }, lang: "fr",
  })]));
});

// Toucher la notification ouvre la bonne page (dans l'appli si elle est déjà ouverte)
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data && e.notification.data.url || "/", self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: "window" }).then((fenetres) => {
    const f = fenetres[0];
    if (!f) return self.clients.openWindow(url);
    return f.navigate(url).then((g) => (g || f).focus()).catch(() => self.clients.openWindow(url));
  }));
});
