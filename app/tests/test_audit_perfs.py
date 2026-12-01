"""Audit fluidité et performances : régressions (Actualités côté serveur, rafraîchissement invisible et gestes côté page)."""
import re
import threading
import time
from pathlib import Path

from claunote import actualites, db

APP = Path(__file__).resolve().parent.parent / "claunote"
BASE = (APP / "templates" / "base.html").read_text()
GESTES = (APP / "static" / "gestes.js").read_text()
ANIMATIONS = (APP / "static" / "animations.js").read_text()
SW = (APP / "static" / "sw.js").read_text()


# --- « Revoir ton cours » : une recherche plein texte par notion, gardée en mémoire ----------------------

def _compteur(monkeypatch, resultats=None):
    appels = []

    def recherche(q, limite=30):
        appels.append((q, db._compte.get()))
        return (resultats or {}).get(q, [])
    monkeypatch.setattr(db, "recherche", recherche)
    return appels


def test_cours_lies_ne_refait_pas_la_recherche_a_chaque_affichage(monkeypatch):
    appels = _compteur(monkeypatch, {"VLAN": [{"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}]})
    with db.pour_compte(1):
        assert actualites.cours_lies(["VLAN", "DNS", "VLAN", None]) == {"VLAN": {"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}}
        # Rafraîchissement invisible (20 s), page suivante : plus aucune recherche, même pour une notion sans cours
        assert actualites.cours_lies(["VLAN", "DNS"])["VLAN"]["id"] == 5
    assert [q for q, _ in appels] == ["VLAN", "DNS"]


def test_cours_lies_chaque_compte_ses_cours(monkeypatch):
    appels = _compteur(monkeypatch, {"VLAN": [{"id": 5, "titre": "TP VLAN", "nom": "tp.pdf"}]})
    with db.pour_compte(1):
        actualites.cours_lies(["VLAN"])
    with db.pour_compte(2):
        actualites.cours_lies(["VLAN"])
    with db.pour_compte(1), db.partages():
        actualites.cours_lies(["VLAN"])
    assert [c for _, c in appels] == [(1, False), (2, False), (1, False)]
    assert len(appels) == 3   # jamais le cours d'un autre compte servi depuis la mémoire


def test_cours_lies_vieux_montre_tout_de_suite_puis_refait_en_arriere_plan(monkeypatch):
    fini = threading.Event()
    vus = []

    def recherche(q, limite=30):
        vus.append(db._compte.get())
        fini.set()
        return [{"id": 9, "titre": "Nouveau cours", "nom": "n.pdf"}]
    monkeypatch.setattr(db, "recherche", recherche)
    cle = (((1, False), False), "VLAN")
    actualites._COURS[cle] = (time.monotonic() - actualites.COURS_FRAIS - 1, {"id": 5, "titre": "Ancien", "nom": "a.pdf"})
    with db.pour_compte(1):
        assert actualites.cours_lies(["VLAN"])["VLAN"]["id"] == 5   # la page n'attend pas
    assert fini.wait(5)
    for _ in range(50):
        if actualites._COURS[cle][1]["id"] == 9:
            break
        time.sleep(0.02)
    assert actualites._COURS[cle][1]["id"] == 9
    assert vus == [(1, False)]   # refait au nom du même compte


def test_cours_lies_panne_de_recherche_sans_casser_la_page(monkeypatch):
    def panne(q, limite=30):
        raise RuntimeError("base coupée")
    monkeypatch.setattr(db, "recherche", panne)
    assert actualites.cours_lies(["VLAN"]) == {}
    assert not actualites._COURS   # rien de faux gardé : réessayé au prochain affichage


# --- Rafraîchissement invisible (base.html) ---------------------------------------------------------------

def test_liste_deroulante_sans_selected_ne_bloque_pas_le_rafraichissement():
    # Les filtres d'Actualités (<select> sans option « selected ») passaient pour « modifiés » : la page ne se
    # mettait jamais à jour toute seule
    assert "c.selectedIndex !== choixParDefaut(c)" in BASE


def test_contenu_remplace_previent_les_gestes():
    i = BASE.index("zone.innerHTML = nouvelle.innerHTML")
    assert 'new CustomEvent("claunote:contenu"' in BASE[i:i + 900]
    assert 'addEventListener("claunote:contenu"' in GESTES
    # Toutes les listes du jour (une par jour), et jamais deux fois le même article
    assert 'querySelectorAll("ul.actus")' in GESTES
    assert ":not(.glissable-x)" in GESTES


def test_tirer_pour_actualiser_cede_au_glisser_de_cote():
    tirer = GESTES[GESTES.index("function tirer()"):]
    assert "Math.abs(e.touches[0].clientX - x0) > Math.abs(dy)" in tirer


def test_squelette_pas_montre_si_le_clic_est_annule():
    # Onglet Actualités touché sur Actualités : geste.js remonte en haut (preventDefault) ; le squelette ne doit pas
    # remplacer les articles pendant 20 s
    assert re.search(r"setTimeout\(\(\) => \{ if \(!e\.defaultPrevented\) partir\(a\); \}, 0\)", ANIMATIONS)


def test_service_worker_oublie_les_anciennes_versions_des_scripts():
    assert "u.pathname === url.pathname && u.search !== url.search" in SW
