// Gestes au doigt (et à la souris) de Claunote, animés avec Anime.js :
//   1. flashcards à glisser (→ Bien, ← À revoir, ↑ Facile, ↓ Difficile)
//   2. Actualités : glisser un article (→ lu, ← favori)
//   3. À vérifier : glisser un document sur une matière pour le ranger
//   4. Tirer la page vers le bas pour l'actualiser (Actualités, Agenda)
// Ce sont des fonctions, pas des décorations : ils marchent aussi quand l'appareil demande moins d'animations
// (les mouvements sont alors instantanés).
(() => {
  const A = window.anime;
  if (!A || typeof A.animate !== "function" || typeof A.spring !== "function") return;
  const calme = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  const bouger = (cible, params) => A.animate(cible, calme ? { ...params, duration: 0, ease: "linear" } : params);
  const ressort = (bounce = 0.4, duration = 450) => (calme ? "linear" : A.spring({ bounce, duration }));
  const vibrer = () => { try { navigator.vibrate && navigator.vibrate(8); } catch (_) {} };
  const nettoyer = (el, props = ["transform", "opacity"]) => () => props.forEach((p) => el.style.removeProperty(p));

  // Un glisser qui a bougé ne doit pas aussi « cliquer » (ouvrir un lien, retourner la carte) ; nos propres clics
  // (bouton de note, favori) ne sont pas « de confiance » et passent
  let avaler = 0;
  document.addEventListener("click", (e) => {
    if (e.isTrusted && Date.now() - avaler < 400) { e.preventDefault(); e.stopPropagation(); avaler = 0; }
  }, true);

  // Suivi d'un doigt : appelle bouge(dx, dy) et lache(dx, dy, vitesse) ; « axe » verrouille la direction
  // (« x » : le défilement vertical de la page reste au navigateur) ; une fonction le choisit à chaque geste.
  // annule : le système a pris le doigt (appel, geste d'iOS, défilement), le geste n'est pas un choix
  function suivre(el, { axe: choixAxe = null, depart = () => true, bouge, lache, seuil = 8 }) {
    el.addEventListener("pointerdown", (e) => {
      if (e.button || !depart(e)) return;
      const axe = typeof choixAxe === "function" ? choixAxe(e) : choixAxe;
      const x0 = e.clientX, y0 = e.clientY, t0 = performance.now();
      let actif = false, refuse = false, dx = 0, dy = 0, dernier = [x0, y0, t0], vitesse = [0, 0];
      const mouvement = (ev) => {
        if (ev.pointerId !== e.pointerId || refuse) return;
        dx = ev.clientX - x0; dy = ev.clientY - y0;
        if (!actif) {
          if (Math.hypot(dx, dy) < seuil) return;
          if (axe === "x" && Math.abs(dx) < Math.abs(dy) * 1.3) { refuse = true; return; }
          actif = true;
          try { el.setPointerCapture(e.pointerId); } catch (_) {}
        }
        const t = performance.now();
        if (t - dernier[2] > 0) vitesse = [(ev.clientX - dernier[0]) / (t - dernier[2]), (ev.clientY - dernier[1]) / (t - dernier[2])];
        dernier = [ev.clientX, ev.clientY, t];
        bouge(dx, axe === "x" ? 0 : dy, ev);
      };
      const fin = (ev) => {
        if (ev.pointerId !== e.pointerId) return;
        window.removeEventListener("pointermove", mouvement);
        window.removeEventListener("pointerup", fin);
        window.removeEventListener("pointercancel", fin);
        if (actif) { avaler = Date.now(); lache(dx, axe === "x" ? 0 : dy, vitesse, ev.type === "pointercancel"); }
      };
      window.addEventListener("pointermove", mouvement);
      window.addEventListener("pointerup", fin);
      window.addEventListener("pointercancel", fin);
    });
  }

  // ── 1. Flashcards à glisser ──
  function flashcards() {
    const carte = document.querySelector(".flashcard");
    const reponse = document.getElementById("reponse");
    if (!carte || !reponse || !document.querySelector(".notes-carte")) return;
    const bouton = (n) => document.querySelector(`.notes-carte button.n${n}`);
    const choix = [
      { n: 4, texte: "Bien", classe: "bien", test: (dx, dy) => dx > 90 && Math.abs(dx) > Math.abs(dy) },
      { n: 0, texte: "À revoir", classe: "revoir", test: (dx, dy) => dx < -90 && Math.abs(dx) > Math.abs(dy) },
      { n: 5, texte: "Facile", classe: "facile", test: (dx, dy) => dy < -90 && Math.abs(dy) >= Math.abs(dx) },
      { n: 3, texte: "Difficile", classe: "difficile", test: (dx, dy) => dy > 90 && Math.abs(dy) >= Math.abs(dx) },
    ].filter((c) => bouton(c.n));
    const tampon = document.createElement("span");
    tampon.className = "tampon-carte";
    tampon.setAttribute("aria-hidden", "true");
    carte.append(tampon);
    carte.classList.add("glissable");
    const aide = document.createElement("p");
    aide.className = "doux aide-glisser";
    carte.after(aide);
    // Carte plus haute que la place libre : le doigt vers le haut ou le bas fait défiler la réponse (il notait
    // « Facile » sans qu'on l'ait lue) ; il reste → et ←, et les boutons pour les autres notes
    let haute = false;
    const mesurer = () => {
      const dessus = [...document.querySelectorAll("header, .notes-carte, nav.onglets")].reduce((h, el) => h + el.offsetHeight, 0);
      haute = carte.offsetHeight > innerHeight - dessus;
      carte.classList.toggle("haute", haute);
      aide.textContent = "Retourne la carte, puis glisse : → Bien · ← À revoir" + (haute ? "" : " · ↑ Facile · ↓ Difficile");
    };
    mesurer();
    if (window.ResizeObserver) new ResizeObserver(mesurer).observe(carte);
    addEventListener("resize", mesurer);
    let vu = null;
    suivre(carte, {
      axe: (e) => (haute && e.pointerType !== "mouse" ? "x" : null),
      depart: (e) => !e.target.closest("a, input, textarea, select"),
      bouge(dx, dy) {
        carte.style.transform = `translate(${dx}px, ${dy}px) rotate(${dx / 18}deg)`;
        const c = reponse.open && choix.find((x) => x.test(dx * 1.4, dy * 1.4));
        tampon.textContent = c ? c.texte : "";
        tampon.className = "tampon-carte" + (c ? " " + c.classe : "");
        tampon.style.opacity = c ? Math.min(1, Math.max(Math.abs(dx), Math.abs(dy)) / 110) : 0;
        if (c && c !== vu) vibrer();
        vu = c;
      },
      lache(dx, dy, [vx, vy], annule) {
        const c = !annule && reponse.open && choix.find((x) => x.test(dx + vx * 120, dy + vy * 120));
        if (!c) {
          // Pas assez loin (ou carte pas encore retournée : elle se retourne)
          bouger(carte, { translateX: 0, translateY: 0, rotate: 0, ease: ressort(0.5, 500), onComplete: nettoyer(carte) });
          tampon.style.opacity = 0;
          if (!annule && !reponse.open) reponse.open = true;
          return;
        }
        const loin = Math.max(innerWidth, innerHeight);
        const ux = c.n === 4 ? 1 : c.n === 0 ? -1 : dx / 400, uy = c.n === 5 ? -1 : c.n === 3 ? 1 : dy / 400;
        tampon.style.opacity = 1;
        vibrer();
        bouger(carte, { translateX: dx + ux * loin, translateY: dy + uy * loin, rotate: dx / 18 + ux * 20, opacity: 0.4,
                        duration: 320, ease: "inQuad", onComplete: () => bouton(c.n).click() });
      },
    });
  }

  // ── 2. Actualités : glisser un article ──
  function actualites() {
    // Une liste par jour (ul.actus) : toutes, pas seulement celle d'aujourd'hui
    document.querySelectorAll("ul.actus").forEach(glisserArticles);
  }
  const glisses = new WeakSet();   // gestes déjà posés : deux fois, « Favori » s'annulait lui-même
  function glisserArticles(liste) {
    liste.querySelectorAll(":scope > li[id^='a']").forEach((li) => {
      li.classList.add("glissable-x");   // retirée par le rafraîchissement invisible, qui garde l'élément et ses gestes
      if (glisses.has(li)) return;
      glisses.add(li);
      let fond = null;
      suivre(li, {
        axe: "x",
        // Au doigt seulement : à la souris, glisser sert à sélectionner le texte de l'article
        depart: (e) => e.pointerType !== "mouse" && !e.target.closest("button, audio, video, input"),
        bouge(dx) {
          if (!fond) {
            fond = document.createElement("div");
            fond.className = "fond-geste";
            fond.innerHTML = '<span class="g-lu">✓ Lu</span><span class="g-favori">★ Favori</span>';
            Object.assign(fond.style, { top: li.offsetTop + "px", height: li.offsetHeight + "px" });
            liste.append(fond);
          }
          const lu = li.querySelector(".marquer-lu");
          fond.dataset.sens = dx > 0 ? "lu" : "favori";
          fond.classList.toggle("pret", Math.abs(dx) > 80 && (dx < 0 || !!lu));
          li.style.transform = `translateX(${dx > 0 && !lu ? dx * 0.3 : dx}px)`;
        },
        lache(dx, _dy, [vx], annule) {
          const lu = li.querySelector(".marquer-lu"), favori = li.querySelector(".favori");
          const loin = dx + vx * 100;
          const action = annule ? null : loin > 80 && lu ? lu : loin < -80 && favori ? favori : null;
          if (action) { vibrer(); action.click(); }
          const f = fond; fond = null;
          bouger(li, { translateX: 0, ease: ressort(0.35, 450), onComplete: () => { nettoyer(li)(); if (f) f.remove(); } });
          if (action === favori && favori) bouger(favori, { scale: [1.6, 1], rotate: [-30, 0], ease: ressort(0.6, 500) });
        },
      });
    });
  }

  // ── 3. À vérifier : glisser un document sur une matière ──
  function aVerifier() {
    const formulaires = [...document.querySelectorAll("form.classer")];
    if (!formulaires.length) return;
    const toutes = [...document.querySelectorAll("#matieres option")].map((o) => o.value).filter(Boolean);
    formulaires.forEach((form) => {
      const carte = form.closest(".carte");
      if (!carte || carte.querySelector(".poignee")) return;
      const poignee = document.createElement("button");
      poignee.type = "button";
      poignee.className = "poignee";
      poignee.title = "Glisser sur une matière pour ranger";
      poignee.setAttribute("aria-label", "Glisser sur une matière pour ranger");
      poignee.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="9" cy="6" r="1.6"/><circle cx="15" cy="6" r="1.6"/><circle cx="9" cy="12" r="1.6"/><circle cx="15" cy="12" r="1.6"/><circle cx="9" cy="18" r="1.6"/><circle cx="15" cy="18" r="1.6"/></svg><span>Glisser</span>';
      carte.classList.add("avec-poignee");
      carte.prepend(poignee);
      let fantome = null, quai = null, survol = null;
      suivre(poignee, {
        seuil: 4,
        bouge(dx, dy, ev) {
          if (!fantome) {
            const r = carte.getBoundingClientRect();
            fantome = carte.cloneNode(true);
            fantome.classList.add("fantome-glisse");
            Object.assign(fantome.style, { width: r.width + "px", left: r.left + "px", top: r.top + "px" });
            document.body.append(fantome);
            carte.classList.add("en-glisse");
            const propose = form.querySelector("[name=matiere]").value.trim();
            const noms = [...new Set([propose, ...toutes].filter(Boolean))].slice(0, 10);
            quai = document.createElement("div");
            quai.className = "quai-matieres verre";
            quai.innerHTML = '<span class="doux">Dépose sur une matière</span>';
            noms.forEach((nom, i) => {
              const b = document.createElement("span");
              b.className = "matiere-cible" + (i === 0 && propose ? " proposee" : "");
              b.textContent = nom; b.dataset.matiere = nom;
              quai.append(b);
            });
            document.body.append(quai);
            bouger(quai, { translateY: [80, 0], opacity: [0, 1], ease: ressort(0.35, 420) });
            bouger(fantome, { scale: 0.55, rotate: -3, duration: 180, ease: "outQuad" });
            vibrer();
          }
          fantome.style.translate = `${dx}px ${dy}px`;
          const sous = document.elementFromPoint(ev.clientX, ev.clientY);
          const cible = sous && sous.closest(".matiere-cible");
          if (cible !== survol) {
            if (survol) survol.classList.remove("survol");
            if (cible) { cible.classList.add("survol"); vibrer(); }
            survol = cible;
          }
        },
        lache(_dx, _dy, _v, annule) {
          const cible = !annule && survol;
          const f = fantome, q = quai;
          fantome = quai = survol = null;
          carte.classList.remove("en-glisse");
          if (q) bouger(q, { translateY: 80, opacity: 0, duration: 220, ease: "inQuad", onComplete: () => q.remove() });
          if (!cible) {
            if (f) bouger(f, { translate: "0px 0px", scale: 1, rotate: 0, opacity: 0, duration: 260, ease: "outQuad", onComplete: () => f.remove() });
            return;
          }
          // Le document « tombe » dans la matière, puis la carte se retire et les autres remontent
          const rc = cible.getBoundingClientRect(), rf = f.getBoundingClientRect();
          bouger(f, { translate: `${parseFloat(f.style.translate) + rc.left + rc.width / 2 - (rf.left + rf.width / 2)}px ${(f.style.translate.split(" ")[1] ? parseFloat(f.style.translate.split(" ")[1]) : 0) + rc.top + rc.height / 2 - (rf.top + rf.height / 2)}px`,
                      scale: 0.05, opacity: 0, duration: 380, ease: "inBack", onComplete: () => f.remove() });
          form.querySelector("[name=matiere]").value = cible.dataset.matiere;
          ranger(form, carte);
        },
      });
    });
  }
  async function ranger(form, carte) {
    try {
      const r = await fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin" });
      if (!r.ok) throw new Error(r.status);
    } catch (_) { form.submit(); return; }
    // Les cartes suivantes remontent en douceur à la place de celle qui part
    const suivantes = [];
    for (let s = carte.nextElementSibling; s; s = s.nextElementSibling) suivantes.push([s, s.getBoundingClientRect().top]);
    carte.remove();
    suivantes.forEach(([s, avant]) => {
      const d = avant - s.getBoundingClientRect().top;
      if (d) bouger(s, { translateY: [d, 0], ease: ressort(0.25, 520), onComplete: nettoyer(s) });
    });
    // Compteur « À confirmer » à jour
    const compteur = document.querySelector(".entete-section .compteur");
    if (compteur && /^\d+$/.test(compteur.textContent.trim())) compteur.textContent = Math.max(0, +compteur.textContent - 1);
  }

  // ── 4. Tirer pour actualiser ──
  function tirer() {
    const page = location.pathname;
    if (!(page === "/actualites" || page.startsWith("/agenda")) || !matchMedia("(pointer: coarse)").matches) return;
    const zone = document.getElementById("contenu");
    if (!zone) return;
    const ind = document.createElement("div");
    ind.className = "tirer";
    // Comme sur iPhone : une petite roue à 12 traits qui se remplit en tirant, puis tourne pendant l'actualisation
    ind.setAttribute("aria-hidden", "true");
    const roue = document.createElement("span");
    roue.className = "roue-tirer";
    const traits = Array.from({ length: 12 }, (_, i) => {
      const t = document.createElement("i");
      t.style.transform = `rotate(${i * 30}deg)`;
      roue.append(t);
      return t;
    });
    ind.append(roue);
    zone.before(ind);
    const remplir = (p) => traits.forEach((t, i) => { t.style.opacity = p * 12 > i ? "" : "0"; });
    const SEUIL = 80;
    let y0 = null, x0 = 0, dy = 0, enCours = false, decide = false;
    const remettre = () => {
      ind.classList.remove("pret");
      ind.style.opacity = 0;   // la roue s'efface tout de suite, sans repasser sur ce qui est au-dessus
      bouger([zone, ind], { translateY: 0, ease: ressort(0.3, 420), onComplete: nettoyer(zone) });
    };
    document.addEventListener("touchstart", (e) => {
      if (enCours || window.scrollY > 0 || e.touches.length > 1 || e.target.closest("input, textarea, select, .feuille")) { y0 = null; return; }
      y0 = e.touches[0].clientY; x0 = e.touches[0].clientX; dy = 0; decide = false;
    }, { passive: true });
    document.addEventListener("touchmove", (e) => {
      if (y0 === null) return;
      dy = e.touches[0].clientY - y0;
      // Un article glissé de côté (lu / favori) en haut de page ne tire pas aussi la page vers le bas
      if (!decide) {
        // Safari décide du défilement au premier mouvement : on le retient dès le début (sinon plus rien ne s'annule)
        if (Math.hypot(e.touches[0].clientX - x0, dy) <= 8) { if (dy > 0 && window.scrollY <= 0) e.preventDefault(); return; }
        decide = true;
        if (Math.abs(e.touches[0].clientX - x0) > Math.abs(dy)) { y0 = null; return; }
      }
      // Tirée puis remontée au-delà du départ : la page revient en place (elle restait décalée)
      if (dy <= 0 || window.scrollY > 0) { if (dy < 0) { y0 = null; if (zone.style.transform) remettre(); } return; }
      e.preventDefault();
      const tire = Math.min(140, dy * 0.45);
      zone.style.transform = ind.style.transform = `translateY(${tire}px)`;
      ind.style.opacity = Math.min(1, tire / 40);
      const pret = dy * 0.45 >= SEUIL * 0.5;
      remplir(Math.min(1, (dy * 0.45) / (SEUIL * 0.5)));
      if (pret && !ind.classList.contains("pret")) vibrer();
      ind.classList.toggle("pret", pret);
    }, { passive: false });
    // Doigt pris par le système (appel, geste d'iOS) : touchcancel, jamais touchend ; la page restait décalée
    document.addEventListener("touchcancel", () => {
      if (y0 === null) return;
      y0 = null;
      remettre();
    }, { passive: true });
    document.addEventListener("touchend", async () => {
      if (y0 === null) return;
      y0 = null;
      const pret = ind.classList.contains("pret");
      if (!pret) {
        ind.style.opacity = 0;   // la roue s'efface tout de suite, sans repasser sur ce qui est au-dessus
      bouger([zone, ind], { translateY: 0, ease: ressort(0.3, 420), onComplete: nettoyer(zone) });
        return;
      }
      enCours = true;
      ind.classList.add("tourne");
      bouger([zone, ind], { translateY: 52, ease: ressort(0.15, 380) });
      try {
        if (page === "/actualites") await fetch("/actualites/relever", { method: "POST", credentials: "same-origin" });
      } catch (_) {}
      try { sessionStorage.setItem("claunote-sans-entree", "1"); } catch (_) {}
      setTimeout(() => location.reload(), 350);
    });
  }

  const depart = () => { flashcards(); actualites(); aVerifier(); tirer(); };
  // Rafraîchissement invisible (base.html) : le contenu a été remplacé, les nouveaux articles et documents
  // reçoivent leurs gestes (sans ça, plus rien ne glissait après la première mise à jour)
  document.addEventListener("claunote:contenu", () => { actualites(); aVerifier(); });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", depart, { once: true });
  else depart();
})();
