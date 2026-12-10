// Animations de Claunote (Anime.js réduit, embarqué dans static/vendor ; chargé par base.html sans bloquer la page) : rien que du mouvement, jamais d'attente en plus.
// Tout passe par transform/opacity (calculés par la carte graphique) et ne touche que ce qui est à l'écran.
// « Réduire les animations » (iPhone : Réglages › Accessibilité › Mouvement) coupe tout : la page s'affiche telle quelle.
(() => {
  const html = document.documentElement;
  const montrer = () => html.classList.remove("entree");
  const calme = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  const A = window.anime;
  // Utilisable depuis les pages (quiz, notes…) sans se soucier de savoir si les animations tournent
  const rien = () => {};
  window.Anim = { apparaitre: rien, toast: rien, quiz: rien, confettis: rien, secouer: rien, ecriture: rien, alerte: rien,
                 alerteFin: (el, fini) => fini() };
  // Bibliothèque absente ou d'une autre version (vieux fichier gardé en cache) : la page s'affiche sans animations
  const besoins = ["animate", "stagger", "spring", "splitText", "createDrawable", "createTimeline", "set", "random", "remove"];
  if (calme || !A || besoins.some((f) => typeof A[f] !== "function")) { montrer(); return; }
  const { animate, stagger, spring, splitText, createDrawable, createTimeline } = A;
  const utils = { set: A.set, random: A.random };
  const vigie = html.dataset.style === "vigie";

  const rebond = (bounce = 0.45, duration = 420) => spring({ bounce, duration });
  // Fin d'animation : on rend l'élément à sa feuille de style (un transform resté en ligne casserait
  // les position: fixed/sticky de ses enfants, ex. le bandeau « Annuler » des notes)
  // Un formulaire avec un champ name="style" (Réglages › Apparence) masque son vrai style : form.style est le champ.
  // L'erreur arrêtait le nettoyage des blocs suivants (transform restés en ligne)
  const styleDe = (el) => {
    const s = el && el.style;
    if (s && typeof s.removeProperty === "function") return s;
    const d = el instanceof HTMLElement && Object.getOwnPropertyDescriptor(HTMLElement.prototype, "style");
    return d && d.get ? d.get.call(el) : null;
  };
  const nettoyer = (els, props = ["opacity", "transform"]) => () =>
    [].concat(els).forEach((el) => { const s = styleDe(el); if (s) props.forEach((p) => s.removeProperty(p)); });
  const visible = (el, marge = 0) => {
    const r = el.getBoundingClientRect();
    return r.height > 0 && r.bottom > -marge && r.top < innerHeight + marge;
  };

  // ── 1. Arrivée sur une page : le contenu monte en cascade (seulement ce qui est à l'écran) ──
  const SELECTEUR_BLOCS = ":scope > *, :scope > .grille > *, :scope > ul.lignes > li, :scope > section > *";
  // Un formulaire avec un champ nommé « style » (Réglages → Apparence) masque el.style : Anime.js ne peut pas l'animer
  const ignorer = (el) => !(el.style instanceof CSSStyleDeclaration) || el.matches("script, style, template, [hidden], .grille, ul.lignes, section, .toast-collage, .toast-apercu");
  function entree() {
    const zone = document.getElementById("contenu");
    if (!zone || !html.classList.contains("entree")) { montrer(); return; }
    const blocs = [...zone.querySelectorAll(SELECTEUR_BLOCS)].filter((el) => !ignorer(el));
    // Les blocs sont dans l'ordre de la page : dès qu'un bloc est sous l'écran, les suivants le sont aussi
    // (on ne mesure donc pas les centaines d'articles d'Actualités)
    const ecran = [];
    let i = 0;
    for (; i < blocs.length && ecran.length < 16; i++) {
      const r = blocs[i].getBoundingClientRect();
      if (r.top >= innerHeight) break;
      if (r.height > 0 && r.bottom > 0) ecran.push(blocs[i]);
    }
    if (ecran.length) utils.set(ecran, { opacity: 0, translateY: 14 });
    montrer();
    // Le titre de la page, même rangé dans un en-tête (Notes, Actualités, Comptes, page cachée…)
    titre(zone.querySelector("h1"));
    if (ecran.length) {
      animate(ecran, { opacity: 1, translateY: 0, duration: 460, delay: stagger(32), ease: "outQuart",
                       onComplete: nettoyer(ecran) });
    }
    // Le reste attend que la première image soit affichée
    const suite = blocs.slice(i);
    if (suite.length) setTimeout(() => devoiler(suite), 120);
  }

  // ── 2. En descendant : cartes et lignes apparaissent quand elles arrivent à l'écran ──
  function devoiler(els) {
    if (!("IntersectionObserver" in window)) return;
    const loin = els.slice(0, 120).filter((el) => el.isConnected && !visible(el, 40));
    if (!loin.length) return;
    utils.set(loin, { opacity: 0, translateY: 18 });
    let lot = [], prevu = false;
    const obs = new IntersectionObserver((entrees) => {
      entrees.forEach((e) => { if (e.isIntersecting) { obs.unobserve(e.target); lot.push(e.target); } });
      if (lot.length && !prevu) {
        prevu = true;
        requestAnimationFrame(() => {
          const els2 = lot; lot = []; prevu = false;
          animate(els2, { opacity: 1, translateY: 0, duration: 420, delay: stagger(40), ease: "outQuart",
                          onComplete: nettoyer(els2) });
        });
      }
    }, { rootMargin: "0px 0px -6% 0px" });
    loin.forEach((el) => obs.observe(el));
    // Impression, recherche dans la page, saut à une ancre : tout redevient visible d'un coup
    const tout = () => { obs.disconnect(); nettoyer(loin)(); };
    window.addEventListener("beforeprint", tout, { once: true });
    window.addEventListener("hashchange", tout, { once: true });
  }

  // ── 3. Onglets : la pastille glisse de l'onglet quitté vers le nouveau, l'icône rebondit ──
  function glisser(nav, cle) {
    if (!nav || getComputedStyle(nav).display === "none") return;
    const actif = nav.querySelector(":scope > a.actif, :scope > details > summary.actif");
    const items = [...nav.querySelectorAll(":scope > a, :scope > details > summary")];
    let avant = null;
    try {
      avant = sessionStorage.getItem(cle);
      // Onglet touché sur la page d'avant : si la bulle n'a pas eu le temps de finir son glissement là-bas
      // (page arrivée vite), elle le refait ici depuis l'ancien onglet
      const clic = JSON.parse(sessionStorage.getItem(cle + "-clic") || "null");
      sessionStorage.removeItem(cle + "-clic");
      if (clic && actif && clic.vers === actif.id && Date.now() - clic.t < 600) avant = clic.de;
      sessionStorage.setItem(cle, actif ? actif.id : "");
    } catch (_) {}
    if (!actif) return;
    const icone = avant !== actif.id && actif.querySelector("svg");   // déjà animée au toucher de l'onglet
    if (icone) {
      animate(icone, { scale: [0.7, 1], translateY: [-3, 0], ease: rebond(0.6, 500), onComplete: nettoyer(icone) });
      dessiner(icone, 650);
    }
    const depart = avant && items.find((el) => el.id === avant);
    if (depart && depart !== actif) pastilleEntre(nav, depart, actif);
  }
  function pastilleEntre(nav, depart, actif) {
    nav.querySelectorAll(".pastille-onglet").forEach((x) => x.remove());
    const style = getComputedStyle(actif);
    const pastille = document.createElement("span");
    pastille.className = "pastille-onglet";
    pastille.style.borderRadius = style.borderRadius;
    const boite = (el) => [el.offsetLeft, el.offsetTop, el.offsetWidth, el.offsetHeight];
    const [x0, y0, l0, h0] = boite(depart), [x1, y1, l1, h1] = boite(actif);
    Object.assign(pastille.style, { left: x1 + "px", top: y1 + "px", width: l1 + "px", height: h1 + "px" });
    nav.classList.add("glisse");
    nav.prepend(pastille);
    animate(pastille, { translateX: [x0 - x1, 0], translateY: [y0 - y1, 0], scaleX: [l0 / l1, 1], scaleY: [h0 / h1, 1],
      ease: rebond(0.32, 520), onComplete: () => { nav.classList.remove("glisse"); pastille.remove(); } });
  }

  // ── 4. Boutons : enfoncés au toucher, ressort au relâcher ──
  const PRESSABLES = "button:not(:disabled), a.bouton, .bouton-icone, .icone-entete, .pastilles a, .feuille a, .feuille-haut a";
  let presse = null;
  document.addEventListener("pointerdown", (e) => {
    const el = e.target.closest && e.target.closest(PRESSABLES);
    if (!el || el.closest("nav.onglets > a, .notes-carte, .zone-photo")) return;
    presse = el;
    animate(el, { scale: 0.95, duration: 110, ease: "outQuad" });
  }, { passive: true });
  const relacher = () => {
    if (!presse) return;
    const el = presse; presse = null;
    animate(el, { scale: 1, ease: rebond(0.55, 380), onComplete: nettoyer(el, ["transform"]) });
  };
  ["pointerup", "pointercancel", "dragstart"].forEach((t) => document.addEventListener(t, relacher, { passive: true }));
  // Notes des flashcards : un petit saut (le formulaire part juste après)
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".notes-carte button");
    if (b) animate(b, { scale: [0.9, 1], ease: rebond(0.6, 300) });
    if (b) try { sessionStorage.setItem("claunote-cartes-en-cours", "1"); } catch (_) {}
  });

  // ── 5. Chargements : le bouton qui a lancé l'action respire tant que le serveur travaille ──
  const respirations = new WeakMap();
  const respirer = (el) => {
    if (!el || respirations.has(el)) return;
    respirations.set(el, animate(el, { opacity: [1, 0.55], duration: 650, alternate: true, loop: true, ease: "inOutSine" }));
  };
  const souffler = (el) => {
    const a = el && respirations.get(el);
    if (a) { a.pause(); respirations.delete(el); el.style.removeProperty("opacity"); }
  };
  const boutonDe = (elt) => !elt ? null : elt.matches("button, a.bouton") ? elt : elt.querySelector("button.principal, button[type=submit], button:not([type])");
  // Seulement pour une action de l'utilisateur (clic, envoi) : pas pour les rafraîchissements automatiques (hx-trigger every…)
  document.addEventListener("htmx:beforeRequest", (e) => {
    const ev = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
    if (e.defaultPrevented || !ev || !["click", "submit"].includes(ev.type)) return;
    respirer(ev.submitter || boutonDe(e.detail.elt));
  });
  document.addEventListener("htmx:afterRequest", (e) => {
    const ev = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
    souffler((ev && ev.submitter) || boutonDe(e.detail.elt));
  });
  // Formulaire classique : la page suivante arrive, le bouton respire en attendant
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented || e.target.hasAttribute("hx-post") || e.target.hasAttribute("hx-get")
        || e.target.hasAttribute("data-telechargement")) return;   // téléchargement : la page reste, rien n'attend
    const b = e.submitter || boutonDe(e.target);
    if (b && !b.closest(".notes-carte")) respirer(b);
  });

  // ── 6. Changement de page : pendant que la page suivante se prépare, un squelette qui s'écrit occupe l'écran ──
  // Actualités (la plus lente) : tout de suite, depuis n'importe quel lien ou filtre. Les autres onglets : seulement
  // si la page tarde (> 0,45 s) ; avant ça, le contenu s'efface juste doucement.
  let garde = null, minuteurSquelette = null;
  const ongletsChanges = [];
  const lente = (url) => url.pathname === "/actualites";
  function squelette(titreTexte, cartes) {
    const zone = document.getElementById("contenu");
    if (!zone || garde) return;
    garde = [...zone.childNodes];
    const h1 = document.createElement("h1");
    h1.className = "squelette-titre";
    h1.textContent = titreTexte || "";
    const blocs = [h1];
    for (let k = 0; k < cartes; k++) {
      const c = document.createElement("div");
      c.className = "carte ecriture";
      c.setAttribute("aria-hidden", "true");
      c.innerHTML = "<i></i><i></i><i></i>" + (k % 2 ? "<i></i>" : "");
      blocs.push(c);
    }
    zone.replaceChildren(...blocs);
    zone.setAttribute("aria-busy", "true");
    A.remove(zone);   // le fondu de départ s'arrête
    zone.style.removeProperty("opacity"); zone.style.removeProperty("transform");
    animate(blocs, { opacity: [0, 1], translateY: [10, 0], duration: 320, delay: stagger(50), ease: "outQuart" });
    blocs.slice(1).forEach((c, k) => setTimeout(() => ecriture(c), k * 120));
    // Filet : si la page suivante n'arrive pas (navigation annulée, hors ligne), le vrai contenu revient
    setTimeout(() => {
      if (!garde || !zone.isConnected) return;
      zone.replaceChildren(...garde); zone.removeAttribute("aria-busy"); garde = null;
    }, 20000);
  }
  // L'onglet touché devient actif tout de suite (la pastille y glisse), sans attendre la page suivante
  function choisirOnglet(a) {
    const nav = a.closest("nav.onglets, nav.haut");
    if (!nav || a.classList.contains("actif")) return;
    const cle = nav.matches(".onglets") ? "claunote-onglet-bas" : "claunote-onglet-haut";
    const avant = nav.querySelector(":scope > a.actif, :scope > details > summary.actif");
    if (avant) avant.classList.remove("actif");
    a.classList.add("actif");
    ongletsChanges.push([a, avant]);
    try {
      sessionStorage.setItem(cle, a.id);
      sessionStorage.setItem(cle + "-clic", JSON.stringify({ de: avant ? avant.id : "", vers: a.id, t: Date.now() }));
    } catch (_) {}
    if (avant) pastilleEntre(nav, avant, a);
    const icone = a.querySelector("svg");
    if (icone) { animate(icone, { scale: [0.7, 1], translateY: [-3, 0], ease: rebond(0.6, 500), onComplete: nettoyer(icone) }); dessiner(icone, 650); }
  }
  const nomDuLien = (a) => {
    const c = a.cloneNode(true);
    c.querySelectorAll(".badge, .compteur, small, svg, .onde-cadre").forEach((x) => x.remove());
    return c.textContent.trim();
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href^='/']");
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.button || a.target || a.hasAttribute("download")
        || a.hasAttribute("hx-get") || a.hasAttribute("hx-post")) return;
    if (a.pathname === location.pathname && a.search === location.search) return;
    // Après les autres écouteurs du clic : l'onglet Actualités touché sur Actualités remonte en haut (geste.js,
    // preventDefault) au lieu de changer de page ; le squelette restait alors 20 s à la place des articles
    setTimeout(() => { if (!e.defaultPrevented) partir(a); }, 0);
  });
  function partir(a) {
    if (lente(a)) { choisirOnglet(a); squelette("Actualités", 6); return; }
    // Lecture sans pub : la première fois, le site récupère l'article (quelques secondes) → squelette tout de suite
    if (/^\/actualites\/\d+\/lire$/.test(a.pathname)) { squelette((a.textContent || "").trim().slice(0, 90), 3); return; }
    if (!a.closest("nav.onglets, nav.haut, .feuille, .feuille-haut") || a.pathname === location.pathname) return;
    choisirOnglet(a);
    const zone = document.getElementById("contenu");
    if (zone) animate(zone, { opacity: 0.35, translateY: 6, duration: 180, ease: "outQuad" });
    clearTimeout(minuteurSquelette);
    minuteurSquelette = setTimeout(() => squelette(nomDuLien(a), 4), 450);
  }
  // Filtres et recherche d'Actualités (formulaires GET) : même squelette
  document.addEventListener("submit", (e) => {
    const f = e.target, verbe = (f.getAttribute("method") || "get").toLowerCase();
    if (e.defaultPrevented || f.hasAttribute("hx-get") || f.hasAttribute("hx-post")) return;
    try {
      const u = new URL(f.action, location.href);
      // « Tout marquer comme lu » revient aussi sur Actualités
      // Après coup : retiré de la page pendant l'événement, le formulaire ne partirait jamais (squelette sans fin)
      if ((verbe === "get" && lente(u)) || (verbe === "post" && u.pathname === "/actualites/tout-lu")) setTimeout(() => squelette("Actualités", 6), 0);
    } catch (_) {}
  });
  window.addEventListener("pageshow", (e) => {
    // Retour arrière (page gardée en mémoire) : on remet le vrai contenu
    clearTimeout(minuteurSquelette);
    const zone = document.getElementById("contenu");
    if (!e.persisted || !zone) return;
    if (garde) { zone.replaceChildren(...garde); zone.removeAttribute("aria-busy"); garde = null; }
    for (const [a, avant] of ongletsChanges.splice(0).reverse()) { a.classList.remove("actif"); if (avant) avant.classList.add("actif"); }
    animate(zone, { opacity: 1, translateY: 0, duration: 240, ease: "outQuad", onComplete: nettoyer(zone) });
  });

  // ── 7. Menus « Plus » : les entrées arrivent une à une ──
  document.addEventListener("toggle", (e) => {
    const d = e.target;
    if (!(d instanceof HTMLDetailsElement) || !d.open) return;
    if (d.matches("[data-menu]")) {
      const liens = d.querySelectorAll(".feuille > *, .feuille-haut > *");
      liens.forEach((l, i) => { const ic = l.querySelector("svg"); if (ic) dessiner(ic, 520, 60 + i * 30); });
      animate(liens, { opacity: [0, 1], translateY: [8, 0], duration: 260, delay: stagger(22), ease: "outQuart", onComplete: nettoyer([...liens]) });
      return;
    }
    // Détails repliés (explications, réponses, flashcards) : le contenu glisse en place
    const corps = [...d.children].filter((c) => c.tagName !== "SUMMARY");
    if (!corps.length || !d.closest("main")) return;
    animate(corps, { opacity: [0, 1], translateY: [-6, 0], duration: 280, delay: stagger(30), ease: "outQuart", onComplete: nettoyer(corps) });
    const carte = d.closest(".flashcard");
    if (carte) {
      animate(carte, { rotateX: [14, 0], scale: [0.97, 1], ease: rebond(0.4, 520), onComplete: nettoyer(carte) });
      const notes = document.querySelectorAll(".notes-carte button");
      animate(notes, { opacity: [0, 1], translateY: [12, 0], delay: stagger(45, { start: 80 }), ease: rebond(0.4, 420), onComplete: nettoyer([...notes]) });
    }
  }, true);

  // ── 8. Contenu ajouté (réponses du chat, listes chargées, messages) : il glisse en place ──
  // Un bloc qui se recharge tout seul (hx-trigger every…) et revient identique ne rejoue pas son animation
  const dejaVus = new Map();
  document.addEventListener("htmx:load", (e) => {
    const el = e.detail && e.detail.elt;
    if (!el || el === document.body || !el.isConnected || !(el instanceof HTMLElement)) return;
    el.querySelectorAll("figure.schema").forEach(schema);
    if (el.id) {
      const empreinte = el.className + "|" + el.textContent.length + "|" + el.textContent.slice(0, 200);
      const avant = dejaVus.get(el.id);
      dejaVus.set(el.id, empreinte);
      if (avant === empreinte || (avant && el.matches(".attente"))) return;
    }
    apparaitre(el);
  });
  document.addEventListener("htmx:afterSwap", (e) => {
    const t = e.detail && e.detail.target;
    if (t && t.id === "retour-scan" && t.textContent.trim()) {
      animate(t, { opacity: [0, 1], scale: [0.94, 1], ease: rebond(0.5, 460), onComplete: nettoyer(t) });
    }
  });
  function apparaitre(el) {
    if (!visible(el, 200)) return;
    // Réponse de l'IA dans le chat : les mots arrivent comme si elle écrivait (les 120 premiers)
    const texte = el.matches(".msg.reponse") && el.querySelector(".texte");
    if (texte && !texte.querySelector(".math, pre, table, figure")) {
      const decoupe = splitText(texte, { words: true });
      const mots = decoupe.words.slice(0, 120);
      animate(el, { opacity: [0, 1], translateY: [10, 0], duration: 300, ease: "outQuad", onComplete: nettoyer(el) });
      animate(mots, { opacity: [0, 1], translateY: ["0.3em", "0em"], duration: 260, delay: stagger(14), ease: "outQuad",
                      onComplete: () => decoupe.revert() });
      return;
    }
    animate(el, { opacity: [0, 1], translateY: [10, 0], scale: [0.98, 1], ease: rebond(0.3, 420), onComplete: nettoyer(el) });
  }

  // ── 9. Pastilles (compteurs rouges) : un « pop » quand un nombre apparaît ou change ──
  const vues = (() => { try { return JSON.parse(sessionStorage.getItem("claunote-pastilles") || "{}"); } catch (_) { return {}; } })();
  function pastilles(racine) {
    const els = [...racine.querySelectorAll(".maj[id]")].concat(racine.matches && racine.matches(".maj[id]") ? [racine] : []);
    const nouvelles = [];
    els.forEach((el) => {
      // Texte affiché (« 1,2k » à partir de 1000) et nombre exact (data-n, sinon le texte) : 1281 → 1282 ne bouge pas à l'écran
      const b = el.querySelector(".badge"), n = b ? b.textContent.trim() : "", ancien = vues[el.id];
      const exact = b ? (b.dataset.n ? Number(b.dataset.n) : parseInt(n, 10)) : NaN, ancienExact = vues[el.id + "#n"];
      // Le nombre change (3 → 4) : l'ancien chiffre monte et le nouveau arrive par-dessous, comme un compteur
      if (n && ancien && ancien !== n && visible(b)) defiler(b, ancien, n, ancienExact, exact);
      else if (n && ancien !== n && visible(b)) nouvelles.push(b);
      vues[el.id] = n; vues[el.id + "#n"] = exact;
    });
    try { sessionStorage.setItem("claunote-pastilles", JSON.stringify(vues)); } catch (_) {}
    if (nouvelles.length) animate(nouvelles, { scale: [0, 1], delay: stagger(60, { start: 250 }), ease: rebond(0.6, 500), onComplete: nettoyer(nouvelles) });
  }
  function defiler(b, ancien, n, ancienExact, exact) {
    // Sens du rouleau d'après les vrais nombres (« 1,2k » ne se compare pas avec parseInt)
    const monte = Number.isFinite(exact) && Number.isFinite(ancienExact) ? exact >= ancienExact
      : (parseInt(n, 10) || 0) >= (parseInt(ancien, 10) || 0);
    const rouleau = document.createElement("span"), a = document.createElement("span"), z = document.createElement("span");
    rouleau.className = "rouleau";
    a.textContent = ancien; z.textContent = n;
    rouleau.append(a, z);
    b.replaceChildren(rouleau);
    b.classList.add("roule");
    animate(a, { translateY: ["0%", monte ? "-110%" : "110%"], opacity: [1, 0], duration: 360, delay: 200, ease: "inOutQuad" });
    animate(z, { translateY: [monte ? "110%" : "-110%", "0%"], opacity: [0, 1], delay: 200, ease: rebond(0.5, 480),
                 onComplete: () => { if (b.firstChild === rouleau) b.textContent = n; b.classList.remove("roule"); } });
    animate(b, { scale: [1, 1.18, 1], duration: 520, delay: 200, ease: "outQuad", onComplete: nettoyer(b) });
  }
  document.addEventListener("claunote:maj", (e) => e.detail && pastilles(e.detail));

  // ── 10. Logo : il suit les créations IA (cercle → coche → papillon) avec du ressort ──
  function logo() {
    const l = document.getElementById("logo-anime");
    if (!l) return;
    let avant = l.dataset.etat || "";
    new MutationObserver(() => {
      const etat = l.dataset.etat || "";
      if (etat === avant) return;
      if (etat === "fini") animate(l, { scale: [0.82, 1.08, 1], duration: 520, ease: "outBack", onComplete: nettoyer(l) });
      else if (etat === "genere") animate(l, { scale: [1, 0.9, 1], duration: 380, ease: "outQuad", onComplete: nettoyer(l) });
      else if (avant) animate(l, { rotate: [0, -10, 8, -4, 0], scale: [0.9, 1], duration: 700, ease: "outQuad", onComplete: nettoyer(l) });
      avant = etat;
    }).observe(l, { attributes: true, attributeFilter: ["data-etat"] });
    // PC : le papillon bat des ailes au survol
    l.closest("a").addEventListener("mouseenter", () => {
      if (l.dataset.etat) return;
      const img = l.querySelector("img");
      img.style.transition = "none";
      animate(img, { scaleX: [1, 0.72, 1, 0.82, 1], duration: 620, ease: "inOutSine",
                     onComplete: () => { nettoyer(img, ["transform", "transition"])(); } });
    });
  }

  // ── 11. Titre de la page : les lettres montent une à une (style Vigie : elles se « décodent ») ──
  function titre(h1) {
    if (!h1 || !visible(h1) || h1.querySelector("input, textarea, [contenteditable]")) return;
    if (vigie) { decoder(h1); return; }
    if (h1.textContent.trim().length > 48 || h1.querySelector("svg, img, .math")) return;
    const decoupe = splitText(h1, { chars: true });
    animate(decoupe.chars, { opacity: [0, 1], translateY: ["0.5em", "0em"], rotate: [6, 0], delay: stagger(16), ease: rebond(0.45, 560),
                             onComplete: () => decoupe.revert() });
  }

  // Style Vigie : le texte se « décode » derrière un curseur ▌. Chaque morceau de texte est réécrit à sa place
  // (node.data, jamais innerHTML : un titre de note « <img onerror=…> » reste du texte), donc les titres avec une
  // icône, un lien, un compteur « (12) » ou un « ↗ » s'animent aussi. Formules et icônes ne bougent pas.
  const SIGNES = "abcdefghijklmnopqrstuvwxyz0123456789_#";
  function decoder(el, dureeMax = 900) {
    const marche = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => n.data.trim() && !n.parentElement.closest("svg, .math, script, style") ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT });
    const noeuds = [];
    while (marche.nextNode()) noeuds.push(marche.currentNode);
    const vrais = noeuds.map((n) => n.data);
    const total = vrais.reduce((t, v) => t + v.length, 0);
    if (!total) return;
    const lu = el.getAttribute("aria-label");
    if (lu === null) el.setAttribute("aria-label", el.textContent.trim());   // lecteur d'écran : le vrai titre
    // Au moins ~0,45 s (sinon « Notes » se décode pendant que la page apparaît encore), au plus ~0,9 s
    const pas = Math.min(Math.max(1000 / 45, 450 / total), dureeMax / total), debut = performance.now();
    const brouille = (c) => !/[\p{L}\p{N}]/u.test(c) ? c : SIGNES[(Math.random() * SIGNES.length) | 0];
    const image = (t) => {
      const devoile = Math.floor((t - debut) / pas);
      let i = 0;
      noeuds.forEach((n, k) => {
        const v = vrais[k];
        let sortie = "";
        for (let j = 0; j < v.length; j++, i++) {
          if (i < devoile) sortie += v[j];
          else if (i === devoile) sortie += "▌";
          else sortie += brouille(v[j]);
        }
        if (n.data !== sortie) n.data = sortie;
      });
      if (devoile < total) requestAnimationFrame(image);
      else { noeuds.forEach((n, k) => { n.data = vrais[k]; }); if (lu === null) el.removeAttribute("aria-label"); }
    };
    requestAnimationFrame(image);
  }

  // ── 12. Icônes au trait qui se dessinent (onglet actif, menu Plus) ──
  function dessiner(svg, duree = 600, delai = 0) {
    const traits = [...svg.querySelectorAll("path, circle, rect, line, polyline")].filter((t) => t.getAttribute("fill") !== "currentColor");
    if (!traits.length) return;
    animate(createDrawable(traits), { draw: ["0 0", "0 1"], duration: duree, delay: delai + 0, ease: "inOutQuad" });
  }

  // ── 13. Onde orange au toucher (boutons, onglets, cartes cliquables) ──
  const ONDES = "button:not(:disabled), a.bouton, nav.onglets > a, nav.onglets summary, a.carte, .feuille a, .feuille-haut a, .choix-q";
  document.addEventListener("pointerdown", (e) => {
    const el = e.target.closest && e.target.closest(ONDES);
    if (!el || e.button) return;
    const r = el.getBoundingClientRect();
    if (r.width > 900 || r.height > 400) return;   // grands blocs : pas d'onde
    const cadre = document.createElement("span"), onde = document.createElement("span");
    cadre.className = "onde-cadre"; onde.className = "onde";
    const taille = Math.hypot(r.width, r.height) * 2;
    Object.assign(onde.style, { width: taille + "px", height: taille + "px", left: e.clientX - r.left - taille / 2 + "px",
                                top: e.clientY - r.top - taille / 2 + "px" });
    if (getComputedStyle(el).position === "static") el.classList.add("porte-onde");
    cadre.append(onde); el.append(cadre);
    animate(onde, { scale: [0, 1], opacity: [0.35, 0], duration: 650, ease: "outQuad",
                    onComplete: () => { cadre.remove(); if (!el.querySelector(".onde-cadre")) el.classList.remove("porte-onde"); } });
  }, { passive: true });

  // ── 14. Cases cochées et choix : petit saut ; tâche faite : on la raye en douceur ──
  document.addEventListener("change", (e) => {
    const c = e.target;
    if (!(c instanceof HTMLInputElement) || !["checkbox", "radio"].includes(c.type)) return;
    const cible = c.closest(".choix-q, .modes label, .choix label") || c;
    animate(cible, { scale: [c.checked ? 0.92 : 1.04, 1], ease: rebond(0.6, 380), onComplete: nettoyer(cible, ["transform"]) });
  });

  // ── 15. Chiffres qui défilent jusqu'à leur valeur (Progression, scores) ──
  function compter(racine) {
    racine.querySelectorAll(".stat > strong, [data-compter]").forEach((el) => {
      const texte = [...el.childNodes].find((n) => n.nodeType === 3 && /\d/.test(n.nodeValue));
      const m = texte && texte.nodeValue.match(/^(\s*)(\d+)(.*)$/s);
      if (!m || !visible(el) || +m[2] < 2) return;
      const fin = +m[2], v = { n: 0 };
      texte.nodeValue = m[1] + "0" + m[3];
      animate(v, { n: fin, duration: Math.min(1100, 300 + fin * 12), delay: 150, ease: "outExpo",
                   onUpdate: () => { texte.nodeValue = m[1] + Math.round(v.n) + m[3]; } });
    });
  }

  // ── 16. L'IA prépare un document : un brouillon s'écrit ligne par ligne en attendant ──
  function ecriture(zone) {
    if (!zone || zone.dataset.anime) return;
    zone.dataset.anime = "1";
    const lignes = [...zone.querySelectorAll("i")];
    const tl = createTimeline({ loop: true, loopDelay: 500 });
    tl.add(lignes, { scaleX: [0, 1], opacity: [0.2, 1], duration: 520, delay: stagger(240), ease: "inOutQuad" })
      .add(lignes, { opacity: [1, 0], duration: 400, delay: stagger(40), ease: "inQuad" }, "+=900");
    document.addEventListener("visibilitychange", () => (document.hidden || !zone.isConnected ? tl.pause() : tl.play()));
  }

  // ── 17. Le papillon s'envole à l'ouverture de l'appli (une fois par session) ──
  function envol() {
    const l = document.getElementById("logo-anime");
    try { if (!l || l.dataset.etat || sessionStorage.getItem("claunote-envol")) return; sessionStorage.setItem("claunote-envol", "1"); } catch (_) { return; }
    const img = l.querySelector("img");
    img.style.transition = "none";
    animate(img, { translateY: [10, -3, 0], rotate: [-18, 6, 0], scale: [0.4, 1.1, 1], scaleX: [1, 0.7, 1, 0.8, 1], duration: 1000,
                   ease: "outQuad", onComplete: nettoyer(img, ["transform", "transition"]) });
  }

  // Une seule fois, quand l'élément arrive à l'écran (tout de suite s'il y est déjà)
  function quandVisible(el, faire) {
    if (visible(el) || !("IntersectionObserver" in window)) { faire(); return; }
    const obs = new IntersectionObserver((entrees) => {
      if (entrees.some((e) => e.isIntersecting)) { obs.disconnect(); faire(); }
    }, { rootMargin: "0px 0px -8% 0px" });
    obs.observe(el);
  }

  // ── 18. Progression : les barres poussent, les jauges se remplissent, les courbes se tracent ──
  function progression(racine) {
    racine.querySelectorAll(".histo").forEach((h) => {
      const barres = [...h.querySelectorAll(".histo-jour > span")];
      if (!barres.length) return;
      barres.forEach((b) => { b.style.transformOrigin = "50% 100%"; b.style.transform = "scaleY(0)"; });
      quandVisible(h, () => animate(barres, { scaleY: [0, 1], delay: stagger(Math.min(22, 700 / barres.length)), ease: rebond(0.3, 650),
                                              onComplete: nettoyer(barres, ["transform", "transform-origin"]) }));
    });
    const jauges = [...racine.querySelectorAll(".mini-barre > span")];
    jauges.forEach((j) => { j.style.transformOrigin = "0 50%"; j.style.transform = "scaleX(0)"; });
    jauges.forEach((j, i) => quandVisible(j, () => animate(j, { scaleX: [0, 1], duration: 800, delay: 120 + (i % 12) * 50, ease: "outExpo",
                                                               onComplete: nettoyer(j, ["transform", "transform-origin"]) })));
    racine.querySelectorAll("svg.courbe").forEach((svg, i) => {
      const ligne = svg.querySelector("polyline"), points = [...svg.querySelectorAll("circle")];
      if (!ligne) return;
      const garde = [ligne.getAttribute("pathLength"), ligne.getAttribute("stroke-dasharray"), ligne.getAttribute("stroke-dashoffset")];
      const trait = createDrawable(ligne, 0, 0);
      points.forEach((c) => { c.style.transformBox = "fill-box"; c.style.transformOrigin = "center"; c.style.transform = "scale(0)"; });
      quandVisible(svg, () => {
        animate(trait, { draw: ["0 0", "0 1"], duration: 900, delay: 100 + (i % 12) * 60, ease: "inOutQuad",
                         onComplete: () => rendreTrait(ligne, garde) });
        animate(points, { scale: [0, 1], delay: stagger(900 / Math.max(1, points.length), { start: 100 + (i % 12) * 60 }), ease: rebond(0.6, 420),
                          onComplete: nettoyer(points, ["transform", "transform-box", "transform-origin"]) });
      });
    });
  }
  // Un trait dessiné retrouve ses pointillés d'origine (createDrawable les remplace)
  function rendreTrait(el, [longueur, tirets, decalage]) {
    [["pathLength", longueur], ["stroke-dasharray", tirets], ["stroke-dashoffset", decalage]].forEach(([nom, v]) =>
      v === null ? el.removeAttribute(nom) : el.setAttribute(nom, v));
    el.style.removeProperty("stroke-linecap");
  }

  // ── 19. Schémas de l'IA : les boîtes se tracent une à une, puis les flèches ; « ▶ Rejouer » ──
  const FORMES = "path, polygon, polyline, rect, ellipse, circle, line";
  function schema(fig) {
    const svg = fig.querySelector(":scope > svg");
    if (!svg || fig.dataset.anime) return;
    fig.dataset.anime = "1";
    let en_cours = null;
    const jouer = () => {
      if (en_cours) en_cours();
      // Graphviz range ses dessins dans g.cluster / g.node / g.edge ; un SVG écrit à la main : forme par forme
      const groupes = (sel) => [...svg.querySelectorAll(sel)];
      let etapes = [...groupes("g.cluster"), ...groupes("g.node")];
      let fleches = groupes("g.edge");
      if (!etapes.length && !fleches.length) {
        etapes = [...svg.querySelectorAll(FORMES)].filter((f) => !f.closest("defs, marker, clipPath")).slice(0, 80);
        const r = svg.viewBox.baseVal;
        etapes = etapes.filter((f) => { try { const b = f.getBBox(); return !(r && b.width >= r.width * 0.98 && b.height >= r.height * 0.98); } catch (_) { return true; } });
      }
      const tous = [...etapes, ...fleches];
      const formesDe = (g) => (g.matches(FORMES) ? [g] : [...g.querySelectorAll(FORMES)]);
      const textesDe = (g) => (g.matches(FORMES) ? [] : [...g.querySelectorAll("text")]);
      const gardes = new Map();
      tous.forEach((g) => formesDe(g).forEach((f) => gardes.set(f, [f.getAttribute("pathLength"), f.getAttribute("stroke-dasharray"), f.getAttribute("stroke-dashoffset")])));
      const textesLibres = etapes.length && !etapes[0].matches("g") ? [...svg.querySelectorAll("text")] : [];
      const fin = () => {
        gardes.forEach((g, f) => { rendreTrait(f, g); f.style.removeProperty("fill-opacity"); });
        [...svg.querySelectorAll("text")].forEach((t) => t.style.removeProperty("opacity"));
        en_cours = null;
      };
      // État de départ : tout est effacé
      gardes.forEach((_, f) => { f.style.fillOpacity = 0; });
      svg.querySelectorAll("text").forEach((t) => { t.style.opacity = 0; });
      const pas = Math.min(260, 1500 / Math.max(1, etapes.length)), pasF = Math.min(200, 1100 / Math.max(1, fleches.length));
      const tl = createTimeline({ onComplete: fin });
      etapes.forEach((g, i) => {
        const formes = formesDe(g), t = i * pas;
        if (formes.length) {
          tl.add(createDrawable(formes, 0, 0), { draw: ["0 0", "0 1"], duration: 500, ease: "inOutQuad" }, t)
            .add(formes, { fillOpacity: [0, 1], duration: 300, ease: "outQuad" }, t + 300);
        }
        const textes = textesDe(g);
        if (textes.length) tl.add(textes, { opacity: [0, 1], translateY: [4, 0], duration: 300, ease: "outQuad" }, t + 320);
      });
      const debutF = etapes.length * pas + 250;
      fleches.forEach((g, i) => {
        const t = debutF + i * pasF;
        const traits = [...g.querySelectorAll("path, line, polyline")], pointes = [...g.querySelectorAll("polygon, ellipse")];
        if (traits.length) tl.add(createDrawable(traits, 0, 0), { draw: ["0 0", "0 1"], duration: 420, ease: "inOutSine" }, t);
        if (pointes.length) tl.add(pointes, { fillOpacity: [0, 1], duration: 160 }, t + 380)
                              .add(createDrawable(pointes, 0, 0), { draw: ["0 0", "0 1"], duration: 160 }, t + 380);
        const textes = textesDe(g);
        if (textes.length) tl.add(textes, { opacity: [0, 1], duration: 260 }, t + 300);
      });
      if (textesLibres.length) tl.add(textesLibres, { opacity: [0, 1], duration: 400, delay: stagger(40) }, Math.max(300, debutF - 200));
      en_cours = () => { tl.pause(); fin(); };
    };
    const bouton = document.createElement("button");
    bouton.type = "button";
    bouton.className = "rejouer-schema";
    bouton.innerHTML = "▶ Rejouer";
    bouton.title = "Redessiner le schéma";
    bouton.addEventListener("click", jouer);
    fig.classList.add("avec-rejouer");
    fig.append(bouton);
    if (visible(fig)) jouer();
    else { svg.style.opacity = 0; quandVisible(fig, () => { svg.style.removeProperty("opacity"); jouer(); }); }
  }

  // ── 20. Le papillon de Claunote : cocon pendant une création IA, vol vers ce qui t'attend ──
  const peutVoler = typeof A.createMotionPath === "function" && typeof A.morphTo === "function";
  function cocon() {
    const l = document.getElementById("logo-anime");
    const forme = l && l.querySelector(".cocon .c-corps"), autre = l && l.querySelector(".cocon .c-autre");
    if (!forme || !autre || !peutVoler) return;
    l.classList.add("avec-cocon");
    const base = forme.getAttribute("d");
    let balance = null;
    const suivre = () => {
      if (l.dataset.etat === "genere" && !balance) {
        balance = [
          animate(forme, { d: A.morphTo(autre, 1), duration: 900, loop: true, alternate: true, ease: "inOutSine" }),
          animate(l.querySelector(".cocon"), { rotate: [-9, 9], duration: 1300, loop: true, alternate: true, ease: "inOutSine" }),
        ];
      } else if (l.dataset.etat !== "genere" && balance) {
        balance.forEach((a) => a.pause());
        balance = null;
        forme.setAttribute("d", base);
        l.querySelector(".cocon").style.removeProperty("transform");
      }
    };
    new MutationObserver(suivre).observe(l, { attributes: true, attributeFilter: ["data-etat"] });
    suivre();
  }
  // Onglet visible à l'écran (barre du bas sur téléphone, barre du haut sur PC)
  const ongletVers = (href) => [...document.querySelectorAll(`nav.onglets a[href="${href}"], nav.haut a[href="${href}"]`)]
    .find((a) => { const r = a.getBoundingClientRect(); return r.width > 0 && r.top >= 0 && r.bottom <= innerHeight; });
  function voler(cible, texte) {
    const l = document.getElementById("logo-anime");
    if (!peutVoler || !l || !cible || document.hidden) return;
    const a = l.getBoundingClientRect(), b = cible.getBoundingClientRect();
    if (!a.width || !b.width) return;
    const x0 = a.left + a.width / 2, y0 = a.top + a.height / 2, x1 = b.left + b.width / 2, y1 = b.top + Math.min(b.height / 2, 18);
    // Une courbe qui monte un peu avant de piquer sur l'onglet, avec une boucle au milieu
    const mx = (x0 + x1) / 2, my = (y0 + y1) / 2, ecart = Math.max(60, Math.abs(x1 - x0) * 0.25);
    const d = `M${x0},${y0} C${x0 + ecart},${y0 - 40} ${mx - ecart},${my - ecart} ${mx},${my} S${x1 + ecart * 0.6},${y1 - ecart} ${x1},${y1}`;
    const ns = "http://www.w3.org/2000/svg";
    const toile = document.createElementNS(ns, "svg");
    toile.setAttribute("class", "toile-vol");
    toile.setAttribute("aria-hidden", "true");
    const chemin = document.createElementNS(ns, "path");
    chemin.setAttribute("d", d);
    toile.append(chemin);
    const p = document.createElement("div");
    p.className = "papillon-vol";
    p.setAttribute("aria-hidden", "true");
    const image = document.createElement("img");
    image.src = l.querySelector("img").getAttribute("src");
    image.alt = "";
    p.append(image);
    document.body.append(toile, p);
    const ailes = animate(p.querySelector("img"), { scaleX: [1, 0.3], duration: 140, loop: true, alternate: true, ease: "inOutSine" });
    const trajet = A.createMotionPath(chemin);
    const trainee = createDrawable(chemin, 0, 0);
    animate(trainee, { draw: ["0 0", "0 1", "1 1"], duration: 1700, ease: "inOutSine" });
    animate(p, { translateX: trajet.translateX, translateY: trajet.translateY, scale: [0.6, 1.25, 1], duration: 1500, ease: "inOutSine",
      onComplete: () => {
        ailes.pause();
        const bulle = document.createElement("div");
        bulle.className = "bulle-papillon";
        bulle.textContent = texte;
        document.body.append(bulle);
        const w = bulle.offsetWidth;
        bulle.style.left = Math.min(innerWidth - w - 8, Math.max(8, x1 - w / 2)) + "px";
        bulle.style.top = (y1 > innerHeight / 2 ? y1 - 54 : y1 + 30) + "px";
        animate(bulle, { opacity: [0, 1], scale: [0.6, 1], ease: rebond(0.55, 420) });
        animate(cible, { scale: [1, 1.18, 1], duration: 520, ease: "outBack", onComplete: nettoyer(cible) });
        animate(p, { scale: [1, 0], opacity: [1, 0], delay: 700, duration: 300, ease: "inQuad", onComplete: () => { p.remove(); toile.remove(); } });
        setTimeout(() => animate(bulle, { opacity: 0, translateY: -8, duration: 300, onComplete: () => bulle.remove() }), 2200);
      } });
  }
  function mascotte() {
    const l = document.getElementById("logo-anime");
    if (!l || !peutVoler) return;
    // Une création IA vient de finir : le papillon file vers Réviser
    let avant = l.dataset.etat || "";
    new MutationObserver(() => {
      const etat = l.dataset.etat || "";
      if (etat === "fini" && avant === "genere") setTimeout(() => voler(ongletVers("/reviser"), "C'est prêt !"), 650);
      avant = etat;
    }).observe(l, { attributes: true, attributeFilter: ["data-etat"] });
    // Un contrôle approche : une fois par session, il montre l'Agenda
    const agenda = ongletVers("/agenda");
    if (!agenda || !agenda.querySelector(".badge") || location.pathname.startsWith("/agenda")) return;
    try { if (sessionStorage.getItem("claunote-vol-agenda")) return; sessionStorage.setItem("claunote-vol-agenda", "1"); } catch (_) { return; }
    const n = +agenda.querySelector(".badge").textContent || 1;
    setTimeout(() => voler(agenda, n > 1 ? `${n} contrôles bientôt` : "Contrôle bientôt"), 1600);
  }

  // ── Outils pour les pages ──
  const ORANGES = ["#d97757", "#e08a6d", "#f0a487", "#f2c14e", "#b5583a", "#fbeee8"];
  function confettis(depuis, nombre = 28) {
    const r = depuis.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (let i = 0; i < nombre; i++) {
      const s = document.createElement("i");
      s.className = "confetti";
      s.style.cssText = `left:${x}px;top:${y}px;background:${ORANGES[i % ORANGES.length]};` + (i % 3 ? "" : "border-radius:50%;");
      document.body.append(s);
      const dx = utils.random(-170, 170), haut = utils.random(-60, -200);
      animate(s, {
        translateX: [0, dx * 0.7, dx], translateY: [0, haut, haut + utils.random(160, 280)],
        rotate: [0, utils.random(-400, 400)], scale: [utils.random(7, 12) / 10, 0.5], opacity: [1, 1, 0],
        duration: utils.random(1000, 1500), delay: i * 8, ease: "outQuad", onComplete: () => s.remove(),
      });
    }
  }
  const secouer = (el) => animate(el, { translateX: [0, -9, 8, -6, 4, -2, 0], duration: 460, ease: "inOutSine", onComplete: nettoyer(el) });
  // Alerte urgente (pop-up de base.html) : le voile se pose, la carte surgit avec un ressort en se redressant,
  // le « ! » gonfle puis tremble comme une sonnette, les lignes arrivent l'une après l'autre
  function alerte(pop) {
    const fond = pop.querySelector(".pop-alerte-fond"), carte = pop.querySelector(".pop-alerte-carte");
    const signe = pop.querySelector(".pop-alerte-signe b");
    const lignes = [...carte.children].filter((e) => !e.matches(".pop-alerte-signe, .pop-alerte-fermer, .pop-alerte-temps"));
    animate(fond, { opacity: [0, 1], duration: 320, ease: "outQuad", onComplete: nettoyer(fond) });
    animate(carte, { opacity: [0, 1], scale: [0.55, 1], translateY: [50, 0], rotate: [-7, 0], ease: rebond(0.5, 700), onComplete: nettoyer(carte) });
    animate(signe, { scale: [0, 1.3, 1], duration: 620, delay: 160, ease: "outBack", onComplete: nettoyer(signe) });
    setTimeout(() => pop.isConnected && animate(signe, { rotate: [0, -16, 14, -10, 7, -3, 0], duration: 700, ease: "inOutSine", onComplete: nettoyer(signe) }), 780);
    animate(lignes, { opacity: [0, 1], translateY: [14, 0], delay: stagger(70, { start: 260 }), duration: 420, ease: "outCubic", onComplete: nettoyer(lignes) });
  }
  function alerteFin(pop, fini) {
    const fond = pop.querySelector(".pop-alerte-fond"), carte = pop.querySelector(".pop-alerte-carte");
    animate(fond, { opacity: 0, duration: 260, ease: "inQuad" });
    animate(carte, { opacity: 0, scale: 0.86, translateY: -24, duration: 260, ease: "inQuad", onComplete: fini });
  }
  window.Anim = {
    apparaitre,
    alerte,
    alerteFin,
    confettis,
    ecriture,
    secouer,
    // Petit message en bas d'écran (ex. « Annuler le collage ») : il monte avec un ressort
    // base : le transform que la feuille de style donne déjà au message (ex. son centrage « translateX(-50%) »)
    toast: (el, base = "") => { if (base) el.style.transform = base; animate(el, { opacity: [0, 1], translateY: [24, 0], ease: rebond(0.45, 460), onComplete: nettoyer(el, ["opacity"]) }); },
    // Quiz corrigé : bonnes réponses qui sautent, ratées qui tremblent, score qui défile, confettis si 100 %
    quiz(questions, resultat, bonnes, total) {
      questions.forEach((q, i) => {
        const bon = q.querySelector("label.bonne");
        if (q.classList.contains("ratee")) setTimeout(() => visible(q) && secouer(q), 120 + i * 60);
        if (bon) animate(bon, { scale: [1, 1.04, 1], duration: 420, delay: 80 + i * 60, ease: "outQuad", onComplete: nettoyer(bon) });
      });
      const score = resultat.querySelector(".score");
      animate(resultat, { opacity: [0, 1], scale: [0.9, 1], ease: rebond(0.5, 520), onComplete: nettoyer(resultat) });
      if (score) {
        const compte = { n: 0 };
        animate(compte, { n: bonnes, duration: Math.min(900, 120 + bonnes * 90), ease: "outQuad", modifier: Math.round,
                          onUpdate: () => { score.textContent = `${Math.round(compte.n)}/${total}`; } });
        if (bonnes === total && total) setTimeout(() => confettis(score), 450);
      }
    },
  };

  // Départ : dès que la page est lue (le script est en defer, donc avant DOMContentLoaded)
  const depart = () => {
    try { lancer(); } catch (e) { montrer(); console.error("animations :", e); }   // une erreur ne cache jamais la page
  };
  const lancer = () => {
    entree();
    glisser(document.querySelector("nav.onglets"), "claunote-onglet-bas");
    glisser(document.querySelector("nav.haut"), "claunote-onglet-haut");
    pastilles(document);
    compter(document);
    logo();
    envol();
    document.querySelectorAll(".ecriture").forEach(ecriture);
    progression(document);
    document.querySelectorAll("figure.schema").forEach(schema);
    cocon();
    mascotte();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", depart, { once: true });
  else depart();
})();
