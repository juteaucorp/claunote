// Scripts communs à toutes les pages (sortis de templates/base.html, A6) : chargé à la fin de la page, sans
// « defer », à la place des anciens blocs <script> : même ordre d'exécution qu'avant.
// Ce que la page doit transmettre arrive par #donnees-page (JSON) : aucune valeur du serveur dans ce fichier.
// Tout dans une fonction : aucun nom global de plus (window.signaler, window.abregeNombre… restent explicites).
(() => {
const DONNEES = (() => {
  try { return JSON.parse(document.getElementById("donnees-page").textContent); } catch (_) { return {}; }
})();

// Cadenas de l'administration (verrou.py) : compte à rebours à côté du cadenas ouvert. À 0, il se referme ;
// sur une page d'administration, la page se recharge et redemande Face ID ou le code.
(() => {
  const blocs = [...document.querySelectorAll(".cadenas-bloc")];
  if (!DONNEES.verrou) return;   // cadenas de l'administration ouvert (et pas en « Voir en tant que »)
  const pageAdmin = DONNEES.verrou === "page";
  const fin = Date.now() + parseInt((blocs[0] || {}).dataset ? blocs[0].dataset.restant : "0", 10) * 1000;
  const fermer = () => {
    if (pageAdmin) { location.reload(); return; }
    blocs.forEach((b) => { b.querySelector(".cadenas-ferme").hidden = false; b.querySelector(".cadenas-form").hidden = true; });
  };
  const tic = () => {
    const reste = Math.ceil((fin - Date.now()) / 1000);
    if (reste <= 0) { fermer(); return; }
    const texte = `${Math.floor(reste / 60)}:${String(reste % 60).padStart(2, "0")}`;
    blocs.forEach((b) => { b.querySelector(".cadenas-temps").textContent = texte; });
    setTimeout(tic, 1000 - ((fin - Date.now()) % 1000 || 0));
  };
  if (fin > Date.now()) tic();
  else if (pageAdmin) location.reload();
  // Retour arrière depuis le cache : l'état peut avoir changé
  addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && fin <= Date.now() && pageAdmin) location.reload(); });
})();

// Message court dans l'interface, à la place d'une fenêtre d'alerte du navigateur (Apple : le retour d'information
// se fait dans l'interface, une alerte est réservée à ce qui demande une décision)
window.signaler = (texte) => {
  const el = document.getElementById("signal");
  if (!el) return;
  el.textContent = texte;
  el.classList.add("visible");
  clearTimeout(window.signaler.minuterie);
  window.signaler.minuterie = setTimeout(() => el.classList.remove("visible"), 3500);
};

// iPhone : Safari ignore touch-action pour le pincement, on bloque donc ses gestes de zoom.
// Exceptions : un pincement commencé sur une image ou un schéma (pour lire le détail),
// et pour revenir à la taille normale si la page est déjà zoomée.
const zoomPermis = (e) => (window.visualViewport && visualViewport.scale > 1.01)
  || (e.target.closest && e.target.closest("main img, main figure, main canvas, main iframe") && !e.target.closest(".zone-photo"));
for (const type of ["gesturestart", "gesturechange"]) {
  document.addEventListener(type, (e) => { if (!zoomPermis(e)) e.preventDefault(); }, { passive: false });
}

// Sur ordinateur : « / » place le curseur dans la recherche (de la page, sinon de l'en-tête)
document.addEventListener("keydown", (e) => {
  if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
  const cible = e.target;
  if (cible.closest && cible.closest("input, textarea, select, [contenteditable]")) return;
  const champ = document.querySelector("main input[name=q], main textarea[name=question], header input[name=q]");
  if (champ) { e.preventDefault(); champ.focus(); champ.select && champ.select(); }
});

// Appli iPhone (écran d'accueil) : bug WebKit (iOS 17 → 26, rapport Apple FB19889436). Après le clavier (code du
// cadenas, recherche, note…), l'écran reste « rétréci » de la hauteur du clavier : barre d'onglets au milieu de
// l'écran, fond coupé, bande vide en bas, et ça suit d'une page à l'autre jusqu'à fermer l'appli.
//   hauteur normale (la plus grande vue) ──► clavier ouvert ──► clavier fermé mais innerHeight reste petit
//                                                                  └─► réparer() : body masqué puis remis dans la même
//                                                                      image (reflow forcé) → WebKit remesure l'écran
// Seulement dans l'appli installée (navigator.standalone, iPhone/iPad), jamais pendant qu'un champ a le clavier.
(() => {
  if (navigator.standalone !== true) return;
  const CLE = "claunote-hauteur-ecran";
  const lire = () => { try { return JSON.parse(localStorage.getItem(CLE)) || {}; } catch (_) { return {}; } };
  const sens = () => (innerWidth > innerHeight ? "paysage" : "portrait") + innerWidth;   // une hauteur par largeur
  const retenir = () => {
    const vues = lire();
    if ((vues[sens()] || 0) >= innerHeight) return;
    vues[sens()] = innerHeight;
    try { localStorage.setItem(CLE, JSON.stringify(vues)); } catch (_) {}
  };
  const clavierPossible = () => {
    const a = document.activeElement;
    return a && a !== document.body && a.matches && a.matches("input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), textarea, select, [contenteditable], [contenteditable] *");
  };
  let essais = 0;
  const reparer = () => {
    if (clavierPossible()) return;
    const attendu = lire()[sens()] || 0;
    if (attendu - innerHeight <= 4) { essais = 0; retenir(); return; }
    if (essais++ > 2) return;   // jamais en boucle si l'écran est vraiment plus petit (ex. multitâche iPad)
    const x = scrollX, y = scrollY;
    document.body.style.display = "none";
    void document.body.offsetHeight;   // reflow synchrone, rien n'est affiché entre les deux
    document.body.style.display = "";
    scrollTo(x, y);
    setTimeout(retenir, 50);
  };
  retenir();
  const plusTard = () => { setTimeout(reparer, 150); setTimeout(reparer, 450); };
  document.addEventListener("focusout", plusTard);
  addEventListener("pageshow", plusTard);
  addEventListener("resize", () => { retenir(); if (!clavierPossible()) setTimeout(reparer, 150); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { essais = 0; plusTard(); } });
  plusTard();   // la page s'ouvre déjà rétrécie (on venait de valider un code avec le clavier)
})();

// Android (appli installée) sait verrouiller l'orientation ; iOS non : la bannière ci-dessus prend le relais
try { screen.orientation?.lock?.("portrait").catch(() => {}); } catch (e) {}

// Aperçu en lecture seule : un bouton qui écrirait au nom du compte regardé ne part pas,
// un petit message au style claunote l'explique (au lieu d'une page d'erreur).
(() => {
  const toast = document.getElementById("toast-apercu");
  if (!toast) return;   // seulement en « Voir en tant que »
  document.documentElement.classList.add("en-apercu");
  const SORTIES = ["/apercu/quitter", "/deconnexion"];
  const MESSAGE = toast.dataset.message;
  let minuterie;
  const montrer = (texte) => {
    const t = toast;
    t.textContent = "👁 " + (texte || MESSAGE);
    t.classList.add("visible");
    clearTimeout(minuterie);
    minuterie = setTimeout(() => t.classList.remove("visible"), 3500);
  };
  const sortie = (url) => { try { return SORTIES.includes(new URL(url, location.href).pathname); } catch (_) { return false; } };
  document.addEventListener("submit", (e) => {
    const f = e.target, verbe = ((e.submitter && e.submitter.getAttribute("formmethod")) || f.getAttribute("method") || "get").toLowerCase();
    const cible = (e.submitter && e.submitter.getAttribute("formaction")) || f.getAttribute("action") || location.href;
    if (verbe !== "get" && !sortie(cible)) { e.preventDefault(); e.stopImmediatePropagation(); montrer(); }
  }, true);
  document.addEventListener("htmx:beforeRequest", (e) => {
    const c = e.detail.requestConfig || {};
    if ((c.verb || "get").toLowerCase() !== "get" && !sortie(c.path || "")) { e.preventDefault(); montrer(); }
  });
  document.addEventListener("htmx:responseError", (e) => {
    if (e.detail.xhr && e.detail.xhr.status === 403) montrer(e.detail.xhr.responseText);
  });
})();

// La page de maintenance (servie site arrêté, même origine) relit cette fin estimée si elle ne peut pas la demander
(() => {
  const retenir = () => {
    const el = document.getElementById("maj-mise-a-jour");
    try {
      if (el && el.dataset.fin) localStorage.setItem("claunote-maj", JSON.stringify({ fin: el.dataset.fin, le: Date.now() }));
      else if (el) localStorage.removeItem("claunote-maj");
    } catch (_) {}
  };
  retenir();
  document.addEventListener("claunote:maj", (e) => { if (e.detail && e.detail.id === "maj-mise-a-jour") retenir(); });
})();

// Menus « Plus » : se ferment en touchant ailleurs
const fermerMenu = (m) => (window.fermerMenu || ((x) => { x.open = false; }))(m);   // en douceur : static/finitions.js
document.addEventListener("click", (e) => {
  document.querySelectorAll("details[data-menu][open]").forEach((m) => {
    if (!m.contains(e.target)) fermerMenu(m);
  });
});
// … avec Échap (le focus revient au bouton « ••• ») et quand le focus en sort (touche Tab)
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || document.querySelector("dialog[open]")) return;
  document.querySelectorAll("details[data-menu][open]").forEach((m) => {
    if (m.contains(document.activeElement)) m.querySelector("summary").focus();
    fermerMenu(m);
  });
});
document.addEventListener("focusout", (e) => {
  const m = e.target.closest && e.target.closest("details[data-menu][open]");
  if (m && e.relatedTarget && !m.contains(e.relatedTarget)) fermerMenu(m);
});
// Appli installable (PWA) : le navigateur n'accepte le service worker qu'en HTTPS ou sur localhost
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
// Onglets plus rapides : la page est demandée dès que le doigt touche le lien, pas au relâcher
const precharger = (e) => {
  const a = e.target.closest && e.target.closest("nav a[href^='/'], .feuille a[href^='/'], header a[href^='/']");
  const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
  // Actualités : jamais demandée d'avance. L'ouvrir marque les alertes comme vues (et note ta visite) : un doigt
  // posé sur l'onglet sans l'ouvrir faisait disparaître le pop-up d'une alerte urgente jamais lue
  if (!a || !sw || a.pathname === location.pathname || a.pathname === "/actualites") return;
  sw.postMessage({ precharger: a.href });
};
document.addEventListener("touchstart", precharger, { passive: true });
document.addEventListener("mousedown", precharger);
if (DONNEES.nav) (() => {
// Rafraîchissement invisible : toutes les 20 s quand la page est à l'écran, et dès le retour
// dans l'appli. Les compteurs (menus, bandeau) se mettent à jour partout ; le contenu seulement
// sur les pages qui le demandent (block vivant) et jamais pendant que tu écris, coches ou touches l'écran :
//   « remplacer » : le contenu change sur place, sans clignoter ;
//   « recharger » : page avec ses propres scripts (quiz…), rechargée quand son contenu a changé.
(() => {
  // Page ouverte mais personne devant (onglet oublié) : on espace, sans rien perdre au retour
  const PERIODE = 20000, LENT = 60000, TRES_LENT = 300000;
  let derniere = Date.now(), geste = Date.now(), attente = PERIODE, minuteur = null, en_cours = false;
  let voulue = Infinity;   // relecture demandée pendant qu'une autre tourne : faite juste après, jamais oubliée
  let manquee = false;     // relecture tombée pendant que la page était cachée : faite au retour
  // Temps réel (B8, temps_reel.py) : la base prévient quand une fiche, un quiz, une analyse… du compte change d'état ;
  // la page se met à jour tout de suite. Flux ouvert : la relecture régulière passe à 1 min (compteurs, Actualités) ;
  // flux coupé (proxy, réseau) : elle reprend toute seule son rythme de 20 s. EventSource se reconnecte seul.
  let direct = null;
  const enDirect = () => direct && direct.readyState === 1;
  const ouvrirDirect = () => {
    if (direct || !window.EventSource || !document.querySelector('meta[name="claunote-compte"]')) return;
    direct = new EventSource("/evenements");
    direct.onmessage = () => {
      document.dispatchEvent(new CustomEvent("claunote:evenement"));   // le logo animé regarde aussi tout de suite
      planifier(document.hidden ? PERIODE : 400);
    };
  };
  const rythme = () => {
    const calme = Date.now() - geste;
    return calme > 600000 ? TRES_LENT : calme > 120000 || enDirect() ? LENT : PERIODE;
  };
  ["pointerdown", "keydown", "wheel", "touchmove", "input"].forEach((t) =>
    document.addEventListener(t, () => {
      geste = Date.now();
      const voulu = enDirect() ? LENT : PERIODE;   // retour après un moment sans toucher : relecture rapprochée
      if (attente > voulu) { attente = voulu; planifier(Date.now() - derniere > voulu ? 300 : voulu); }
    }, { passive: true, capture: true }));
  const modifie = (zone) => {
    if (zone.querySelector("audio, video, .lecteur-pdf-pages")) return true;   // un épisode en écoute, un PDF ouvert : la page ne bouge pas
    const actif = document.activeElement;
    if (actif && zone.contains(actif) && actif.matches("input, textarea, select, [contenteditable]")) return true;
    const sel = window.getSelection && window.getSelection();
    if (sel && !sel.isCollapsed && zone.contains(sel.anchorNode)) return true;
    // Liste déroulante : sans option « selected » écrite, la première est choisie d'office (defaultSelected faux) ;
    // la comparer option par option la croyait changée, et Actualités (ses filtres) ne se mettait jamais à jour
    const choixParDefaut = (c) => {
      const o = [...c.options], d = o.filter((x) => x.defaultSelected);
      return d.length ? o.indexOf(d[d.length - 1]) : o.findIndex((x) => !x.disabled);
    };
    return [...zone.querySelectorAll("input, textarea, select")].some((c) =>
      c.type === "checkbox" || c.type === "radio" ? c.checked !== c.defaultChecked
      : c.tagName === "SELECT" ? (c.multiple ? [...c.options].some((o) => o.selected !== o.defaultSelected)
                                             : c.selectedIndex !== choixParDefaut(c))
      : c.type !== "hidden" && c.type !== "file" ? c.value !== c.defaultValue : c.files && c.files.length > 0);
  };
  const planifier = (ms) => {
    if (en_cours) { voulue = Math.min(voulue, ms); return; }
    clearTimeout(minuteur); minuteur = setTimeout(rafraichir, ms);
  };
  // Menu « ••• », question de confirmation ou carte tenue à la souris (À vérifier) : rien ne bouge dessous. Le contenu change sur place, donc le
  // formulaire qui attend ton « oui » pouvait devenir celui de la ligne suivante
  const enSuspens = () => !!document.querySelector("dialog[open], details[data-menu][open], details.menu-actions[open], .en-glisse");
  // Blocs dépliés : reconnus à leur titre (sans les nombres : « Pas encore lus · 3 » puis « · 2 ») et à l'élément nommé
  // qui les contient ; plusieurs au même titre : dans l'ordre, tant que leur nombre ne change pas
  const depliants = (zone) => {
    const parTitre = new Map();
    zone.querySelectorAll("details").forEach((d) => {
      const s = d.querySelector(":scope > summary"), hote = d.closest("[id]");
      const cle = `${hote ? hote.id : ""}|${d.className}|${s ? s.textContent.replace(/\d+/g, "").replace(/\s+/g, " ").trim() : ""}`;
      parTitre.set(cle, [...(parTitre.get(cle) || []), d]);
    });
    return parTitre;
  };
  // Rechargement invisible : la page revient telle quelle, sans l'animation d'arrivée
  const sansEntree = () => { try { sessionStorage.setItem("claunote-sans-entree", "1"); } catch (_) {} };
  async function rafraichir() {
    if (document.hidden) { manquee = true; return; }
    if (en_cours) return;
    if (Date.now() - geste < 4000 || enSuspens()) { planifier(5000); return; }  // tu es en train de toucher la page
    en_cours = true; manquee = false; voulue = Infinity; derniere = Date.now();
    try {
      // Ce qui est affiché dans une liste qui se range toute seule (articles lus d'Actualités) y reste jusqu'au prochain
      // vrai chargement : rien ne saute sous le doigt
      const enPlace = [...document.querySelectorAll("[data-garder-place] > [id]")].map((el) => el.id.replace(/\D/g, "")).join(",");
      const r = await fetch(location.href, { credentials: "same-origin", cache: "no-store",
        headers: { "X-Rafraichir": "1", ...(enPlace && { "X-En-Place": enPlace }) } });
      const type = r.headers.get("content-type") || "";
      if (!r.ok || r.redirected || !type.startsWith("text/html")) throw new Error(r.status);
      const doc = new DOMParser().parseFromString(await r.text(), "text/html");
      // Apparence changée sur un autre appareil (elle est enregistrée sur le compte) : on la reprend
      const h = doc.documentElement, ici = document.documentElement;
      if ((h.dataset.theme !== ici.dataset.theme || h.dataset.style !== ici.dataset.style || h.dataset.saison !== ici.dataset.saison) && !modifie(document.body)) {
        sansEntree(); location.reload(); return;
      }
      // Idiomorph : seuls les morceaux qui ont changé sont touchés (le reste de la page ne bouge pas : images,
      // animations, focus et défilement intacts) ; sans lui (script pas encore là), remplacement entier comme avant
      const morph = window.Idiomorph && ((ancien, neuf, style) => Idiomorph.morph(ancien, neuf, { morphStyle: style, ignoreActiveValue: true }));
      document.querySelectorAll(".maj[id]").forEach((el) => {
        const neuf = doc.getElementById(el.id);
        if (neuf && neuf.outerHTML !== el.outerHTML) {
          if (morph) morph(el, neuf, "outerHTML"); else el.replaceWith(neuf);
          const ici = document.getElementById(el.id) || neuf;
          if (window.htmx) htmx.process(ici);
          document.dispatchEvent(new CustomEvent("claunote:maj", { detail: ici }));   // pastille qui change : petit « pop »
        }
      });
      const zone = document.getElementById("contenu"), nouvelle = doc.getElementById("contenu");
      const mode = zone && zone.dataset.vivant;
      if (mode && nouvelle && nouvelle.dataset.empreinte && nouvelle.dataset.empreinte !== zone.dataset.empreinte
          && !modifie(zone) && !enSuspens() && Date.now() - geste > 4000) {
        if (mode === "recharger" || nouvelle.dataset.vivant !== mode) { sansEntree(); location.reload(); return; }
        const ouverts = new Map([...depliants(zone)].map(([cle, l]) => [cle, l.map((d) => d.open)]));
        const y = window.scrollY;
        // childNodes : avec l'élément lui-même, Idiomorph mettait le nouveau #contenu DANS l'ancien et recréait tout
        if (morph) morph(zone, nouvelle.childNodes, "innerHTML"); else zone.innerHTML = nouvelle.innerHTML;
        zone.dataset.empreinte = nouvelle.dataset.empreinte;
        depliants(zone).forEach((l, cle) => {
          const avant = ouverts.get(cle);
          if (avant && avant.length === l.length) l.forEach((d, i) => { d.open = avant[i]; });
        });
        if (window.htmx) htmx.process(zone);
        // Contenu neuf : les gestes (article glissé, poignées d'À vérifier) se reposent dessus (static/gestes.js), et la
        // page remet ce que tu y avais ouvert (Actualités)
        document.dispatchEvent(new CustomEvent("claunote:contenu", { detail: zone }));
        window.scrollTo(0, y);
      }
      attente = rythme();
    } catch (_) {
      attente = Math.min(attente * 2, 120000);  // réseau coupé (VPN) : on espace les essais
    } finally {
      en_cours = false;
      planifier(Math.min(attente, voulue));
    }
  }
  const retour = () => { if (!document.hidden && (manquee || Date.now() - derniere > 5000)) planifier(300); };
  document.addEventListener("visibilitychange", retour);
  window.addEventListener("pageshow", (e) => { if (e.persisted) planifier(300); });
  window.addEventListener("online", () => planifier(300));
  ouvrirDirect();
  window.addEventListener("focus", retour);
  planifier(PERIODE);
})();
})();
if (DONNEES.nav) (() => {
// Alerte urgente (« ! » d'Actualités) arrivée ou pas encore vue : pop-up au centre de la page quelques secondes,
// touché → l'article. Une seule fois par alerte (retenu sur le compte : pas une deuxième fois sur un autre appareil).
// Le rafraîchissement invisible apporte les nouvelles (élément #maj-alerte-urgente) ; on attend que tu n'écrives plus.
(() => {
  const CLE = "claunote-alertes-montrees", DUREE = 7000;
  const montrees = () => { try { return JSON.parse(localStorage.getItem(CLE) || "[]"); } catch (_) { return []; } };
  const retenir = (ids) => { try { localStorage.setItem(CLE, JSON.stringify([...new Set([...ids, ...montrees()])].slice(0, 80))); } catch (_) {} };
  let ouverte = null;
  const ecrit = () => { const a = document.activeElement; return a && a.matches && a.matches("input, textarea, select, [contenteditable], [contenteditable] *"); };
  const lire = () => { try { return JSON.parse((document.getElementById("maj-alerte-urgente") || {}).textContent || "null"); } catch (_) { return null; } };
  const el = (tag, cls, texte) => { const e = document.createElement(tag); if (cls) e.className = cls; if (texte != null) e.textContent = texte; return e; };
  function fermer() {
    if (!ouverte) return;
    const pop = ouverte; ouverte = null;
    clearTimeout(pop._minuteur);
    document.removeEventListener("keydown", pop._touche);
    const fin = (window.Anim && Anim.alerteFin) || ((p, ok) => ok());
    fin(pop, () => pop.remove());
  }
  function montrer(a) {
    const pop = el("div", "pop-alerte");
    pop.setAttribute("role", "alertdialog"); pop.setAttribute("aria-labelledby", "pop-alerte-titre");
    const fond = el("div", "pop-alerte-fond"), carte = el("div", "pop-alerte-carte carte");
    const signe = el("span", "pop-alerte-signe"); signe.append(el("i"), el("i"), el("b", "", "!"));
    signe.setAttribute("aria-hidden", "true");
    const titre = el("strong", "pop-alerte-titre", a.titre); titre.id = "pop-alerte-titre";
    const lien = el("a", "pop-alerte-lire", "Lire l'alerte"); lien.href = a.url;
    carte.append(signe, el("span", "pop-alerte-etiquette", "Alerte urgente"), titre);
    if (a.resume) carte.append(el("span", "pop-alerte-resume", a.resume));
    carte.append(el("span", "pop-alerte-source", [a.source, a.quand].filter(Boolean).join(" · ")), lien);
    if (a.autres > 0) carte.append(el("span", "pop-alerte-autres", `et ${a.autres} autre${a.autres > 1 ? "s" : ""} alerte${a.autres > 1 ? "s" : ""} dans Actualités`));
    const croix = el("button", "pop-alerte-fermer", "✕"); croix.type = "button"; croix.setAttribute("aria-label", "Fermer");
    const temps = el("span", "pop-alerte-temps"); temps.style.setProperty("--duree", DUREE + "ms");
    carte.append(croix, temps);
    pop.append(fond, carte);
    document.body.append(pop);
    ouverte = pop;
    // Une fois montrée, c'est vu : ni ici au prochain rafraîchissement, ni sur tes autres appareils
    retenir(a.ids);
    const corps = new FormData(); corps.append("ids", a.ids.join(","));
    fetch("/actualites/alertes/vues", { method: "POST", body: corps, credentials: "same-origin" }).catch(() => {});
    // Quelques secondes, mises en pause tant que le doigt ou la souris est dessus
    const lancer = (ms) => { clearTimeout(pop._minuteur); pop._minuteur = setTimeout(fermer, ms); };
    let reste = DUREE, depuis = Date.now();
    requestAnimationFrame(() => requestAnimationFrame(() => temps.classList.add("court")));
    const pause = () => { if (pop.classList.contains("pause")) return; reste -= Date.now() - depuis; clearTimeout(pop._minuteur);
      temps.style.transform = getComputedStyle(temps).transform; pop.classList.add("pause"); };
    const reprise = () => { if (!pop.classList.contains("pause")) return; depuis = Date.now(); pop.classList.remove("pause");
      temps.style.setProperty("--duree", Math.max(reste, 1500) + "ms"); requestAnimationFrame(() => { temps.style.transform = ""; }); lancer(Math.max(reste, 1500)); };
    carte.addEventListener("pointerenter", pause); carte.addEventListener("pointerleave", reprise);
    carte.addEventListener("touchstart", pause, { passive: true }); carte.addEventListener("touchend", () => setTimeout(reprise, 1200), { passive: true });
    carte.addEventListener("click", (e) => {
      if (e.target.closest(".pop-alerte-fermer")) { fermer(); return; }
      if (!e.target.closest("a")) location.href = a.url;
    });
    fond.addEventListener("click", fermer);
    pop._touche = (e) => { if (e.key === "Escape") fermer(); };
    document.addEventListener("keydown", pop._touche);
    lancer(DUREE);
    if (window.Anim && Anim.alerte) Anim.alerte(pop);
  }
  function regarder() {
    const a = lire();
    if (!a || !a.ids || ouverte) return;
    const deja = montrees();
    if (a.ids.every((i) => deja.includes(i))) return;
    if (document.hidden || ecrit()) { setTimeout(regarder, 2500); return; }   // tu écris : ça attend
    montrer(a);
  }
  document.addEventListener("claunote:maj", (e) => { if (e.detail && e.detail.id === "maj-alerte-urgente") regarder(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) setTimeout(regarder, 400); });
  // Après l'arrivée de la page (laisser le contenu monter d'abord)
  setTimeout(regarder, 700);
})();
})();
// Logo animé : tant qu'une création IA demandée par CE compte tourne (fiche, quiz, plan, cartes, modification,
// programme de campagne, référentiel…), le papillon devient un anneau qui tourne, sur toutes les pages (survol ou
// appui long : ce qui est en cours) ;
// finie → une coche ~2 s, puis le papillon. Les demandes des autres comptes n'y changent rien.
(() => {
  const logo = document.getElementById("logo-anime");
  if (!logo || !logo.dataset.compte) return;
  const CLE = "claunote-generations-" + logo.dataset.compte, VITE = 3000, CALME = 30000;
  const statut = logo.querySelector("[role=status]");
  // Gardées 2 h : en revenant plus tard, la coche dit encore « c'est prêt » ; des jours après, plus rien
  const lire = () => {
    try { const v = JSON.parse(localStorage.getItem(CLE) || "{}"); return Date.now() - (v.t || 0) < 7200000 ? v.cles || [] : []; }
    catch (_) { return []; }
  };
  const garder = (l) => { try { localStorage.setItem(CLE, JSON.stringify({ t: Date.now(), cles: l })); } catch (_) {} };
  const actuelles = logo.dataset.actives ? logo.dataset.actives.split(",") : [], avant = lire();
  // Suivies : en cours au dernier coup d'œil, sur cette page ou la précédente (une fin pendant un changement de page
  // garde sa coche)
  let suivies = [...new Set([...avant, ...actuelles])];
  let minuteur = null, fin = null, en_cours = false, voulue = Infinity;   // voulue : comme plus haut
  // Ce qui est en cours, en mots (« Création de la fiche « VLAN » ») : info-bulle et lecteur d'écran
  let quoi = {};
  try { quoi = JSON.parse(logo.dataset.quoi || "{}") || {}; } catch (_) {}
  let lignes = [], titreBulle = "";
  const dire = (cles, titre) => {
    lignes = cles.map((c) => quoi[c] || "Création en cours");
    titreBulle = titre;
    statut.textContent = lignes.length ? lignes.join(", ") + (titre === "En cours" ? "…" : " : prêt") : "";
    majBulle();
  };
  const afficher = (actives, finies) => {
    if (actives.length) {
      clearTimeout(fin); fin = null;
      logo.dataset.etat = "genere"; dire(actives, "En cours");
    } else if (finies.length) {
      logo.dataset.etat = "fini"; dire(finies, "C'est prêt");
      clearTimeout(fin);
      fin = setTimeout(() => { logo.dataset.etat = ""; dire([], ""); fin = null; }, 2200);
    } else if (!fin) {
      logo.dataset.etat = ""; dire([], "");   // erreur, ou en attente de l'accord de l'admin
    }
  };
  // Info-bulle sous le logo : au survol (souris), à l'appui long (doigt) ; seulement quand quelque chose tourne
  const bulle = document.getElementById("bulle-logo"), lien = logo.closest("a");
  let montree = false, cacher = null;
  function majBulle() {
    if (!lignes.length) { fermerBulle(); return; }
    bulle.replaceChildren();
    const b = document.createElement("span");
    b.className = "bulle-titre";
    b.textContent = titreBulle;
    const ul = document.createElement("ul");
    for (const t of lignes) {
      const li = document.createElement("li");
      li.textContent = t + (titreBulle === "En cours" ? "…" : "");
      ul.append(li);
    }
    bulle.append(b, ul);
    if (montree) placer();
  }
  function placer() {
    const r = logo.getBoundingClientRect(), w = bulle.offsetWidth;
    const x = Math.min(innerWidth - w - 8, Math.max(8, r.left));
    bulle.style.left = x + "px";
    bulle.style.top = r.bottom + 10 + "px";
    bulle.style.setProperty("--fleche", Math.max(12, r.left + r.width / 2 - x) + "px");
  }
  function ouvrirBulle() {
    if (!lignes.length) return;
    clearTimeout(cacher);
    bulle.hidden = false; montree = true; placer();
    requestAnimationFrame(() => bulle.classList.add("vue"));
  }
  function fermerBulle() {
    if (!montree && bulle.hidden) return;
    montree = false; bulle.classList.remove("vue");
    clearTimeout(cacher); cacher = setTimeout(() => { if (!montree) bulle.hidden = true; }, 160);
  }
  // Souris (le doigt passe par l'appui long, plus bas)
  lien.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") ouvrirBulle(); });
  lien.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") fermerBulle(); });
  lien.addEventListener("focus", () => { if (lien.matches(":focus-visible")) ouvrirBulle(); });
  lien.addEventListener("blur", fermerBulle);
  // Doigt : appui long (0,45 s) = la bulle, sans ouvrir l'accueil ni l'aperçu du lien ; un appui court = l'accueil
  let appui = null, long = false;
  lien.addEventListener("touchstart", () => {
    long = false; clearTimeout(appui);
    if (!lignes.length) return;
    appui = setTimeout(() => { long = true; ouvrirBulle(); if (navigator.vibrate) navigator.vibrate(8); }, 450);
  }, { passive: true });
  const lacher = () => { clearTimeout(appui); if (long) setTimeout(fermerBulle, 2500); };
  lien.addEventListener("touchend", lacher);
  lien.addEventListener("touchcancel", lacher);
  lien.addEventListener("touchmove", () => clearTimeout(appui), { passive: true });
  lien.addEventListener("contextmenu", (e) => { if (lignes.length) e.preventDefault(); });
  lien.addEventListener("click", (e) => { if (long) { e.preventDefault(); long = false; } });
  addEventListener("scroll", () => { if (montree) placer(); }, { passive: true });
  const planifier = (ms) => {
    if (en_cours) { voulue = Math.min(voulue, ms); return; }
    clearTimeout(minuteur); minuteur = setTimeout(regarder, ms);
  };
  async function regarder() {
    if (document.hidden || en_cours) return;
    en_cours = true; voulue = Infinity;
    let attente = suivies.length ? VITE : CALME;
    try {
      const r = await fetch("/generations?suivies=" + encodeURIComponent(suivies.join(",")),
                            { credentials: "same-origin", cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      const { actives, finies, quoi: mots } = await r.json();
      Object.assign(quoi, mots || {});
      afficher(actives, finies);
      suivies = actives; garder(actives);
      attente = actives.length ? VITE : CALME;
    } catch (_) {
      attente = suivies.length ? VITE * 3 : CALME * 2;   // réseau coupé : on espace
    } finally {
      en_cours = false;
      planifier(Math.min(attente, voulue));
    }
  }
  // Une demande vient de partir (formulaire, bouton htmx) : on regarde tout de suite après
  document.addEventListener("htmx:afterRequest", () => planifier(1200));
  document.addEventListener("claunote:evenement", () => planifier(300));   // temps réel : une création a changé
  document.addEventListener("visibilitychange", () => { if (!document.hidden) planifier(300); });
  window.addEventListener("pageshow", (e) => { if (e.persisted) planifier(300); });
  garder(suivies);
  dire(actuelles, actuelles.length ? "En cours" : "");
  planifier(avant.some((c) => !actuelles.includes(c)) ? 300 : suivies.length ? VITE : CALME);
})();
// Pastille sur l'icône de l'appli (flashcards du jour + évaluations de la semaine)
if (DONNEES.nav && navigator.setAppBadge) {
  const n = DONNEES.pastille || 0;
  (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
}
})();

// Rangées d'onglets qui défilent de côté (Serveur, Ranger…) : l'onglet ouvert est amené à l'écran, au milieu si possible.
// Seule la rangée défile (scrollIntoView ferait aussi bouger la page).
document.querySelectorAll(".onglets-page").forEach((rangee) => {
  const actif = rangee.querySelector(".actif");
  if (!actif || rangee.scrollWidth <= rangee.clientWidth) return;
  const r = rangee.getBoundingClientRect(), a = actif.getBoundingClientRect();
  rangee.scrollLeft += a.left - r.left - (r.width - a.width) / 2;
});
