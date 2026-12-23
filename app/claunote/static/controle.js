// Garder la main sur l'appli : chaque action se confirme dans l'interface, se voit, et se défait.
// 1. Feuille de confirmation maison (au lieu de la fenêtre grise du navigateur, qui affiche l'adresse du site) :
//    tout formulaire ou bouton avec data-confirmer="Question ? Détail." la montre avant d'envoyer ;
//    data-bouton="Supprimer" nomme le bouton d'action (sinon déduit du verbe de la question).
//    En script : window.demander(texte, {bouton, danger}) → Promise<bool>, window.confirmerEnvoi(e, texte) dans un
//    gestionnaire « submit ».
// 2. Message après une action (« Note supprimée · Annuler ») : posé par le serveur dans le cookie claunote_fait
//    (main._fait), lu ici une fois puis effacé. Annuler = envoyer l'adresse donnée. Ctrl/⌘+Z fait pareil sur ordinateur.
// 3. Un formulaire envoyé deux fois de suite (double toucher) ne part qu'une fois.
(() => {
  // ── 1. Feuille de confirmation ──
  const VERBES_DANGER = /^(supprimer|retirer|effacer|déconnecter|couper|éteindre|remplacer|tout effacer|annuler cette)/i;
  const verbe = (texte) => {
    const m = /^([A-ZÀ-Ýa-zà-ÿ'’-]+)/.exec(texte.trim());
    return m ? m[1] : "";
  };
  let ouverte = null;

  const demander = (texte, o = {}) => new Promise((resoudre) => {
    if (ouverte) ouverte.close("non");
    const depart = document.activeElement;
    const coupe = texte.indexOf("?");
    const titre = coupe > 0 ? texte.slice(0, coupe + 1) : texte;
    const detail = coupe > 0 ? texte.slice(coupe + 1).trim() : "";
    const v = verbe(texte);
    const danger = o.danger ?? VERBES_DANGER.test(texte.trim());
    let bouton = o.bouton;
    if (!bouton) bouton = /^annuler cette demande/i.test(texte) ? "Annuler la demande"
      : (v && VERBES_DANGER.test(v) && v.length < 14) ? v : "Continuer";
    const garder = o.garder || (/^annuler/i.test(bouton) ? "Garder" : "Annuler");

    const d = document.createElement("dialog");
    d.className = "confirmation";
    d.setAttribute("aria-labelledby", "confirmation-titre");
    const corps = document.createElement("div");
    corps.className = "confirmation-corps";
    const t = document.createElement("p");
    t.className = "confirmation-titre"; t.id = "confirmation-titre"; t.textContent = titre;
    corps.append(t);
    if (detail) { const p = document.createElement("p"); p.className = "confirmation-detail"; p.textContent = detail; corps.append(p); }
    const actions = document.createElement("div");
    actions.className = "confirmation-actions";
    const oui = document.createElement("button");
    oui.type = "button"; oui.className = danger ? "danger-plein" : "principal"; oui.textContent = bouton;
    const non = document.createElement("button");
    non.type = "button"; non.className = "confirmation-garder"; non.textContent = garder;
    actions.append(oui, non);   // en colonne sur téléphone (action en haut, comme iOS), côte à côte sur ordinateur
    d.append(corps, actions);
    document.body.append(d);
    ouverte = d;
    oui.addEventListener("click", () => d.close("oui"));
    non.addEventListener("click", () => d.close("non"));
    d.addEventListener("click", (e) => { if (e.target === d) d.close("non"); });   // toucher à côté = garder
    d.addEventListener("close", () => {
      ouverte = null;
      resoudre(d.returnValue === "oui");
      // Refusé depuis un menu ••• (il se referme, son bouton va être caché) : le focus revient au bouton du menu
      const menu = d.returnValue !== "oui" && depart && depart.closest && depart.closest("details[data-menu]");
      if (menu) setTimeout(() => {
        const a = document.activeElement;
        if (a === document.body || menu.contains(a) || d.contains(a)) menu.querySelector("summary").focus();
      });
      d.classList.add("sortie");
      setTimeout(() => d.remove(), 200);
    });
    if (d.showModal) d.showModal(); else { resoudre(window.confirm(texte)); d.remove(); return; }
    non.focus();   // l'action qui détruit n'est jamais celle par défaut (Entrée ou Espace = garder)
    window.haptique && window.haptique(false);
  });
  window.demander = demander;

  const soumettre = (form, bouton) => {
    form._confirme = true;
    if (form.requestSubmit) { bouton && bouton.form === form ? form.requestSubmit(bouton) : form.requestSubmit(); return; }
    if (bouton && bouton.name) {   // vieux Safari : le bouton cliqué voyage dans un champ caché
      const c = document.createElement("input");
      c.type = "hidden"; c.name = bouton.name; c.value = bouton.value; form.append(c);
    }
    form.submit();
  };

  window.confirmerEnvoi = (e, texte, o = {}) => {
    const form = e.target;
    if (form._confirme) { form._confirme = false; return true; }
    e.preventDefault();
    const bouton = e.submitter;
    demander(texte, o).then((ok) => { if (ok) soumettre(form, bouton); });
    return false;
  };

  // Avant tout autre gestionnaire (capture) : le formulaire ne part qu'après « oui »
  document.addEventListener("submit", (e) => {
    const form = e.target, b = e.submitter;
    const source = b && b.dataset.confirmer ? b : form.dataset && form.dataset.confirmer ? form : null;
    if (!source) return;
    if (form._confirme) { form._confirme = false; return; }
    e.preventDefault();
    e.stopImmediatePropagation();
    demander(source.dataset.confirmer, { bouton: source.dataset.bouton || undefined,
                                         danger: source.dataset.danger ? source.dataset.danger === "1" : undefined })
      .then((ok) => { if (ok) soumettre(form, b); });
  }, true);
  // Un lien ou un bouton hors formulaire avec data-confirmer (rare) : même feuille
  document.addEventListener("click", (e) => {
    const el = e.target.closest && e.target.closest("a[data-confirmer], button[data-confirmer]:not([type=submit]):not(form button)");
    if (!el || el._confirme) { if (el) el._confirme = false; return; }
    e.preventDefault(); e.stopImmediatePropagation();
    demander(el.dataset.confirmer, { bouton: el.dataset.bouton || undefined }).then((ok) => {
      if (!ok) return;
      el._confirme = true; el.click();
    });
  }, true);

  // ── 3. Pas de double envoi : un deuxième toucher pendant que la page suivante arrive ne renvoie pas le formulaire ──
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (e.defaultPrevented || !e.submitter || (form.method || "").toLowerCase() !== "post"
        || form.hasAttribute("hx-post") || form.hasAttribute("data-telechargement") || form.target === "_blank") return;
    const maintenant = Date.now();
    if (form._envoye && maintenant - form._envoye < 4000) { e.preventDefault(); return; }
    form._envoye = maintenant;
  });
  // Retour arrière (page gardée en cache) : les formulaires redeviennent utilisables
  addEventListener("pageshow", (e) => { if (e.persisted) document.querySelectorAll("form").forEach((f) => { f._envoye = 0; }); });

  // ── 2. Message après une action, avec « Annuler » ──
  const lire = () => {
    const m = document.cookie.match(/(?:^|;\s*)claunote_fait=([^;]*)/);
    if (!m) return null;
    document.cookie = "claunote_fait=; Max-Age=0; path=/; SameSite=Strict";
    try { return JSON.parse(decodeURIComponent(m[1].replace(/^"|"$/g, ""))); } catch (_) { return null; }
  };
  let minuterie = null, actuel = null;
  const fermer = () => {
    if (!actuel) return;
    const el = actuel; actuel = null;
    el.classList.remove("visible");
    setTimeout(() => el.remove(), 260);
  };
  const annulerAction = (url) => {
    const f = document.createElement("form");
    f.method = "post"; f.action = url; f.hidden = true;
    document.body.append(f);
    f.submit();
  };
  const montrer = (fait) => {
    if (!fait || !fait.t) return;
    fermer();
    const el = document.createElement("div");
    el.className = "retour-action";
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
    const coche = document.createElement("span");
    coche.className = "retour-action-coche"; coche.setAttribute("aria-hidden", "true");
    const texte = document.createElement("span");
    texte.className = "retour-action-texte"; texte.textContent = fait.t;
    el.append(coche, texte);
    if (fait.a && /^\/supprimes\/\d+\/restaurer$/.test(fait.a)) {   // seulement nos adresses d'annulation
      const b = document.createElement("button");
      b.type = "button"; b.className = "retour-action-annuler"; b.textContent = "Annuler";
      b.title = "Annuler (Ctrl+Z ou ⌘Z)";
      b.addEventListener("click", () => { b.disabled = true; texte.textContent = "On remet…"; annulerAction(fait.a); });
      el.append(b);
      el.dataset.annuler = fait.a;
    }
    const x = document.createElement("button");
    x.type = "button"; x.className = "retour-action-fermer"; x.setAttribute("aria-label", "Fermer"); x.textContent = "×";
    x.addEventListener("click", fermer);
    el.append(x);
    document.body.append(el);
    actuel = el;
    requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add("visible")));
    const duree = fait.a ? 9000 : 3500;   // le temps de changer d'avis quand on peut annuler
    const lancer = () => { clearTimeout(minuterie); minuterie = setTimeout(fermer, duree); };
    lancer();
    el.addEventListener("pointerenter", () => clearTimeout(minuterie));
    el.addEventListener("pointerleave", lancer);
    el.addEventListener("focusin", () => clearTimeout(minuterie));
  };
  window.montrerFait = (texte, annuler) => montrer({ t: texte, a: annuler || null });
  document.addEventListener("keydown", (e) => {
    if (!actuel || !actuel.dataset.annuler || e.key.toLowerCase() !== "z" || !(e.ctrlKey || e.metaKey) || e.shiftKey) return;
    if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
    e.preventDefault();
    const b = actuel.querySelector(".retour-action-annuler");
    b && b.click();
  });
  const demarrer = () => montrer(lire());
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", demarrer); else demarrer();
  addEventListener("pageshow", (e) => { if (e.persisted) demarrer(); });
})();
