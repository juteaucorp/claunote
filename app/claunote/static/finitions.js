// Finitions de Claunote : les micro-animations discrètes qu'on ne remarque pas, mais qui font « appli soignée ».
// Complète static/animations.js (même Anime.js réduit). Même règles : transform/opacity seulement, rien hors écran,
// aucune attente en plus, et « Réduire les animations » coupe tout (les effets restent alors ceux de la feuille de style).
(() => {
  const html = document.documentElement;
  const A = window.anime;
  const calme = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (calme || !A || ["animate", "spring", "remove"].some((f) => typeof A[f] !== "function")) return;
  const { animate, spring } = A;
  // Souris (PC) : survols ; doigt (téléphone) : rien de tout ça, pas de survol collant
  const souris = matchMedia("(hover: hover) and (pointer: fine)").matches;
  const rebond = (bounce = 0.45, duration = 420) => spring({ bounce, duration });
  const nettoyer = (els, props = ["opacity", "transform"]) => () =>
    [].concat(els).forEach((el) => el.style instanceof CSSStyleDeclaration && props.forEach((p) => el.style.removeProperty(p)));
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    return r.height > 0 && r.bottom > 0 && r.top < innerHeight;
  };

  // ── 1. Fine barre de chargement sous l'en-tête pendant qu'une page ou une action se prépare ──
  const barre = document.createElement("div");
  barre.className = "barre-chargement";
  barre.setAttribute("aria-hidden", "true");
  let enCours = 0, attente = null;
  let filet = null;
  function charger(delai = 120) {
    enCours++;
    clearTimeout(filet);
    filet = setTimeout(charge, 15000);   // navigation annulée par un autre script : la barre ne reste pas
    if (enCours > 1) return;
    clearTimeout(attente);
    // Une page qui arrive tout de suite n'affiche rien : la barre ne sert que quand on attend vraiment
    attente = setTimeout(() => {
      if (!enCours) return;
      if (!barre.isConnected) document.body.append(barre);
      A.remove(barre);
      barre.style.opacity = "1";
      animate(barre, { scaleX: [0, 0.35, 0.62, 0.8, 0.9], duration: 9000, ease: "outQuart" });
    }, delai);
  }
  function charge() {
    if (!enCours) return;
    enCours = 0;
    clearTimeout(attente);
    if (!barre.isConnected) return;
    A.remove(barre);
    animate(barre, { scaleX: 1, duration: 180, ease: "outQuad",
      onComplete: () => animate(barre, { opacity: 0, duration: 260, ease: "outQuad", onComplete: () => barre.remove() }) });
  }
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.button || a.target || a.hasAttribute("download")
        || a.hasAttribute("hx-get") || a.hasAttribute("hx-post") || a.origin !== location.origin) return;
    if (a.pathname === location.pathname && a.search === location.search) return;   // ancre de la même page
    charger();
  });
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (e.defaultPrevented || f.hasAttribute("hx-post") || f.hasAttribute("hx-get") || f.target) return;
    if (f.hasAttribute("data-telechargement")) {   // un fichier arrive, la page reste : pas de barre, mot de passe effacé
      setTimeout(() => f.querySelectorAll("input[type=password]").forEach((i) => { i.value = ""; }), 0);
      return;
    }
    charger();
  });
  const suivies = new WeakSet();
  // HTMX : seulement une action de l'utilisateur (pas les rafraîchissements automatiques), et seulement si elle tarde
  document.addEventListener("htmx:beforeRequest", (e) => {
    const ev = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
    if (!e.defaultPrevented && ev && ["click", "submit"].includes(ev.type) && e.detail.xhr) { suivies.add(e.detail.xhr); charger(300); }
  });
  // Seulement la fin d'une requête suivie : un rafraîchissement automatique qui finit ne coupe pas la barre d'un clic
  document.addEventListener("htmx:afterRequest", (e) => { if (e.detail.xhr && suivies.delete(e.detail.xhr)) charge(); });
  // Retour arrière (page gardée en mémoire), téléchargement, navigation annulée : la barre s'en va
  window.addEventListener("pageshow", charge);
  document.addEventListener("visibilitychange", () => { if (document.hidden) setTimeout(charge, 4000); });

  // ── 2. Barre du haut (PC) : un reflet suit la souris d'un onglet à l'autre ──
  function survolOnglets(nav) {
    if (!nav || !souris) return;
    const reflet = document.createElement("span");
    reflet.className = "survol-onglet";
    reflet.setAttribute("aria-hidden", "true");
    nav.prepend(reflet);
    nav.classList.add("avec-survol");
    let la = null;
    nav.addEventListener("pointerover", (e) => {
      const a = e.target.closest("a");
      if (!a || a.parentElement !== nav || a === la) return;
      const cible = { left: a.offsetLeft, top: a.offsetTop, width: a.offsetWidth, height: a.offsetHeight };
      if (!la) {
        Object.keys(cible).forEach((k) => { reflet.style[k] = cible[k] + "px"; });
        animate(reflet, { opacity: [0, 1], scale: [0.85, 1], duration: 220, ease: "outQuad" });
      } else {
        animate(reflet, { left: cible.left, top: cible.top, width: cible.width, height: cible.height, opacity: 1, scale: 1,
                          ease: rebond(0.25, 380) });
      }
      la = a;
    });
    nav.addEventListener("pointerleave", () => {
      la = null;
      animate(reflet, { opacity: 0, scale: 0.92, duration: 220, ease: "outQuad" });
    });
  }

  // ── 3. Cartes cliquables (PC) : une lueur douce suit la souris ──
  if (souris) {
    let carte = null, x = 0, y = 0, prevu = false;
    const peindre = () => {
      prevu = false;
      if (!carte) return;
      const r = carte.getBoundingClientRect();
      carte.style.setProperty("--mx", x - r.left + "px");
      carte.style.setProperty("--my", y - r.top + "px");
    };
    document.addEventListener("pointermove", (e) => {
      const c = e.target.closest && e.target.closest("a.carte");
      if (c !== carte && carte) { carte.style.removeProperty("--mx"); carte.style.removeProperty("--my"); }
      carte = c; x = e.clientX; y = e.clientY;
      if (carte && !prevu) { prevu = true; requestAnimationFrame(peindre); }
    }, { passive: true });
  }

  // ── 4. Champs : le contour se resserre autour du champ quand on y entre ──
  const CHAMPS = "input:not([type=checkbox]):not([type=radio]):not([type=hidden]):not([type=range]), select, textarea";
  document.addEventListener("focusin", (e) => {
    const c = e.target;
    if (!(c instanceof HTMLElement) || !c.matches(CHAMPS) || c.closest(".grille-tableau")) return;
    animate(c, { outlineOffset: ["6px", "1px"], ease: rebond(0.4, 420), onComplete: nettoyer(c, ["outline-offset"]) });
  });
  // Champ obligatoire oublié : il fait « non » de la tête (un seul par envoi)
  let dernierNon = 0;
  document.addEventListener("invalid", (e) => {
    const c = e.target;
    if (!(c instanceof HTMLElement) || Date.now() - dernierNon < 600) return;
    dernierNon = Date.now();
    c.classList.add("champ-oublie");
    animate(c, { translateX: [0, -7, 6, -4, 3, 0], duration: 420, ease: "inOutSine", onComplete: nettoyer(c, ["transform"]) });
    const fin = () => c.classList.remove("champ-oublie");
    c.addEventListener("input", fin, { once: true });
    setTimeout(fin, 2500);
  }, true);

  // ── 5. Cases cochées : un petit anneau s'échappe de la case ──
  document.addEventListener("change", (e) => {
    const c = e.target;
    if (!(c instanceof HTMLInputElement) || !["checkbox", "radio"].includes(c.type) || !c.checked) return;
    if (getComputedStyle(c).appearance === "none") return;   // interrupteurs dessinés : ils ont leur propre ressort
    const r = c.getBoundingClientRect();
    if (!r.width) return;
    const anneau = document.createElement("i");
    anneau.className = "anneau-coche";
    anneau.setAttribute("aria-hidden", "true");
    const t = Math.max(r.width, r.height) + 6;
    Object.assign(anneau.style, { left: r.left + r.width / 2 - t / 2 + "px", top: r.top + r.height / 2 - t / 2 + "px",
                                  width: t + "px", height: t + "px" });
    document.body.append(anneau);
    animate(anneau, { scale: [0.6, 1.9], opacity: [0.55, 0], duration: 480, ease: "outQuad", onComplete: () => anneau.remove() });
  });

  // ── 6. Un bouton qui change de texte après un clic (« Copié ✓ », « Envoyée ») : il le dit avec un petit saut ──
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("button");
    if (!b || !b.isConnected) return;
    const avant = b.textContent;
    const obs = new MutationObserver(() => {
      if (b.textContent === avant) return;
      obs.disconnect();
      animate(b, { scale: [0.94, 1.05, 1], duration: 420, ease: "outQuad", onComplete: nettoyer(b, ["transform"]) });
      b.classList.add("bouton-reussi");
      setTimeout(() => b.classList.remove("bouton-reussi"), 1200);
    });
    obs.observe(b, { childList: true, characterData: true, subtree: true });
    setTimeout(() => obs.disconnect(), 3000);
  });

  // ── 7. Icônes des boutons (PC) : un clin d'œil au survol ──
  if (souris) {
    const derniers = new WeakMap();
    document.addEventListener("mouseover", (e) => {
      const el = e.target.closest && e.target.closest("a.bouton, .bouton-icone, button, .feuille-haut a");
      if (!el || (e.relatedTarget && el.contains(e.relatedTarget))) return;
      const ic = el.querySelector(":scope > svg, :scope > .icone svg");
      if (!ic || Date.now() - (derniers.get(el) || 0) < 700) return;
      derniers.set(el, Date.now());
      animate(ic, { rotate: [0, -10, 6, 0], scale: [1, 1.14, 1], duration: 460, ease: "outQuad", onComplete: nettoyer(ic, ["transform"]) });
    });
  }

  // ── 8. En-tête : une ombre douce apparaît dès qu'on fait défiler la page ──
  // Classe propre à l en-tête : « defile » existe déjà dans reviser.html/progression.html (carrousels en overflow-x: auto)
  // et, posée sur l en-tête, elle le transformait en boîte défilante qui coupait le menu « ••• ».
  function ombreEntete() {
    const h = document.querySelector("header");
    if (!h) return;
    let prevu = false;
    const maj = () => { prevu = false; h.classList.toggle("entete-defilee", scrollY > 4); };
    addEventListener("scroll", () => { if (!prevu) { prevu = true; requestAnimationFrame(maj); } }, { passive: true });
    maj();
  }

  // ── 10. Changement de thème (Réglages → Apparence) : le nouveau thème s'ouvre en cercle depuis le choix ──
  const CLE_THEME = "claunote-theme-bascule";
  // Appelée aussi par Réglages → Apparence, qui enregistre sans envoyer le formulaire (fetch, donc pas de « submit »)
  window.retenirTheme = (b) => {
    const r = b ? b.getBoundingClientRect() : { left: innerWidth / 2, top: innerHeight / 2, width: 0, height: 0 };
    try {
      sessionStorage.setItem(CLE_THEME, JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2,
        fond: getComputedStyle(html).backgroundColor, theme: html.dataset.theme, style: html.dataset.style, saison: html.dataset.saison || "", t: Date.now() }));
    } catch (_) {}
  };
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (e.defaultPrevented || !f.matches("form[action='/reglages/apparence']")) return;
    window.retenirTheme(e.submitter || f.querySelector("button"));
  });
  function revelerTheme() {
    let d = null;
    try { d = JSON.parse(sessionStorage.getItem(CLE_THEME) || "null"); sessionStorage.removeItem(CLE_THEME); } catch (_) {}
    if (!d || Date.now() - d.t > 8000 || (d.theme === html.dataset.theme && d.style === html.dataset.style
        && (d.saison || "") === (html.dataset.saison || ""))) return;
    const voile = document.createElement("div");
    voile.className = "voile-theme";
    voile.setAttribute("aria-hidden", "true");
    voile.style.background = d.fond;
    document.body.append(voile);
    const loin = Math.hypot(Math.max(d.x, innerWidth - d.x), Math.max(d.y, innerHeight - d.y)) + 40;
    const v = { r: 0 };
    const peindre = () => {
      const masque = `radial-gradient(circle at ${d.x}px ${d.y}px, transparent ${v.r}px, #000 ${v.r + 1.5}px)`;
      voile.style.webkitMaskImage = masque; voile.style.maskImage = masque;
    };
    peindre();
    animate(v, { r: loin, duration: 700, delay: 60, ease: "inOutQuart", onUpdate: peindre, onComplete: () => voile.remove() });
    setTimeout(() => voile.remove(), 1500);   // animation coupée (onglet caché, appli en arrière-plan) : le voile ne reste jamais
  }

  // ── 11. « Enregistré » : le message de confirmation s'allume une fois ──
  function confirmations(racine) {
    racine.querySelectorAll("main p.carte[style*='--ok'], main .message-ok").forEach((m) => {
      if (m.dataset.eclat || !visible(m)) return;
      m.dataset.eclat = "1";
      m.classList.add("eclat-ok");
      setTimeout(() => m.classList.remove("eclat-ok"), 1400);
    });
  }

  // ── 12. Menus « Plus » : ils se referment en douceur au lieu de disparaître ──
  window.fermerMenu = (m) => {
    const f = m.querySelector(":scope > .feuille, :scope > .feuille-haut");
    if (!m.open || m.dataset.fermeture) return;
    if (!f || getComputedStyle(f).display === "none") { m.open = false; return; }
    m.dataset.fermeture = "1";
    let fini = false;
    const fin = () => { if (fini) return; fini = true; m.open = false; delete m.dataset.fermeture; nettoyer(f)(); };
    setTimeout(fin, 600);   // animation interrompue : sans ça le menu restait à moitié fermé et ne se refermait plus
    // Feuille en verre (téléphone) : sans opacité, sinon Safari coupe le flou pendant l'animation
    if (f.classList.contains("feuille")) animate(f, { scale: 0.9, translateY: 14, duration: 140, ease: "inQuad", onComplete: fin });
    else animate(f, { opacity: 0, scale: 0.96, translateY: -6, duration: 150, ease: "inQuad", onComplete: fin });
  };
  document.addEventListener("click", (e) => {
    const s = e.target.closest && e.target.closest("details[data-menu][open] > summary");
    if (!s || e.defaultPrevented) return;
    e.preventDefault();
    window.fermerMenu(s.parentElement);
  });

  // Départ
  const lancer = () => {
    survolOnglets(document.querySelector("nav.haut"));
    ombreEntete();
    revelerTheme();
    confirmations(document);
  };
  document.addEventListener("htmx:load", (e) => {
    const el = e.detail && e.detail.elt;
    if (el instanceof HTMLElement && el !== document.body) confirmations(el);
  });
  const depart = () => { try { lancer(); } catch (err) { console.error("finitions :", err); } };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", depart, { once: true });
  else depart();
})();
