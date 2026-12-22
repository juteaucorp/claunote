// Claunote hors ligne, côté page (voir sw.js et app/claunote/hors_ligne.py)
//   page relue sans réseau ─► bandeau « Hors ligne · version du … »
//   appli ouverte avec réseau ─► réponses de flashcards en attente envoyées, puis sw.js met à jour ce qu'il garde
(() => {
  const meta = (nom) => { const m = document.querySelector(`meta[name="${nom}"]`); return m ? m.content : null; };
  const compte = meta("claunote-compte");          // absent : pas connecté, ou « Voir en tant que »
  const marque = meta("claunote-hors-ligne");      // posé par sw.js sur une page gardée
  const CLE = compte ? `claunote-revues-${compte}` : null;
  const CLE_TELECHARGE = compte ? `claunote-hors-ligne-le-${compte}` : null;
  const INTERVALLE = 30 * 60 * 1000;

  // Réponses gardées en double : IndexedDB (idb-keyval : sans la limite de ~5 Mo, écritures sûres, demandé
  // « persistant » au navigateur) et localStorage (lisible tout de suite, au chargement de la page).
  //   lecture : localStorage, relu à chaque fois (un autre onglet a pu y écrire) ; mémoire s'il est plein
  //   changement : la même modification appliquée à la liste enregistrée de chacun, jamais la copie d'un onglet
  // Si l'un des deux a été vidé ou plein, l'autre suffit : aucune réponse donnée sans réseau ne se perd.
  const IDB = window.idbKeyval;
  const memoire = new Map();
  const lireLocal = (cle, defaut) => { try { return JSON.parse(localStorage.getItem(cle)) ?? defaut; } catch (e) { return defaut; } };
  const lire = (cle, defaut) => (memoire.has(cle) ? memoire.get(cle) : lireLocal(cle, defaut));
  const ecrire = (cle, v) => {
    try { localStorage.setItem(cle, JSON.stringify(v)); memoire.delete(cle); } catch (e) { memoire.set(cle, v); }
  };
  const modifier = (cle, f) => {
    ecrire(cle, f(lire(cle, [])));
    if (IDB) IDB.update(cle, (v) => f(v || [])).catch(() => {});
  };
  // Deux listes de réponses réunies sans doublon (même carte, même instant = même réponse)
  const reunir = (a, b) => {
    const vues = new Map();
    for (const r of [...(a || []), ...(b || [])]) if (r && r.carte != null) vues.set(`${r.carte}:${r.le}`, r);
    return [...vues.values()].sort((x, y) => x.le - y.le);
  };

  function attente() { return CLE ? lire(CLE, []) : []; }

  // Journal des réponses de cet appareil (3 jours) : une carte déjà revue ne revient pas tant que la liste gardée
  // des cartes date d'avant la réponse, même une fois la réponse envoyée
  const CLE_JOURNAL = compte ? `claunote-revues-faites-${compte}` : null;
  function journal() { return CLE_JOURNAL ? lire(CLE_JOURNAL, []) : []; }

  // IndexedDB relu une fois : ce qu'il a en plus (localStorage vidé par iOS, ou plein) revient dans les listes
  const pret = (IDB && CLE) ? Promise.all([IDB.get(CLE), IDB.get(CLE_JOURNAL)]).then(([enAttente, faites]) => {
    if (enAttente && enAttente.length) modifier(CLE, (l) => reunir(l, enAttente));
    if (faites && faites.length) modifier(CLE_JOURNAL, (l) => reunir(l, faites));
  }).catch(() => {}) : Promise.resolve();
  // Le navigateur garde ces données même quand la place manque (Safari : appli sur l'écran d'accueil)
  if (CLE && navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});

  function ajouter(carte, note) {
    if (!CLE) return;
    const r = { carte, note, le: Date.now() };
    modifier(CLE, (l) => reunir(l, [r]));
    modifier(CLE_JOURNAL, (l) => reunir(l.filter((x) => r.le - x.le < 3 * 864e5), [r]));
  }

  // Les réponses données sans réseau partent dès que le site répond ; gardées tant qu'il ne répond pas
  let envoi = null;
  async function envoyer() {
    await pret;
    if (envoi) return envoi;
    const l = attente();
    if (!l.length) return Promise.resolve({ appliquees: 0, ignorees: 0 });
    envoi = fetch("/cartes/synchro", { method: "POST", credentials: "same-origin",
                                       headers: { "Content-Type": "application/json" }, body: JSON.stringify({ revues: l }) })
      .then((r) => { if (!r.ok || r.redirected) throw new Error(r.status); return r.json(); })
      .then((res) => {
        // Seulement celles envoyées : une réponse donnée pendant l'envoi reste pour la prochaine fois
        const envoyees = new Set(l.map((x) => `${x.carte}:${x.le}`));
        modifier(CLE, (a) => a.filter((x) => !envoyees.has(`${x.carte}:${x.le}`)));
        return res;
      })
      .finally(() => { envoi = null; });
    return envoi;
  }

  async function telecharger(forcer) {
    const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (!sw || !CLE_TELECHARGE) return;
    // Rien de gardé (première fois, déconnexion, autre compte entre-temps) : tout de suite
    let rien = false;
    try { rien = !(await (await caches.open("claunote-pages")).match("/__claunote/manifeste")); } catch (e) {}
    if (!forcer && !rien && Date.now() - (lire(CLE_TELECHARGE, 0) || 0) < INTERVALLE) return;
    ecrire(CLE_TELECHARGE, Date.now());
    sw.postMessage({ synchroniser: true });
  }

  function dateCourte(iso) {
    const d = iso ? new Date(iso) : null;
    if (!d || isNaN(d)) return "";
    const jour = d.toDateString() === new Date().toDateString() ? "aujourd'hui"
      : "le " + d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
    return `${jour} à ${d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
  }

  function bandeau() {
    const b = document.createElement("div");
    b.className = "bandeau-hors-ligne";
    b.setAttribute("role", "status");
    const d = marque ? new Date(marque) : null;
    let quand = "";
    if (d && !isNaN(d)) {
      const heure = d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
      quand = d.toDateString() === new Date().toDateString() ? ` · version de ${heure}`
        : ` · version du ${d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" })} à ${heure}`;
    }
    b.innerHTML = `<span><strong>Hors ligne</strong>${quand}</span>`;
    const bouton = document.createElement("button");
    bouton.type = "button";
    bouton.textContent = "Réessayer";
    bouton.addEventListener("click", () => location.reload());
    b.appendChild(bouton);
    const main = document.querySelector("main");
    (main || document.body).prepend(b);
  }

  // /hors-ligne : ce que l'appareil garde, pour l'ouvrir quand même
  async function listeGardee(zone) {
    let m = null;
    try { const r = await (await caches.open("claunote-pages")).match("/__claunote/manifeste"); m = r && await r.json(); } catch (e) {}
    if (!m || !(m.pages || []).length) { zone.hidden = true; return; }
    const groupes = [["Révisions", (p) => ["fiche", "quiz", "examen", "plan", "cartes"].includes(p.genre)],
                     ["Campagnes", (p) => p.genre === "campagne"], ["Notes", (p) => p.genre === "note"]];
    const echapper = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    let html = `<p class="doux">Sur cet appareil, mis à jour ${echapper(dateCourte(new Date(m.le).toISOString()))} :</p>`;
    if (m.cartes) html += `<p><a class="bouton principal" href="/cartes/hors-ligne">Réviser les flashcards (${m.cartes})</a></p>`;
    for (const [titre, filtre] of groupes) {
      const l = m.pages.filter(filtre);
      if (!l.length) continue;
      html += `<h2>${titre} <span class="doux">${l.length}</span></h2><ul class="liste-gardee">` +
        l.map((p) => `<li><a href="${echapper(p.url)}">${echapper(p.titre || p.url)}</a></li>`).join("") + "</ul>";
    }
    zone.innerHTML = html;
    zone.hidden = false;
  }

  window.HorsLigne = { compte, attente, journal, ajouter, envoyer, telecharger, horsLigne: !!marque, dateCourte, pret };

  document.addEventListener("DOMContentLoaded", () => {
    const zone = document.getElementById("gardes");
    if (zone) listeGardee(zone);
    if (marque) {
      if (!document.getElementById("hl-etat")) bandeau();   // les flashcards ont leur propre bandeau
      window.addEventListener("online", () => location.reload());
      return;
    }
    if (!compte) return;
    // Sans attendre la page : réponses en attente d'abord (l'état des cartes gardées en dépend), puis téléchargement
    envoyer().then((res) => telecharger(res.appliquees > 0)).catch(() => {});
  });
  // De retour dans l'appli (réseau revenu entre-temps)
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || marque || !compte) return;
    envoyer().then((res) => telecharger(res.appliquees > 0)).catch(() => {});
  });
})();
