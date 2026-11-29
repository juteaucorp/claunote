// Animations de Claunote (Anime.js, embarqué dans static/vendor) : rien que du mouvement, jamais d'attente en plus.
// Tout passe par transform/opacity (calculés par la carte graphique) et ne touche que ce qui est à l'écran.
// « Réduire les animations » (iPhone : Réglages › Accessibilité › Mouvement) coupe tout : la page s'affiche telle quelle.
(() => {
  const html = document.documentElement;
  const montrer = () => html.classList.remove("entree");
  const calme = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  const A = window.anime;
  // Utilisable depuis les pages (quiz, notes…) sans se soucier de savoir si les animations tournent
  const rien = () => {};
  window.Anim = { apparaitre: rien, toast: rien, quiz: rien, confettis: rien, secouer: rien };
  if (calme || !A) { montrer(); return; }
  const { animate, stagger, spring, utils } = A;

  const rebond = (bounce = 0.45, duration = 420) => spring({ bounce, duration });
  // Fin d'animation : on rend l'élément à sa feuille de style (un transform resté en ligne casserait
  // les position: fixed/sticky de ses enfants, ex. le bandeau « Annuler » des notes)
  const nettoyer = (els, props = ["opacity", "transform"]) => () =>
    [].concat(els).forEach((el) => props.forEach((p) => el.style.removeProperty(p)));
  const visible = (el, marge = 0) => {
    const r = el.getBoundingClientRect();
    return r.height > 0 && r.bottom > -marge && r.top < innerHeight + marge;
  };

  // ── 1. Arrivée sur une page : le contenu monte en cascade (seulement ce qui est à l'écran) ──
  const SELECTEUR_BLOCS = ":scope > *, :scope > .grille > *, :scope > ul.lignes > li, :scope > section > *";
  const ignorer = (el) => el.matches("script, style, template, [hidden], .grille, ul.lignes, section, .toast-collage, .toast-apercu");
  function entree() {
    const zone = document.getElementById("contenu");
    if (!zone || !html.classList.contains("entree")) { montrer(); return; }
    const blocs = [...zone.querySelectorAll(SELECTEUR_BLOCS)].filter((el) => !ignorer(el));
    const ecran = blocs.filter((el) => visible(el)).slice(0, 16);
    if (ecran.length) utils.set(ecran, { opacity: 0, translateY: 14 });
    montrer();
    if (ecran.length) {
      animate(ecran, { opacity: 1, translateY: 0, duration: 460, delay: stagger(32), ease: "outQuart",
                       onComplete: nettoyer(ecran) });
    }
    devoiler(blocs.filter((el) => !ecran.includes(el)));
  }

  // ── 2. En descendant : cartes et lignes apparaissent quand elles arrivent à l'écran ──
  function devoiler(els) {
    if (!("IntersectionObserver" in window)) return;
    const loin = els.filter((el) => !visible(el, 40)).slice(0, 120);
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
    try { avant = sessionStorage.getItem(cle); sessionStorage.setItem(cle, actif ? actif.id : ""); } catch (_) {}
    if (!actif) return;
    const icone = actif.querySelector("svg");
    if (icone) animate(icone, { scale: [0.7, 1], translateY: [-3, 0], ease: rebond(0.6, 500), onComplete: nettoyer(icone) });
    const depart = avant && items.find((el) => el.id === avant);
    if (!depart || depart === actif) return;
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
    if (e.defaultPrevented || e.target.hasAttribute("hx-post") || e.target.hasAttribute("hx-get")) return;
    const b = e.submitter || boutonDe(e.target);
    if (b && !b.closest(".notes-carte")) respirer(b);
  });

  // ── 6. Changement de page par les onglets : le contenu s'efface doucement pendant le chargement ──
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("nav.onglets a[href^='/'], nav.haut a[href^='/'], .feuille a[href^='/'], .feuille-haut a[href^='/']");
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.button || a.target || a.hasAttribute("download")) return;
    if (a.pathname === location.pathname) return;
    const zone = document.getElementById("contenu");
    if (zone) animate(zone, { opacity: 0.35, translateY: 6, duration: 180, ease: "outQuad" });
  });
  window.addEventListener("pageshow", (e) => {
    // Retour arrière (page gardée en mémoire) : le contenu réapparaît
    const zone = document.getElementById("contenu");
    if (e.persisted && zone) animate(zone, { opacity: 1, translateY: 0, duration: 240, ease: "outQuad", onComplete: nettoyer(zone) });
  });

  // ── 7. Menus « Plus » : les entrées arrivent une à une ──
  document.addEventListener("toggle", (e) => {
    const d = e.target;
    if (!(d instanceof HTMLDetailsElement) || !d.open) return;
    if (d.matches("[data-menu]")) {
      const liens = d.querySelectorAll(".feuille > *, .feuille-haut > *");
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
  document.addEventListener("htmx:load", (e) => {
    const el = e.detail && e.detail.elt;
    if (!el || el === document.body || !el.isConnected || !(el instanceof HTMLElement)) return;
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
    animate(el, { opacity: [0, 1], translateY: [10, 0], scale: [0.98, 1], ease: rebond(0.3, 420), onComplete: nettoyer(el) });
  }

  // ── 9. Pastilles (compteurs rouges) : un « pop » quand un nombre apparaît ou change ──
  const vues = (() => { try { return JSON.parse(sessionStorage.getItem("claunote-pastilles") || "{}"); } catch (_) { return {}; } })();
  function pastilles(racine) {
    const els = [...racine.querySelectorAll(".maj[id]")].concat(racine.matches && racine.matches(".maj[id]") ? [racine] : []);
    const nouvelles = [];
    els.forEach((el) => {
      const b = el.querySelector(".badge"), n = b ? b.textContent.trim() : "";
      if (n && vues[el.id] !== n && visible(b)) nouvelles.push(b);
      vues[el.id] = n;
    });
    try { sessionStorage.setItem("claunote-pastilles", JSON.stringify(vues)); } catch (_) {}
    if (nouvelles.length) animate(nouvelles, { scale: [0, 1], delay: stagger(60, { start: 250 }), ease: rebond(0.6, 500), onComplete: nettoyer(nouvelles) });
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
  window.Anim = {
    apparaitre,
    confettis,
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
    entree();
    glisser(document.querySelector("nav.onglets"), "claunote-onglet-bas");
    glisser(document.querySelector("nav.haut"), "claunote-onglet-haut");
    pastilles(document);
    logo();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", depart, { once: true });
  else depart();
})();
