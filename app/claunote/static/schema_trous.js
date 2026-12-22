// Schéma à trous : cacher les légendes d'un schéma (figure.schema, voir schemas.py) et les révéler une par une.
//
//   « S'interroger sur ce schéma » ─► légendes cachées ─► Révéler ─► Je savais / Je ne savais pas ─► … ─► bilan
//                                                                       └─ « Revoir les ratées », « Recommencer »
//
// La légende est le texte du SVG : rien à préparer. Le SVG reçu du serveur n'est pas changé ; les caches sont des
// rectangles posés ici, retirés à la fin. Sur sa propre fiche (data-schema-trous), le premier tour complet compte dans
// les points faibles. Sans réseau, tout marche ; seul l'envoi du résultat attend.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const SANS = ".question, .duel";   // un quiz interroge déjà
  const propre = (t) => t.textContent.replace(/\s+/g, " ").trim();
  // « VLAN 10 », « R1 », « 192.168.1.0 », « 1945 » sont des légendes ; « x », « 3 », « 100 » sont des repères du dessin
  const legende = (s) => (/\p{L}/u.test(s) ? s.length > 1 : /\d/.test(s) && s.length > 3);
  const taille = (t) => parseFloat(getComputedStyle(t).fontSize) || 12;

  function textes(svg) {
    const graphviz = !!svg.querySelector("g.node, g.edge");
    let tous = [...svg.querySelectorAll("text")].filter((t) => !t.closest("defs, symbol, marker, pattern") && legende(propre(t)));
    if (graphviz) return tous.filter((t) => t.closest("g.node, g.edge, g.cluster"));   // hors de là : le titre du graphe
    // Dessin libre : un texte plus grand que tous les autres, le premier en haut, est le titre
    if (tous.length > 2) {
      const [grand, second] = [...tous].sort((a, b) => taille(b) - taille(a));
      const haut = (t) => t.getBoundingClientRect().top;
      if (taille(grand) > taille(second) && tous.every((t) => t === grand || haut(t) >= haut(grand))) tous = tous.filter((t) => t !== grand);
    }
    return tous;
  }

  // Les lignes empilées d'une même étiquette forment une seule légende : même parent, alignées, un interligne d'écart
  function grouper(liste, svg) {
    const groupes = [];
    for (const t of liste) {
      const b = t.getBBox();
      if (!b.width || !b.height) continue;
      const g = groupes[groupes.length - 1];
      const d = g && g.boites[g.boites.length - 1];
      const suite = d && g.parent === t.parentNode && g.transform === t.getAttribute("transform")
        && b.y > d.y && b.y - d.y <= taille(t) * 1.45
        && (Math.abs(b.x - d.x) < 2 || Math.abs(b.x + b.width / 2 - d.x - d.width / 2) < 2);
      if (suite) { g.textes.push(t); g.boites.push(b); }
      else groupes.push({ textes: [t], boites: [b], parent: t.parentNode, transform: t.getAttribute("transform") });
    }
    // Ordre de lecture : de haut en bas puis de gauche à droite ; un graphe Graphviz étalé en largeur, dans le sens des flèches
    const cadre = svg.getBoundingClientRect(), couche = svg.querySelector("g.node") && cadre.width > cadre.height * 1.6;
    const [un, deux] = couche ? ["left", "top"] : ["top", "left"];
    return groupes.map((g) => ({ ...g, r: g.textes[0].getBoundingClientRect() }))
      .sort((a, b) => (Math.abs(a.r[un] - b.r[un]) > 12 ? a.r[un] - b.r[un] : a.r[deux] - b.r[deux]));
  }

  const bouton = (texte, action, classe = "") => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = texte; b.className = classe;
    b.addEventListener("click", action);
    return b;
  };

  function installer(fig) {
    const svg = fig.querySelector(":scope > svg");
    if (!svg || fig.dataset.trous || fig.closest(SANS) || textes(svg).length < 2) return;
    fig.dataset.trous = "1";
    const panneau = document.createElement("div");
    panneau.className = "panneau-trous";
    panneau.setAttribute("role", "group");
    panneau.setAttribute("aria-label", "S'interroger sur ce schéma");
    const etat = document.createElement("p"), actions = document.createElement("div");
    etat.setAttribute("role", "status");
    etat.hidden = true;
    actions.className = "actions-trous";
    panneau.append(etat, actions);
    fig.after(panneau);

    let trous = [], file = [], courant = null, revele = 0, ratees = [], premier = true, titres = [];
    const montrer = (texte, boutons, focus = true) => {
      etat.hidden = !texte;
      etat.replaceChildren(...(texte ? [].concat(texte) : []));
      actions.replaceChildren(...boutons);
      if (focus && boutons.length) boutons[0].focus({ preventScroll: true });
    };
    const fort = (t) => { const s = document.createElement("strong"); s.textContent = t; return s; };
    const repos = (focus) => montrer("", [bouton("S'interroger sur ce schéma", () => commencer(), "trous-depart")], focus);

    function cacher(t, i) {
      const x = Math.min(...t.boites.map((b) => b.x)) - 3, y = Math.min(...t.boites.map((b) => b.y)) - 2;
      const l = Math.max(...t.boites.map((b) => b.x + b.width)) + 3 - x, h = Math.max(...t.boites.map((b) => b.y + b.height)) + 2 - y;
      const g = document.createElementNS(NS, "g"), r = document.createElementNS(NS, "rect"), n = document.createElementNS(NS, "text");
      g.setAttribute("class", "cache-trou");
      if (t.transform) g.setAttribute("transform", t.transform);
      Object.entries({ x, y, width: l, height: h, rx: 4 }).forEach(([k, v]) => r.setAttribute(k, v));
      Object.entries({ x: x + l / 2, y: y + h / 2, "text-anchor": "middle", "dominant-baseline": "central", "font-size": Math.min(12, h * 0.75) })
        .forEach(([k, v]) => n.setAttribute(k, v));
      n.textContent = i + 1;
      g.append(r, n);
      g.addEventListener("click", () => toucher(t));
      t.parent.append(g);
      t.avant = t.textes.map((e) => e.style.visibility);
      t.textes.forEach((e) => { e.style.visibility = "hidden"; });
      t.cache = g; t.mots = t.textes.map(propre).join(" "); t.numero = i + 1;
    }
    const decouvrir = (t) => t.textes.forEach((e, i) => { e.style.visibility = t.avant[i]; });

    function retirer() {
      trous.forEach((t) => { decouvrir(t); t.cache.remove(); });
      titres.forEach(([parent, e]) => parent.prepend(e));
      trous = []; titres = []; courant = null;
      fig.classList.remove("en-trous"); panneau.classList.remove("en-cours");
    }

    // `seulement` : numéros des légendes à revoir ; les autres restent lisibles
    function commencer(seulement = null) {
      retirer();
      // Le nom d'une boîte Graphviz (<title>) s'affiche au survol : la réponse, donc retiré le temps du test
      titres = [...svg.querySelectorAll("title")].map((e) => [e.parentNode, e]);
      titres.forEach(([, e]) => e.remove());
      const groupes = grouper(textes(svg), svg);
      groupes.forEach((t, i) => { if (!seulement || seulement.includes(i)) { cacher(t, i); t.rang = i; trous.push(t); } });
      if (!trous.length) return repos(false);
      if (!seulement) premier = true;
      file = [...trous]; ratees = [];
      fig.classList.add("en-trous"); panneau.classList.add("en-cours");
      suivante();
    }

    function viser(t) {
      if (courant) courant.cache.classList.remove("courant");
      courant = t; revele = 0;
      t.cache.classList.add("courant");
      t.parent.append(t.cache);   // au-dessus des voisins
      const calme = matchMedia("(prefers-reduced-motion: reduce)").matches;
      t.cache.scrollIntoView({ block: "center", inline: "center", behavior: calme ? "auto" : "smooth" });
      montrer(`Légende ${t.numero} : qu'est-ce que c'est ? Il en reste ${file.length}.`,
              [bouton("Révéler", reveler, "principal"), bouton("Arrêter", () => { retirer(); repos(true); })]);
    }
    const suivante = () => (file.length ? viser(file[0]) : bilan());

    function toucher(t) {
      if (revele || !file.includes(t)) return;   // d'abord répondre pour celle qui est révélée
      if (t === courant) reveler(); else viser(t);
    }

    function reveler() {
      revele = performance.now();
      decouvrir(courant);
      courant.cache.classList.add("revele");
      montrer(["C'était : ", fort(courant.mots)], [bouton("Je ne savais pas", () => repondre(false)), bouton("Je savais", () => repondre(true), "principal")]);
    }

    function repondre(su) {
      if (!revele || performance.now() - revele < 350) return;   // deuxième appui de « Révéler », tombé sur la réponse
      const t = courant;
      t.cache.classList.remove("courant", "revele");
      t.cache.classList.add(su ? "su" : "rate");
      if (!su) ratees.push(t.rang);
      file = file.filter((x) => x !== t);
      revele = 0;
      suivante();
    }

    function bilan() {
      const total = trous.length, sues = total - ratees.length, aRevoir = [...ratees];
      courant = null;
      panneau.classList.remove("en-cours");
      const envoyer = premier && fig.closest("[data-schema-trous]");
      premier = false;
      const suites = [];
      if (aRevoir.length) suites.push(bouton(aRevoir.length > 1 ? `Revoir les ${aRevoir.length} ratées` : "Revoir la ratée", () => commencer(aRevoir), "principal"));
      suites.push(bouton("Recommencer", () => commencer()), bouton("Fermer", () => { retirer(); repos(true); }));
      montrer([fort(`${sues} sur ${total}`), aRevoir.length ? " : les légendes ratées sont entourées en pointillés. " : " : tout est su. "], suites);
      if (envoyer) enregistrer(envoyer.dataset.schemaTrous, aRevoir.length, total);
    }

    function enregistrer(url, n, total) {
      const suivi = document.createElement("span");
      suivi.className = "doux";
      etat.append(suivi);
      const partir = () => {
        fetch(url, { method: "POST", body: new URLSearchParams({ ratees: n, total }), credentials: "same-origin" })
          .then((r) => { if (!r.ok || r.redirected) throw r; suivi.textContent = n ? "C'est noté dans tes points faibles." : "C'est noté."; })
          .catch(() => {
            suivi.textContent = "Résultat pas encore enregistré (réseau ?). ";
            suivi.append(bouton("Réessayer", (e) => { e.currentTarget.disabled = true; partir(); }));
          });
      };
      partir();
    }
    repos(false);
  }

  const partout = (racine) => [...(racine.matches && racine.matches("figure.schema") ? [racine] : []), ...racine.querySelectorAll("figure.schema")]
    .forEach((f) => { try { installer(f); } catch (e) { console.warn("schéma à trous :", e); } });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => partout(document), { once: true });
  else partout(document);
  // Contenu arrivé après la page, comme l'aperçu d'une note : htmx annonce chaque élément, parfois la figure elle-même
  document.addEventListener("htmx:load", (e) => { const el = e.detail && e.detail.elt; if (el && el !== document.body && el.querySelectorAll) partout(el); });
})();
