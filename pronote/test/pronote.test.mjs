import assert from "node:assert/strict";
import { mkdtemp, readFile, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { adresseLocale, creerCompte, creerFetcher, lireQr, listerPieces, pageLisible, telechargerPiece, traduire, verifierHotePublic } from "../pronote.mjs";

const maths = { id: "s1", name: "MATHEMATIQUES", inGroups: false };
const reseau = { id: "s2", name: "SISR - RESEAUX", inGroups: false };

class BadCredentialsError extends Error {
  name = "BadCredentialsError";
}

/** Faux Pawnote : même API, données fixes, jetons qui tournent. */
function fauxPawnote({ refuser = false } = {}) {
  let n = 0;
  const appels = [];
  const session = () => ({
    userResource: {
      name: "MARTIN Camille", className: "BTS SIO 2", establishmentName: "Lycée Test",
      tabs: new Map([[198, {
        periods: [
          { id: "pa", name: "Année continue", startDate: new Date("2026-09-01"), endDate: new Date("2027-07-01") },
          { id: "p1", name: "Semestre 1", startDate: new Date("2026-09-01"), endDate: new Date("2027-01-31") },
          { id: "p2", name: "Semestre 2", startDate: new Date("2027-02-01"), endDate: new Date("2027-07-01") },
        ],
      }]]),
    },
  });
  const refresh = (username) => ({
    url: "https://0000000a.index-education.net/pronote", token: `jeton-${++n}`,
    username, kind: 6, navigatorIdentifier: "nav",
  });
  return {
    appels,
    AccountKind: { STUDENT: 6 },
    TabLocation: { Grades: 198 },
    createSessionHandle: session,
    async loginQrCode(s, info) {
      appels.push(["qr", info]);
      if (refuser) throw new BadCredentialsError();
      return refresh(info.qr.login);
    },
    async loginCredentials(s, auth) {
      appels.push(["identifiants", auth]);
      return refresh(auth.username);
    },
    async loginToken(s, auth) {
      appels.push(["jeton", auth]);
      if (refuser || auth.token === "perime") throw new BadCredentialsError();
      return refresh(auth.username);
    },
    async assignmentsFromIntervals(s, debut, fin) {
      appels.push(["devoirs", debut, fin]);
      return [{
        id: "d1", subject: maths, description: "<p>Réviser les <b>suites</b> pour le DS</p>",
        deadline: new Date("2026-10-27T07:00:00Z"), done: false, themes: [{ name: "Suites" }],
      }];
    },
    async timetableFromIntervals() {
      return {
        classes: [
          { is: "lesson", id: "c1", subject: reseau, test: true, canceled: false, startDate: new Date("2026-10-28T08:00:00Z"),
            endDate: new Date("2026-10-28T10:00:00Z"), teacherNames: ["M. Prof"], classrooms: ["B12"] },
          { is: "lesson", id: "c2", subject: maths, test: false, canceled: false, startDate: new Date(), endDate: new Date() },
          { is: "lesson", id: "c3", subject: maths, test: true, canceled: true, startDate: new Date(), endDate: new Date() },
          { is: "activity", id: "a1", title: "Sortie" },
          { is: "lesson", id: "c4", subject: maths, test: false, canceled: false, exempted: true, status: "Dispensé",
            startDate: new Date("2026-10-29T07:00:00Z"), endDate: new Date("2026-10-29T09:00:00Z") },
          { is: "lesson", id: "c5", subject: reseau, test: false, canceled: false, status: "Élève dispensé",
            startDate: new Date("2026-10-29T12:00:00Z"), endDate: new Date("2026-10-29T13:00:00Z") },
        ],
      };
    },
    parseTimetable() {},
    async gradesOverview(s, periode) {
      appels.push(["notes", periode.id]);
      return {
        overallAverage: { kind: 0, points: periode.id === "p1" ? 14.2 : 12 },
        classAverage: { kind: 0, points: 11.8 },
        subjectsAverages: [{ subject: maths, student: { kind: 0, points: 15 }, class_average: { kind: 0, points: 11.5 },
          min: { kind: 0, points: 4 }, max: { kind: 0, points: 18 }, outOf: { kind: 0, points: 20 }, backgroundColor: "#f00" }],
        grades: [{
          id: "g1", subject: maths, date: new Date("2026-10-10T00:00:00Z"), value: { kind: 0, points: 15 },
          outOf: { kind: 0, points: 20 }, average: { kind: 0, points: 11.5 }, coefficient: 2, comment: "DS suites", isOutOf20: true,
        }],
      };
    },
  };
}

const QR = JSON.stringify({ jeton: "abc", login: "def", url: "https://0000000a.index-education.net/pronote/mobile.eleve.html" });

const SANS_REUTILISATION = { duree: 0, inactivite: 0, presence: 0, entreTelechargements: 0 };

async function nouveau(options, compteOptions = {}) {
  const dossier = await mkdtemp(join(tmpdir(), "pronote-"));
  const pawnote = fauxPawnote(options);
  const fichier = join(dossier, "compte.json");
  return { compte: creerCompte({ pawnote, fichier, journal: () => {}, ...compteOptions }), pawnote, fichier };
}

test("pas connecté au départ, synchro refusée", async () => {
  const { compte } = await nouveau();
  assert.deepEqual(await compte.etat(), { connecte: false });
  await assert.rejects(compte.synchro(), /pas connecté/);
});

test("connexion QR : profil gardé, jeton stocké sans mot de passe, fichier privé", async () => {
  const { compte, fichier } = await nouveau();
  const profil = await compte.connexionQr({ qr: QR, pin: "1234" });
  assert.equal(profil.classe, "BTS SIO 2");
  const etat = JSON.parse(await readFile(fichier, "utf8"));
  assert.equal(etat.refresh.token, "jeton-1");
  assert.equal(etat.refresh.password, undefined);
  assert.equal((await stat(fichier)).mode & 0o777, 0o600);
  const e = await compte.etat();
  assert.equal(e.connecte, true);
  assert.equal(e.nom, "MARTIN Camille");
});

test("QR invalide ou PIN invalide refusés avant d'appeler Pronote", async () => {
  const { compte, pawnote } = await nouveau();
  await assert.rejects(compte.connexionQr({ qr: "bonjour", pin: "1234" }), /QR code/);
  await assert.rejects(compte.connexionQr({ qr: QR, pin: "12" }), /PIN/);
  assert.equal(pawnote.appels.length, 0);
});

test("QR refusé par Pronote : message en français", async () => {
  const { compte } = await nouveau({ refuser: true });
  await assert.rejects(compte.connexionQr({ qr: QR, pin: "1234" }), /refusé la connexion/);
});

test("synchro : jeton renouvelé, contrôles, devoirs et notes de la période en cours", async () => {
  const { compte, pawnote, fichier } = await nouveau({}, { reutilisation: SANS_REUTILISATION });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const r = await compte.synchro({ jours: 14, maintenant: new Date("2026-10-23T12:00:00") });
  assert.equal(JSON.parse(await readFile(fichier, "utf8")).refresh.token, "jeton-2");
  const jeton = pawnote.appels.find((a) => a[0] === "jeton")[1];
  assert.equal(jeton.token, "jeton-1");
  // Même appareil à l'appairage, dans le fichier et à la reconnexion : sinon Pronote voit un inconnu et refuse
  const appairage = pawnote.appels.find((a) => a[0] === "qr")[1].deviceUUID;
  assert.ok(appairage);
  assert.equal(jeton.deviceUUID, appairage);
  assert.equal(JSON.parse(await readFile(fichier, "utf8")).deviceUUID, appairage);
  assert.deepEqual(r.controles.map((c) => c.id), ["c1"]);
  assert.equal(r.controles[0].matiere, "SISR - RESEAUX");
  // Emploi du temps : sans les cours annulés ni les créneaux sans heure ; « Dispensé » = en entreprise
  assert.deepEqual(r.emploi_du_temps.map((c) => [c.matiere, c.dispense]),
    [["SISR - RESEAUX", false], ["MATHEMATIQUES", true], ["SISR - RESEAUX", true], ["MATHEMATIQUES", false]]);
  assert.equal(r.emploi_du_temps[1].fin, "2026-10-29T09:00:00.000Z");
  assert.equal(r.emploi_du_temps[0].salle, "B12");
  assert.equal(r.emploi_du_temps[0].prof, "M. Prof");
  assert.equal(r.devoirs[0].pour_le, "2026-10-27T07:00:00.000Z");
  assert.deepEqual(r.devoirs[0].themes, ["Suites"]);
  assert.equal(r.notes.periode, "Semestre 1");
  assert.deepEqual(r.notes.notes[0].valeur, { genre: 0, points: 15 });
  assert.equal(r.notes.notes[0].ramenee, true);
  assert.deepEqual(r.erreurs, []);
  const [, debut, fin] = pawnote.appels.find((a) => a[0] === "devoirs");
  assert.equal((fin - debut) / 86400000, 14);
});

test("notes : moyennes officielles, périodes, et autres périodes seulement sur demande (4 au plus)", async () => {
  const { compte, pawnote } = await nouveau();
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const maintenant = new Date("2027-03-01T12:00:00");
  let r = await compte.synchro({ maintenant });
  assert.equal(r.notes.periode, "Semestre 2");
  assert.deepEqual(r.notes.periodes.map((p) => p.nom), ["Année continue", "Semestre 1", "Semestre 2"]);
  assert.deepEqual(r.notes.moyenne_classe, { genre: 0, points: 11.8 });
  assert.deepEqual(r.notes.moyennes[0], { matiere: "MATHEMATIQUES", eleve: { genre: 0, points: 15 },
    classe: { genre: 0, points: 11.5 }, min: { genre: 0, points: 4 }, max: { genre: 0, points: 18 },
    sur: { genre: 0, points: 20 }, couleur: "#f00" });
  assert.deepEqual(r.notes.autres, []);
  assert.equal(pawnote.appels.filter((a) => a[0] === "notes").length, 1);   // une seule requête de notes
  pawnote.appels.length = 0;
  r = await compte.synchro({ maintenant, periodes: ["Semestre 1", "Semestre 2", "Inconnue"] });
  assert.deepEqual(r.notes.autres.map((a) => [a.periode, a.moyenne.points]), [["Semestre 1", 14.2]]);
  assert.deepEqual(pawnote.appels.filter((a) => a[0] === "notes").map((a) => a[1]), ["p2", "p1"]);
  // « * » (première synchro) : toutes les autres périodes, sans l'année
  pawnote.appels.length = 0;
  r = await compte.synchro({ maintenant, periodes: ["*"] });
  assert.deepEqual(r.notes.autres.map((a) => a.periode), ["Semestre 1"]);
  // Dernier jour d'une période (Pronote donne minuit) : elle est encore en cours
  r = await compte.synchro({ maintenant: new Date("2027-01-31T18:00:00") });
  assert.equal(r.notes.periode, "Semestre 1");
  // Semestres qui se chevauchent (S2 commencé dès décembre, S1 pas fini) : la période du moment = S2
  const chevauche = await nouveau();
  chevauche.pawnote.createSessionHandle = () => ({ userResource: { name: "X", tabs: new Map([[198, { periods: [
    { id: "p1", name: "Semestre 1", startDate: new Date("2026-09-01"), endDate: new Date("2027-01-31") },
    { id: "p2", name: "Semestre 2", startDate: new Date("2026-12-01"), endDate: new Date("2027-06-30") },
  ] }]]) } });
  await chevauche.compte.connexionQr({ qr: QR, pin: "1234" });
  r = await chevauche.compte.verification({ maintenant: new Date("2026-12-10T12:00:00") });
  assert.equal(r.notes.periode, "Semestre 2");
  r = await chevauche.compte.synchro({ maintenant: new Date("2026-12-10T12:00:00"), periodes: ["Semestre 1"] });
  assert.deepEqual([r.notes.periode, ...r.notes.autres.map((a) => a.periode)], ["Semestre 2", "Semestre 1"]);
  // La vérification fréquente ne lit jamais d'autre période
  pawnote.appels.length = 0;
  await compte.verification({ maintenant });
  assert.equal(pawnote.appels.filter((a) => a[0] === "notes").length, 1);
});

test("cours suivis : annulés compris, avec salle, prof et statut Pronote", async () => {
  const { compte } = await nouveau();
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const r = await compte.synchro({ jours: 14, maintenant: new Date("2026-10-23T12:00:00") });
  assert.equal(r.cours.length, 5);   // les 5 cours, sans l'activité
  const annule = r.cours.find((c) => c.annule);
  assert.equal(annule.matiere, "MATHEMATIQUES");
  const b12 = r.cours.find((c) => c.salle === "B12");
  assert.deepEqual([b12.prof, b12.annule, b12.dispense], ["M. Prof", false, false]);
  assert.ok(r.cours.find((c) => c.statut === "Dispensé").dispense);
});

test("vérification rapide : emploi du temps des 8 jours et notes, sans devoirs", async () => {
  const { compte, pawnote } = await nouveau();
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const r = await compte.verification({ maintenant: new Date("2026-10-23T12:00:00") });
  assert.equal(pawnote.appels.some((a) => a[0] === "devoirs"), false);
  assert.equal(r.cours.length, 5);
  assert.equal(r.emploi_du_temps.length, 4);
  assert.equal(r.notes.notes.length, 1);
  assert.equal((new Date(r.au) - new Date(r.du)) / 86400000, 8);
});

test("jeton refusé : la connexion passe en expirée", async () => {
  const { compte, fichier } = await nouveau({}, { reutilisation: SANS_REUTILISATION });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const etat = JSON.parse(await readFile(fichier, "utf8"));
  etat.refresh.token = "perime";
  await (await import("node:fs/promises")).writeFile(fichier, JSON.stringify(etat));
  await assert.rejects(compte.synchro(), /refusé/);
  assert.deepEqual((await compte.etat()).connecte, false);
  assert.equal((await compte.etat()).expire, true);
  await assert.rejects(compte.synchro(), /expiré/);
});

test("compte Pronote désactivé : un seul essai, puis « reconnecte-toi »", async () => {
  const { compte, pawnote } = await nouveau({}, { reutilisation: SANS_REUTILISATION });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  pawnote.loginToken = async () => {
    pawnote.appels.push(["jeton"]);
    throw Object.assign(new Error("x"), { name: "AccountDisabledError" });
  };
  await assert.rejects(compte.synchro(), (e) => e.statut === 401 && /désactivé/.test(e.message));
  await assert.rejects(compte.synchro(), (e) => e.statut === 409);
  assert.equal(pawnote.appels.filter((a) => a[0] === "jeton").length, 1);
});

test("compte déjà relié : reconnecté avec l'identifiant de son fichier, jamais remplacé", async () => {
  const { compte, pawnote, fichier } = await nouveau({}, { reutilisation: SANS_REUTILISATION });
  // Fichier écrit par une version d'avant (l'identifiant n'est pas forcément celui de l'appairage)
  await writeFile(fichier, JSON.stringify({ deviceUUID: "appareil-d-avant", expire: false, profil: { nom: "X" },
    refresh: { url: "https://x/pronote", token: "t", username: "u", kind: 6, navigatorIdentifier: "nav" } }));
  await compte.synchro();
  await compte.synchro();
  assert.deepEqual(pawnote.appels.filter((a) => a[0] === "jeton").map((a) => a[1].deviceUUID), ["appareil-d-avant", "appareil-d-avant"]);
  assert.equal(JSON.parse(await readFile(fichier, "utf8")).deviceUUID, "appareil-d-avant");
  assert.equal((await compte.etat()).connecte, true);
});

test("une section en erreur n'empêche pas les autres", async () => {
  const { compte, pawnote } = await nouveau();
  pawnote.gradesOverview = async () => { throw new Error("boum"); };
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const r = await compte.synchro();
  assert.equal(r.notes, null);
  assert.equal(r.devoirs.length, 1);
  assert.match(r.erreurs[0], /^notes : .*boum/);
});

test("déconnexion", async () => {
  const { compte } = await nouveau();
  await compte.connexionIdentifiants({ url: "https://x/pronote", username: "u", password: "p" });
  assert.equal((await compte.etat()).connecte, true);
  await compte.deconnexion();
  assert.deepEqual(await compte.etat(), { connecte: false });
});

test("lireQr : format actuel de Pronote et copier-coller abîmé", () => {
  const brut = '{"avecPageConnexion":false,"jeton":"A1B2","login":"C3D4","url":"https://0000000a.index-education.net/pronote/mobile.eleve.html"}';
  const attendu = { avecPageConnexion: false, jeton: "A1B2", login: "C3D4", url: "https://0000000a.index-education.net/pronote/mobile.eleve.html" };
  assert.deepEqual(lireQr(brut), attendu);
  assert.deepEqual(lireQr(`  \uFEFF${brut}\n`), attendu);
  assert.deepEqual(lireQr(brut.replaceAll('"', (m, i) => (i % 2 ? "\u201C" : "\u201D"))), attendu);
  assert.deepEqual(lireQr(`QR : ${brut} fin`), attendu);
  assert.deepEqual(lireQr(encodeURIComponent(brut)), attendu);
  assert.deepEqual(lireQr(JSON.parse(brut)), attendu);
  assert.throws(() => lireQr('{"avecPageConnexion":false,"jeton":"A1B2","url":"https://x/pronote/mobile.eleve.html"}'), /il manque : login/);
  assert.throws(() => lireQr('{"jeton":"a","login":"b","url":"https://x/pronote/"}'), /espace élève mobile/);
  assert.throws(() => lireQr("bonjour"), /illisible/);
  assert.throws(() => lireQr(""), /illisible/);
});

test("connexion QR : PIN avec espaces accepté, QR passé à Pawnote nettoyé", async () => {
  const { compte, pawnote } = await nouveau();
  await compte.connexionQr({ qr: `\u201C${QR}`, pin: " 1234 " });
  const [, info] = pawnote.appels.find((a) => a[0] === "qr");
  assert.equal(info.pin, "1234");
  assert.equal(info.qr.jeton, "abc");
});

function reponse(status, corps = "", entetes = {}) {
  return new Response(status >= 300 && status < 400 ? null : corps, { status, headers: entetes });
}

test("fetcher : suit les redirections des GET avec les cookies, pas celles des POST", async () => {
  const vus = [];
  const journal = [];
  const faux = async (url, opts) => {
    vus.push([opts.method, url, opts.headers.Cookie]);
    if (url.startsWith("http://lycee.fr/pronote/")) {
      return reponse(301, "", { location: "https://lycee.fr/pronote/mobile.eleve.html?fd=1&login=true" });
    }
    if (url === "https://lycee.fr/pronote/mobile.eleve.html?fd=1&login=true") {
      if (!opts.headers.Cookie?.includes("etab=1")) {
        return reponse(302, "", { location: "/pronote/mobile.eleve.html?fd=1&login=true", "set-cookie": "etab=1; Path=/" });
      }
      return reponse(200, "<html>>PRONOTE 2026.0.1<script>try{Start({h:1})}catch(e){}</script></html>");
    }
    return reponse(302, "", { location: "https://ailleurs/" });
  };
  const fetcher = creerFetcher({ fetch: faux, journal: (m) => journal.push(m) });
  const r = await fetcher({ url: new URL("http://lycee.fr/pronote/mobile.eleve.html?fd=1&login=true"), headers: { Cookie: "appliMobile=1" } });
  assert.equal(r.status, 200);
  assert.match(r.content, /PRONOTE 2026/);
  assert.equal(vus.at(-1)[2], "appliMobile=1; etab=1");
  assert.equal(journal.length, 2);
  vus.length = 0;
  const p = await fetcher({ url: new URL("https://lycee.fr/pronote/appelfonction/3/x"), method: "POST", content: "{}" });
  assert.equal(p.status, 302);
  assert.equal(vus.length, 1);
  assert.deepEqual(fetcher.dernier, { methode: "POST", url: "https://lycee.fr/pronote/appelfonction/3/x", statut: 302, lieu: "https://ailleurs/" });
});

test("fetcher : s'arrête après 5 redirections", async () => {
  let n = 0;
  const fetcher = creerFetcher({ fetch: async () => (n++, reponse(302, "", { location: "/boucle" })), journal: () => {} });
  const r = await fetcher({ url: new URL("https://x/pronote/mobile.eleve.html") });
  assert.equal(r.status, 302);
  assert.equal(n, 6);
});

test("page indisponible : le message dit ce que le serveur a répondu", () => {
  const e = new Error("The requested page does not exist");
  e.name = "PageUnavailableError";
  const fetcher = { dernier: { methode: "GET", url: "https://x/pronote/mobile.eleve.html", statut: 302, lieu: "https://ent.fr/cas/login" } };
  assert.match(traduire(e, fetcher).message,
    /renvoyé sa page.*GET https:\/\/x\/pronote\/mobile\.eleve\.html → HTTP 302, redirige vers https:\/\/ent\.fr\/cas\/login/);
  assert.match(traduire(e).message, /^Pronote n'a pas renvoyé sa page/);
});

const START = "<script>try{Start({h:'1',a:6,d:true})}catch(e){}</script>";

test("pageLisible : version affichée autrement, page sans Start", () => {
  assert.equal(pageLisible(`<div>>PRONOTE 2025.2.6</div>${START}`), `<div>>PRONOTE 2025.2.6</div>${START}`);
  assert.match(pageLisible(`<span>PRONOTE&nbsp;2026.1.3</span>${START}`), />PRONOTE 2026\.1\.3/);
  assert.match(pageLisible(`<script>var info={"version":"2026.1.3"}</script>${START}`), />PRONOTE 2026\.1\.3/);
  assert.match(pageLisible(`<footer>Index Éducation 2026.1.3</footer>${START}`), />PRONOTE 2026\.1\.3/);
  assert.equal(pageLisible("<title>Mettez à jour l'application</title>"), null);
  assert.equal(pageLisible(START), null);
});

test("pageLisible : une page faite exprès ne fige pas le service", () => {
  const debut = performance.now();
  assert.equal(pageLisible(`Start PRONOTE${"\u00A0".repeat(50_000)}`), null);
  assert.equal(pageLisible("Start({".repeat(5_000)), null);
  assert.ok(performance.now() - debut < 1000);
  assert.match(pageLisible("Start PRONOTE\u00A0&nbsp; – \u00A02026.2.7"), />PRONOTE 2026\.2\.7</u);
});

test("fetcher : page non reconnue avec l'UA de l'appli → nouvel essai en navigateur de bureau, gardé ensuite", async () => {
  const vus = [];
  const faux = async (url, opts) => {
    const ua = opts.headers["User-Agent"];
    vus.push(ua.includes("PRONOTE Mobile") ? "appli" : "bureau");
    if (url.includes("mobile.eleve.html")) {
      return ua.includes("PRONOTE Mobile")
        ? reponse(200, "<title>Application obsolète</title><p>Mettez à jour</p>")
        : reponse(200, `<div>>PRONOTE 2026.1.3</div>${START}`);
    }
    return reponse(200, "{}");
  };
  const journal = [];
  const fetcher = creerFetcher({ fetch: faux, journal: (m) => journal.push(m) });
  const entetes = { "User-Agent": "Mozilla/5.0 PRONOTE Mobile APP Version/2.0.11", Cookie: "appliMobile=1" };
  const r = await fetcher({ url: new URL("https://x/pronote/mobile.eleve.html?fd=1&login=true"), headers: entetes });
  assert.match(r.content, /PRONOTE 2026\.1\.3/);
  await fetcher({ url: new URL("https://x/pronote/appelfonction/3/1"), method: "POST", headers: entetes, content: "{}" });
  assert.deepEqual(vus, ["appli", "bureau", "bureau"]);
  assert.match(journal[0], /Application obsolète/);
});

test("fetcher : page jamais reconnue → gardée pour diagnostic, titre dans l'erreur", async () => {
  const { mkdtemp } = await import("node:fs/promises");
  const dossier = await mkdtemp(join(tmpdir(), "diag-"));
  const diagnostic = join(dossier, "page.html");
  const fetcher = creerFetcher({
    fetch: async () => reponse(200, "<title>Connexion ENT</title><p>Redirection…</p>"),
    journal: () => {}, diagnostic,
  });
  const r = await fetcher({ url: new URL("https://x/pronote/mobile.eleve.html"), headers: { "User-Agent": "PRONOTE Mobile" } });
  assert.match(r.content, /Connexion ENT/);
  assert.match(await readFile(diagnostic, "utf8"), /Redirection/);
  const e = new Error("x");
  e.name = "PageUnavailableError";
  assert.match(traduire(e, fetcher).message, /HTTP 200, page « Connexion ENT »/);
});

test("page réelle Pronote 2026.2.7 : la session démarre", async () => {
  const pawnote = await import("@blockshub/pawnote-lts");
  const page = await readFile(new URL("./pages/pronote-2026.2.7.html", import.meta.url), "utf8");
  const servir = (contenu) => async () => new Response(contenu, { status: 200 });
  const essai = async (fetcher) => {
    const session = pawnote.createSessionHandle(fetcher);
    try {
      await pawnote.loginToken(session, {
        url: "https://0000000a.index-education.net/pronote", kind: 6, username: "u", token: "t", deviceUUID: "d",
      });
    } catch (e) {
      return { session, erreur: e };
    }
    return { session };
  };
  // Page brute (Pawnote-LTS sait la lire) et page passée par le fetcher de Claunote :
  // la session est initialisée dans les deux cas (l'échec suivant vient du faux serveur)
  for (const fetcher of [
    async () => ({ status: 200, content: page, headers: new Headers() }),
    creerFetcher({ fetch: servir(page), journal: () => {} }),
  ]) {
    const { session, erreur } = await essai(fetcher);
    assert.notEqual(erreur?.name, "PageUnavailableError");
    assert.equal(session.information.id, 3504712);
    assert.equal(session.information.accountKind, 6);
    assert.deepEqual(session.instance.version, [2026, 2, 7]);
  }
});

const RESSOURCES = [{
  id: "r1", subject: { name: "SISR - RESEAUX" }, startDate: new Date("2026-10-06T08:00:00Z"),
  contents: [
    { title: "Chapitre 3 : VLAN", categoryText: "Cours", files: [
      { kind: 1, name: "cours-vlan.pdf", url: "https://x/pronote/FichiersExternes/AAA/cours-vlan.pdf?Session=1", id: "n1" },
      { kind: 0, name: "Cisco Packet Tracer", url: "https://www.netacad.com/pt", id: "n2" },
    ] },
    { description: "<p>Corrigé du <b>TP 2</b></p>", categoryText: "Correction", files: [
      { kind: 1, name: "corrige-tp2.docx", url: "https://x/pronote/FichiersExternes/BBB/corrige-tp2.docx?Session=1", id: "n3" },
    ] },
  ],
}];
const DEVOIRS_PJ = [{
  id: "d9", subject: { name: "CEJM" }, deadline: new Date("2026-10-27T07:00:00Z"),
  description: "<p>Lire le dossier</p>", attachments: [
    { kind: 1, name: "dossier4.pdf", url: "https://x/pronote/FichiersExternes/CCC/dossier4.pdf?Session=1", id: "n4" },
  ],
}];

test("listerPieces : ressources et devoirs, clés stables, liens à part", () => {
  const p = listerPieces(RESSOURCES, DEVOIRS_PJ);
  assert.deepEqual(p.map((x) => x.cle), [
    "ressource:SISR - RESEAUX:2026-10-06:cours-vlan.pdf",
    "ressource:SISR - RESEAUX:2026-10-06:Cisco Packet Tracer",
    "ressource:SISR - RESEAUX:2026-10-06:corrige-tp2.docx",
    "devoir:CEJM:2026-10-27:dossier4.pdf",
  ]);
  assert.equal(p[0].titre, "Chapitre 3 : VLAN");
  assert.equal(p[1].lien, "https://www.netacad.com/pt");
  assert.equal(p[2].titre, "Corrigé du TP 2");
  assert.equal(p[3].categorie, "Travail à faire");
});

test("documents : télécharge les nouveaux, saute ceux déjà vus, respecte la limite", async () => {
  const dossier = await mkdtemp(join(tmpdir(), "pronote-"));
  const pawnote = fauxPawnote();
  pawnote.resourcesFromIntervals = async () => RESSOURCES;
  pawnote.assignmentsFromIntervals = async () => DEVOIRS_PJ;
  const telecharges = [];
  const fetch = async (url, opts) => {
    telecharges.push(url);
    assert.match(opts.headers["User-Agent"], /PRONOTE Mobile/);
    if (url.includes("BBB")) return new Response("non", { status: 404 });
    return new Response(Buffer.from(`%PDF ${url}`), { status: 200 });
  };
  const compte = creerCompte({ pawnote, fichier: join(dossier, "c.json"), fetch, journal: () => {},
    reutilisation: { duree: 3600e3, inactivite: 3600e3, presence: 0, entreTelechargements: 0 } });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  const r = await compte.documents({ deja: ["devoir:CEJM:2026-10-27:dossier4.pdf"] });
  assert.equal(telecharges.length, 2);
  const [vlan, lien, corrige] = r.documents;
  assert.equal(Buffer.from(vlan.contenu, "base64").toString(), "%PDF https://x/pronote/FichiersExternes/AAA/cours-vlan.pdf?Session=1");
  assert.equal(vlan.url, undefined);
  assert.equal(lien.url, "https://www.netacad.com/pt");
  assert.equal(lien.contenu, undefined);
  assert.match(corrige.erreur, /HTTP 404/);
  assert.equal(r.restant, 0);

  const limite = await compte.documents({ maxOctets: 1 });
  assert.equal(limite.documents.filter((d) => d.contenu).length, 1);
  assert.equal(limite.restant, 2);
});

/** Compte relié dont les profs ont déposé `n` fichiers ; `fetch` répond aux téléchargements. */
async function avecFichiers(n, fetch, options = {}) {
  const r = await nouveau({}, { fetch, reutilisation: { duree: 1e9, inactivite: 1e9, presence: 0, entreTelechargements: 0 }, ...options });
  r.pawnote.resourcesFromIntervals = async () => [{ subject: reseau, startDate: new Date("2026-10-06T08:00:00Z"), contents: [
    { title: "Cours", files: Array.from({ length: n }, (_, i) => ({ kind: 1, name: `f${i}.pdf`, url: `https://x/${i}` })) }] }];
  r.pawnote.assignmentsFromIntervals = async () => [];
  await r.compte.connexionQr({ qr: QR, pin: "1234" });
  return r;
}

test("documents : un lot s'arrête au bout de 5 min, le reste vient au lot suivant", async () => {
  let t = 0;
  const { compte } = await avecFichiers(450, async () => { t += 1500; return new Response("%PDF"); }, { maintenant: () => t });
  const deja = [];
  const lots = [];
  let r;
  do {
    r = await compte.documents({ deja });
    deja.push(...r.documents.map((d) => d.cle));
    lots.push(r.documents.length);
  } while (r.restant);
  assert.deepEqual(lots, [200, 200, 50]);
});

test("documents : le lot cède la place à une synchro demandée pendant ce temps", async () => {
  let synchro;
  const { compte } = await avecFichiers(5, async () => { synchro ??= compte.synchro(); return new Response("%PDF"); });
  const r = await compte.documents({});
  assert.equal(r.documents.length, 1);
  assert.equal(r.restant, 4);
  assert.deepEqual((await synchro).erreurs, []);
});

test("documents : session éteinte sans le dire (tout en 403) → reconnexion, aucun fichier en échec", async () => {
  let eteinte = false;
  const { compte, pawnote } = await avecFichiers(3, async () => new Response("x", { status: eteinte ? 403 : 200 }));
  const lister = pawnote.resourcesFromIntervals, jeton = pawnote.loginToken;
  pawnote.resourcesFromIntervals = async (...a) => {
    if (eteinte) throw Object.assign(new Error("expirée"), { name: "SessionExpiredError" });
    return lister(...a);
  };
  pawnote.loginToken = async (...a) => { eteinte = false; return jeton(...a); };
  const cles = (await compte.documents({})).documents.map((d) => d.cle);   // la liste est gardée
  eteinte = true;
  const r = await compte.documents({ deja: cles.slice(0, 1) });
  assert.deepEqual(r.documents.map((d) => [d.cle, d.erreur]), cles.slice(1).map((c) => [c, undefined]));
  assert.deepEqual(r.erreurs, []);
  assert.equal(connexions(pawnote), 2);
});

test("documents : un seul fichier interdit, session vivante → échec noté, pas de reconnexion", async () => {
  const { compte, pawnote } = await avecFichiers(1, async () => new Response("x", { status: 403 }));
  await compte.documents({});
  const r = await compte.documents({});
  assert.match(r.documents[0].erreur, /HTTP 403/);
  assert.equal(connexions(pawnote), 1);
});

test("un fichier de jeton par compte Claunote", async () => {
  const { creerComptes, fichierDuCompte } = await import("../comptes.mjs");
  assert.equal(fichierDuCompte("/data/compte.json", null), "/data/compte.json");
  assert.equal(fichierDuCompte("/data/compte.json", "1"), "/data/compte.json");
  assert.equal(fichierDuCompte("/data/compte.json", "7"), "/data/compte-7.json");
  for (const mauvais of ["../1", "0", "1a", "-3", "1/2"]) assert.throws(() => fichierDuCompte("/data/compte.json", mauvais));
  const dossier = await mkdtemp(join(tmpdir(), "comptes-"));
  const comptes = creerComptes({ pawnote: {}, fichier: join(dossier, "compte.json") });
  assert.equal(comptes.pour("7"), comptes.pour("7"));
  assert.notEqual(comptes.pour("7"), comptes.pour(null));
  assert.equal((await comptes.pour("7").etat()).connecte, false);
});

test("blocage par Pronote (IP suspendue, trop de requêtes, HTTP 403/429) : erreur marquée « bloque »", () => {
  for (const nom of ["SuspendedIPError", "RateLimitedError"]) {
    const e = new Error("x");
    e.name = nom;
    assert.equal(traduire(e).bloque, true);
  }
  const e = new Error("x");
  e.name = "PageUnavailableError";
  assert.equal(traduire(e, { dernier: { methode: "GET", url: "https://x/", statut: 429 } }).bloque, true);
  assert.equal(traduire(e, { dernier: { methode: "GET", url: "https://x/", statut: 302 } }).bloque, false);
  assert.equal(traduire(e).statut, 502);
  e.name = "BadCredentialsError";
  assert.equal(traduire(e).bloque, false);
  assert.equal(traduire(e).statut, 401);   // PIN faux : la personne corrige, ce n'est pas une panne de Pronote
});

test("adresse du réseau local refusée (SSRF vers les services Docker)", async () => {
  const resoudre = (adresses) => async () => adresses.map((address) => ({ address }));
  for (const ip of ["127.0.0.1", "10.0.0.5", "172.18.0.3", "192.168.1.1", "169.254.169.254", "::1", "fd00::1", "::ffff:10.0.0.1"]) {
    assert.equal(adresseLocale(ip), true, ip);
  }
  assert.equal(adresseLocale("185.35.31.10"), false);
  await assert.rejects(verifierHotePublic(new URL("http://ollama:11434/"), resoudre(["172.18.0.4"])), /réseau local/u);
  await assert.rejects(verifierHotePublic(new URL("https://10.0.0.1/pronote/"), resoudre([])), /réseau local/u);
  await assert.rejects(verifierHotePublic(new URL("https://x.fr/"), resoudre(["203.0.113.9", "127.0.0.1"])), /réseau local/u);
  await verifierHotePublic(new URL("https://demo.index-education.net/pronote/"), resoudre(["185.35.31.10"]));
  // Redirection vers le réseau local : refusée au saut suivant
  const vus = [];
  const fetcher = creerFetcher({
    fetch: async (u) => (vus.push(u), { status: 302, headers: new Headers({ location: "http://db:5432/" }), text: async () => "" }),
    journal: () => {},
    verifierHote: (u) => verifierHotePublic(u, resoudre([u.hostname === "db" ? "172.18.0.2" : "185.35.31.10"])),
  });
  await assert.rejects(fetcher({ url: new URL("https://lycee.index-education.net/pronote/mobile.eleve.html"), method: "GET", headers: {} }),
    /réseau local/u);
  assert.equal(vus.length, 1);
});

test("pièce jointe : une redirection du serveur Pronote vers le réseau interne est refusée (SSRF)", async () => {
  const resoudre = (u) => async () => [{ address: u.hostname === "site" ? "172.18.0.5" : "185.35.31.10" }];
  const verifierHote = (u) => verifierHotePublic(u, resoudre(u));
  const vus = [];
  const fetch = async (u, opts) => {
    vus.push(u);
    assert.equal(opts.redirect, "manual");   // jamais suivie en douce par fetch
    return new Response("", { status: 302, headers: { location: "http://site:8000/comptes" } });
  };
  await assert.rejects(telechargerPiece("https://lycee.index-education.net/pronote/FichiersExternes/x.pdf", { fetch, verifierHote }),
    /réseau local/u);
  assert.deepEqual(vus, ["https://lycee.index-education.net/pronote/FichiersExternes/x.pdf"]);
  await assert.rejects(telechargerPiece("file:///etc/passwd", { fetch, verifierHote }), /refusée/u);
  // Une redirection vers Internet reste suivie
  const ok = await telechargerPiece("https://a.fr/x.pdf", {
    fetch: async (u) => (u.startsWith("https://a.fr") ? new Response("", { status: 302, headers: { location: "https://b.fr/y.pdf" } })
      : new Response("%PDF", { status: 200 })), verifierHote });
  assert.equal(await ok.text(), "%PDF");
});

test("service : sans le jeton partagé, aucun appel ne passe", async () => {
  const { autorise, ENTETE } = await import("../jeton.mjs");
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const fichier = join(mkdtempSync(join(tmpdir(), "jeton-")), "pronote");
  assert.equal(autorise(undefined, {}), true);              // développement : pas de fichier configuré
  assert.equal(autorise(fichier, { [ENTETE]: "x" }), false); // fichier pas encore créé : tout est refusé
  const jeton = "a".repeat(64);
  writeFileSync(fichier, jeton + "\n");
  assert.equal(autorise(fichier, {}), false);
  assert.equal(autorise(fichier, { [ENTETE]: "a".repeat(63) }), false);
  assert.equal(autorise(fichier, { [ENTETE]: "b".repeat(64) }), false);
  assert.equal(autorise(fichier, { [ENTETE]: jeton }), true);
  writeFileSync(fichier, "court\n");                         // jeton abîmé : refus, jamais d'ouverture
  assert.equal(autorise(fichier, { [ENTETE]: "court" }), false);
});

// --- Moins de connexions à Pronote (#280 : l'IP de la box était suspendue) ---------------------------------------

const GARDEE = { duree: 4 * 3600e3, inactivite: 45 * 60e3, presence: 0, entreTelechargements: 0 };
const connexions = (pawnote) => pawnote.appels.filter((a) => ["jeton", "qr", "identifiants"].includes(a[0])).length;

test("session réutilisée : QR puis synchro, vérification et documents = une seule connexion", async () => {
  const { compte, pawnote } = await nouveau({}, { reutilisation: GARDEE });
  pawnote.resourcesFromIntervals = async () => [];
  await compte.connexionQr({ qr: QR, pin: "1234" });
  await compte.synchro();
  await compte.verification();
  await compte.documents({});
  await compte.documents({});
  assert.equal(connexions(pawnote), 1);
});

test("session trop vieille : nouvelle connexion", async () => {
  let t = 0;
  const { compte, pawnote } = await nouveau({}, { reutilisation: GARDEE, maintenant: () => t });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  t += 46 * 60e3;   // plus de 45 min sans échange
  await compte.verification();
  t += 10 * 60e3;
  await compte.verification();
  assert.deepEqual(pawnote.appels.filter((a) => ["jeton", "qr"].includes(a[0])).map((a) => a[0]), ["qr", "jeton"]);
});

test("session expirée côté Pronote : une reconnexion, puis l'opération est refaite", async () => {
  const { compte, pawnote } = await nouveau({}, { reutilisation: GARDEE });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  let premier = true;
  const edt = pawnote.timetableFromIntervals;
  pawnote.timetableFromIntervals = async (...a) => {
    if (premier) {
      premier = false;
      throw Object.assign(new Error("expirée"), { name: "SessionExpiredError" });
    }
    return edt(...a);
  };
  const r = await compte.verification();
  assert.equal(connexions(pawnote), 2);
  assert.deepEqual(r.erreurs, []);
  assert.equal(r.cours.length, 5);
});

test("IP suspendue pendant une opération : erreur « bloque » et session fermée", async () => {
  const { compte, pawnote } = await nouveau({}, { reutilisation: GARDEE });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  pawnote.timetableFromIntervals = async () => { throw Object.assign(new Error("ip"), { name: "SuspendedIPError" }); };
  await assert.rejects(compte.verification(), (e) => e.bloque === true && /bloqué l'adresse IP/.test(e.message));
  pawnote.timetableFromIntervals = async () => ({ classes: [] });
  await compte.verification();
  assert.equal(connexions(pawnote), 2);   // la session bloquée n'est pas reprise
});

test("page « adresse IP suspendue » reconnue comme un blocage, quelle que soit l'erreur de Pawnote", async () => {
  const fetcher = creerFetcher({
    fetch: async () => new Response("<html>Votre adresse IP est provisoirement suspendue</html>", { status: 200 }),
    journal: () => {}, verifierHote: null,
  });
  await fetcher({ url: new URL("https://x/pronote/appelfonction/6/1/a"), method: "POST", headers: {} });
  const e = Object.assign(new Error("?"), { name: "PageUnavailableError" });
  assert.equal(traduire(e, fetcher).bloque, true);
});

test("limiteur commun : 60 s entre deux connexions, 6 par heure, 30 par jour, gardé sur disque", async () => {
  const { creerLimiteur } = await import("../limiteur.mjs");
  const dossier = await mkdtemp(join(tmpdir(), "limiteur-"));
  const fichier = join(dossier, "connexions.json");
  let t = Date.UTC(2026, 11, 17, 8);
  const limites = { espace: 60e3, parHeure: 6, parJour: 30 };
  const l = creerLimiteur({ fichier, limites, maintenant: () => t, journal: () => {} });
  await l.autoriser();
  await assert.rejects(l.autoriser(), (e) => e.limite && e.statut === 429 && e.attendre === 60);
  for (let i = 0; i < 5; i++) {
    t += 61e3;
    await l.autoriser();
  }
  t += 61e3;
  await assert.rejects(l.autoriser(), /cette heure-ci/);
  // Redémarrage du service : le journal est relu, la limite tient toujours
  const relu = creerLimiteur({ fichier, limites, maintenant: () => t, journal: () => {} });
  await assert.rejects(relu.autoriser(), /cette heure-ci/);
  for (let h = 0; h < 4; h++) {
    t += 3600e3;
    for (let i = 0; i < 6; i++) {
      t += 61e3;
      await relu.autoriser();
    }
  }
  t += 3600e3;
  await assert.rejects(relu.autoriser(), /en 24 h/);
});

test("limite atteinte : Pronote n'est pas contacté", async () => {
  const { creerLimiteur } = await import("../limiteur.mjs");
  const limiteur = creerLimiteur({ limites: { espace: 60e3, parHeure: 6, parJour: 30 }, journal: () => {} });
  const { compte, pawnote } = await nouveau({}, { reutilisation: SANS_REUTILISATION, limiteur });
  await compte.connexionQr({ qr: QR, pin: "1234" });
  await assert.rejects(compte.synchro(), (e) => e.limite === true);
  assert.equal(connexions(pawnote), 1);
});

test("tous les comptes partagent le même limiteur (une seule IP)", async () => {
  const { creerComptes } = await import("../comptes.mjs");
  const dossier = await mkdtemp(join(tmpdir(), "pronote-"));
  const comptes = creerComptes({ pawnote: fauxPawnote(), fichier: join(dossier, "compte.json"), journal: () => {} });
  await comptes.pour("1").connexionQr({ qr: QR, pin: "1234" });
  await assert.rejects(comptes.pour("2").connexionQr({ qr: QR, pin: "1234" }), (e) => e.limite === true);
  assert.equal(comptes.limiteur.compte().heure, 1);
});
