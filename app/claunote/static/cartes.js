// Flashcards à la main (templates/_carte_formulaire.html) : saisie en série sans recharger la page.
//   Ajouter ─► POST /cartes/nouvelle (JSON) ─► champs vidés, curseur au recto, carte listée dessous
//   réseau coupé, session expirée ─► rien n'est vidé ; le brouillon est aussi gardé sur l'appareil (localStorage)
// Le renvoi d'une carte déjà arrivée n'en crée pas deux : le serveur reconnaît la même carte (db.ajouter_carte).
(() => {
  if (window.CarteMain) return;   // formulaire inclus deux fois dans une page
  const meta = document.querySelector('meta[name="claunote-compte"]');   // absent en « Voir en tant que »
  const CLE = meta ? `claunote-carte-${meta.content}` : null;
  const garder = (v) => { if (CLE) try { v ? localStorage.setItem(CLE, JSON.stringify(v)) : localStorage.removeItem(CLE); } catch (_) {} };
  const garde = () => { try { return JSON.parse(CLE && localStorage.getItem(CLE)); } catch (_) { return null; } };

  function brancher(form) {
    if (form._carte) return form._carte;
    const recto = form.elements.recto, verso = form.elements.verso, etat = form.querySelector(".etat-carte");
    const bouton = form.querySelector("button.principal"), zone = form.querySelector(".cartes-ajoutees");
    const inverser = form.querySelector("[data-inverser]"), matiere = form.elements.matiere;
    const dire = (texte, souci) => { etat.textContent = texte; etat.classList.toggle("alerte", !!souci); };
    const plein = () => !!(recto.value.trim() || verso.value.trim());
    const suivre = () => { inverser.hidden = !plein(); garder(plein() ? { recto: recto.value, verso: verso.value } : null); };
    const remplir = (r, v) => { recto.value = r; verso.value = v; suivre(); };
    let envoi = false, telechargement = null;

    form.addEventListener("input", (e) => { if (e.target === recto || e.target === verso) { dire(""); suivre(); } });
    inverser.addEventListener("click", () => { remplir(verso.value, recto.value); recto.focus(); });
    if (matiere) {
      const autre = form.querySelector("[data-autre-matiere]");
      const montrer = () => { autre.hidden = matiere.value !== "__autre__"; autre.querySelector("input").required = !autre.hidden; };
      matiere.addEventListener("change", () => { montrer(); if (!autre.hidden) autre.querySelector("input").focus(); });
      montrer();
    }
    form.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); form.requestSubmit(bouton); }
    });

    function lister(carte) {
      zone.hidden = false;
      const li = document.createElement("li"), corps = document.createElement("span"), fin = document.createElement("span");
      corps.className = "corps"; corps.textContent = carte.recto;
      fin.className = "fin";
      const b = document.createElement("button");
      b.type = "button"; b.className = "petit"; b.textContent = "Supprimer";
      b.setAttribute("aria-label", `Supprimer la carte « ${carte.recto.slice(0, 60)} »`);
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          const r = await fetch(`/cartes/${carte.id}/supprimer`, { method: "POST", headers: { Accept: "application/json" } });
          if (!r.ok && r.status !== 404) throw new Error(r.status);
          const d = r.ok && !r.redirected ? await r.json() : {};
          li.remove(); zone.hidden = !zone.querySelector("li");
          window.montrerFait && window.montrerFait("Carte supprimée", d.annuler);
          recto.focus();
        } catch (_) { b.disabled = false; dire("La carte n'a pas pu être supprimée : réessaie.", true); }
      });
      fin.append(b); li.append(corps, fin);
      zone.querySelector("ul").prepend(li);
    }

    form.addEventListener("submit", async (e) => {
      if (e.defaultPrevented) return;   // « Voir en tant que » : lecture seule
      e.preventDefault();
      if (envoi) return;
      envoi = true; bouton.disabled = true;
      const donnees = new FormData(form), r0 = recto.value, v0 = verso.value;
      recto.focus();   // tout de suite, dans le geste : sur iPhone le clavier reste ouvert
      try {
        const r = await fetch(form.action, { method: "POST", body: donnees, headers: { Accept: "application/json" } });
        if (r.redirected) { dire("Ta session a expiré. Ta carte est gardée sur cet appareil : reconnecte-toi, puis rouvre « Nouvelle carte ».", true); return; }
        const d = await r.json().catch(() => ({}));
        if (!r.ok) {
          const pourquoi = typeof d.detail === "string" ? d.detail : `erreur ${r.status}`;
          dire(`Carte pas ajoutée : ${pourquoi}. Ton texte est toujours là.`, true); return;
        }
        if (recto.value === r0 && verso.value === v0) remplir("", "");   // tu écrivais déjà la suivante : on n'efface rien
        dire(d.texte);
        if (!d.deja) lister(d);
        form.dispatchEvent(new CustomEvent("carte:ajoutee", { bubbles: true, detail: d }));
        clearTimeout(telechargement);   // après la série : les cartes gardées pour réviser sans réseau
        telechargement = setTimeout(() => window.HorsLigne && HorsLigne.telecharger(true), 5000);
      } catch (_) {
        dire("Pas de réseau : ta carte n'est pas encore ajoutée. Ton texte est gardé sur cet appareil, appuie de nouveau sur Ajouter quand le réseau revient.", true);
      } finally { envoi = false; bouton.disabled = false; form._envoye = 0; }
    });

    form._carte = { recto, verso, remplir, plein, dire, brouillon() {
      const b = garde();
      if (!b || plein()) return false;
      remplir(b.recto || "", b.verso || ""); dire("Ton brouillon est revenu."); return true;
    } };
    return form._carte;
  }

  window.CarteMain = { brancher };
  const demarrer = () => {
    document.querySelectorAll("form[data-carte-main]").forEach((f) => {
      const k = brancher(f);
      if (!f.closest("dialog")) { k.brouillon(); if (matchMedia("(pointer: fine)").matches) k.recto.focus(); }
    });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", demarrer); else demarrer();
})();
