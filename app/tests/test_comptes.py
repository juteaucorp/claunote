"""Comptes : invitations de 15 min, droits par fonctionnalité, données séparées, « Tout voir », conditions."""
import datetime as dt
import re

import pytest
from fastapi.testclient import TestClient

from claunote import auth, comptes, connexions, db, disque, main
from tests.test_site import anonyme, client  # noqa: F401  (fixtures du site)
from claunote.pages import administration as pages_administration

MDP = "un-mot-de-passe-solide"


def _jeton(page: str) -> str:
    return re.search(r"[A-Z2-9]{5}(?:-[A-Z2-9]{5}){4}", page).group(0)


def _inviter(client, droits=None, role="invite"):
    data = {"role": role, "note": "Camille", "droits": droits if droits is not None else comptes.DROITS_INVITE,
            "appareil": "iPhone de Camille"}
    r = client.post("/comptes/inviter", data=data)
    assert r.status_code == 200 and "Affiché <strong>une seule fois</strong>" in r.text
    return _jeton(r.text)


def _creer(jeton, identifiant="camille", accepte="1"):
    c = TestClient(main.app)
    r = c.post("/invitation", data={"jeton": jeton, "identifiant": identifiant, "mot_de_passe": MDP,
                                    "confirmation": MDP, "accepte": accepte}, follow_redirects=False)
    return c, r


def test_droit_requis():
    assert comptes.droit_requis("/comptes") == comptes.droit_requis("/securite/debloquer", "POST") == "admin"
    assert comptes.droit_requis("/reviser/nouvelle") == comptes.droit_requis("/cartes/anki") == "reviser"
    assert comptes.droit_requis("/doc/3") == "bibliotheque"
    assert comptes.droit_requis("/doc/3/supprimer", "POST") == "organiser"
    assert comptes.droit_requis("/organiser/matieres") == "organiser"
    # ses propres appareils par Internet : tout compte connecté (la page vérifie à qui est l'appareil)
    assert comptes.droit_requis("/appareils/code", "POST") is None and comptes.droit_requis("/appareil") is None
    assert comptes.droit_requis("/compte") is None and comptes.droit_requis("/notifications") is None
    assert comptes.besoin_claude("/organiser/matieres/ia", "POST")
    # fiches, quiz, campagnes, modifications : sans forfait, elles attendent l'accord de l'admin (pas de refus)
    assert not comptes.besoin_claude("/reviser", "POST") and not comptes.besoin_claude("/revision/4/modifier", "POST")
    assert not comptes.besoin_claude("/reviser/demande", "POST") and not comptes.besoin_claude("/reviser", "GET")
    assert comptes.droit_requis("/demandes") == comptes.droit_requis("/demandes/revision/3", "POST") == "admin"


def test_jeton_lisible_et_normalise():
    j = comptes.nouveau_jeton()
    assert re.fullmatch(r"[A-Z2-9]{5}(-[A-Z2-9]{5}){4}", j)
    assert comptes.normaliser_jeton(j.lower().replace("-", " ")) == j


def test_invitation_cree_un_compte_une_seule_fois(client, faux_comptes):
    jeton = _inviter(client, ["bibliotheque", "reviser"])
    invite, r = _creer(jeton)
    assert r.status_code == 303                                      # connecté tout de suite
    k = db.compte_par_identifiant("camille")
    assert k["role"] == "invite" and k["droits"] == ["bibliotheque", "reviser", "claude_demande"]   # « Sur demande »
    assert k["conditions_version"] == comptes.CONDITIONS_VERSION    # consentement enregistré
    assert invite.get("/bibliotheque").status_code == 200
    _, r = _creer(jeton, "dominique")                                 # jeton déjà utilisé
    assert r.status_code == 403 and db.compte_par_identifiant("dominique") is None
    assert "compte_cree" in [j["type"] for j in client.journal]


def test_invitation_expiree_ou_sans_consentement(client, faux_comptes):
    jeton = _inviter(client)
    _, r = _creer(jeton, accepte="")
    assert r.status_code == 400 and "accepter les conditions" in r.text
    assert db.compte_par_identifiant("camille") is None
    for inv in faux_comptes.invitations.values():                    # 15 min passées
        inv["expire_le"] = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    _, r = _creer(jeton)
    assert r.status_code == 403 and "expiré" in r.text


def test_invitation_identifiant_et_mot_de_passe_verifies(client):
    jeton = _inviter(client)
    c = TestClient(main.app)
    r = c.post("/invitation", data={"jeton": jeton, "identifiant": "admin", "mot_de_passe": MDP,
                                    "confirmation": MDP, "accepte": "1"})
    assert r.status_code == 400 and "déjà pris" in r.text
    r = c.post("/invitation", data={"jeton": jeton, "identifiant": "camille", "mot_de_passe": "court",
                                    "confirmation": "court", "accepte": "1"})
    assert r.status_code == 400 and "12 caractères" in r.text
    _, r = _creer(jeton)                                              # le jeton n'a pas été brûlé par les erreurs
    assert r.status_code == 303


def test_jeton_devine_bloque(anonyme):
    c = TestClient(main.app)
    for _ in range(5):
        c.post("/invitation", data={"jeton": "AAAAA-AAAAA-AAAAA-AAAAA-AAAAA"})
    r = c.post("/invitation", data={"jeton": "AAAAA-AAAAA-AAAAA-AAAAA-AAAAA"})
    assert r.status_code == 429


def test_invite_ne_voit_pas_l_administration(client):
    invite, _ = _creer(_inviter(client, ["bibliotheque"]))
    for page in ("/comptes", "/securite", "/analyses", "/mise-a-jour", "/import", "/reviser", "/agenda"):
        assert invite.get(page).status_code == 403, page
    assert invite.post("/comptes/inviter", data={"role": "admin"}).status_code == 403   # pas d'auto-promotion
    assert invite.post("/comptes/2/modifier", data={"role": "admin", "actif": "1"}).status_code == 403
    page = invite.get("/").text
    assert 'id="maj-h-reviser"' not in page and 'id="maj-h-agenda"' not in page
    assert "/comptes/tout-voir" not in page and 'href="/analyses"' not in page


def test_chacun_trie_ses_imports(client, monkeypatch):
    """Ranger : un invité qui a le droit Organiser répond lui-même au tri de ses dépôts (page Import)."""
    assert comptes.droit_requis("/import") == comptes.droit_requis("/import/choix", "POST") == "organiser"
    for nom in ("import_bilan", "import_groupes", "decoupages"):
        monkeypatch.setattr(db, nom, lambda *a, **k: [])
    monkeypatch.setattr(db, "import_fichiers", lambda d, ids=None: [])
    monkeypatch.setattr(db, "sensibles", lambda decision=None, jours=30: [])
    invite, _ = _creer(_inviter(client, ["bibliotheque", "deposer", "organiser"]))
    r = invite.get("/import")
    assert r.status_code == 200 and "inbox kDrive" not in r.text   # l'inbox, c'est l'affaire de l'admin
    # « Tout voir » de l'admin : pas sur ses pages de rangement (tri, matières, dépôt), partout ailleurs oui
    admin = {"role": "admin", "tout_voir": True}
    assert comptes.tout_voir(admin, "/organiser") and comptes.tout_voir(admin, "/a-verifier")
    assert not any(comptes.tout_voir(admin, p) for p in ("/import", "/import/choix", "/organiser/matieres", "/deposer",
                                                       "/agenda", "/agenda/preparer"))   # Agenda : ses évaluations à lui
    assert not comptes.tout_voir({"role": "admin", "tout_voir": False}, "/organiser")
    assert not comptes.tout_voir({"role": "invite", "tout_voir": True}, "/organiser")


def test_sans_forfait_claude_la_fiche_attend_l_admin(client, monkeypatch):
    invite, _ = _creer(_inviter(client, ["bibliotheque", "reviser"]))
    crees = []
    monkeypatch.setattr(db, "choisir_documents", lambda *a: [7])
    monkeypatch.setattr(db, "creer_revision", lambda *a, **k: crees.append(a) or 42)
    monkeypatch.setattr(db, "demander_scan", lambda **_: None)
    r = invite.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/revision/42" and crees   # en file, pas refusée
    assert invite.post("/organiser/matieres/ia", data={}).status_code == 403            # réponse immédiate : refus
    assert invite.get("/reviser").status_code == 200
    assert invite.get("/demandes").status_code == 403                                   # la page est pour l'admin


def test_admin_dit_oui_ou_non(client, monkeypatch):
    decisions = []
    monkeypatch.setattr(db, "demandes_ia", lambda: [
        {"quoi": "revision", "id": 5, "genre": "fiche", "sujet": "VLAN", "consigne": "Fais court", "retouche": None,
         "doc_ids": [7], "niveau": "BTS1", "matiere": "Réseaux", "demande_le": None, "compte_id": 2, "auteur": "camille"}])
    monkeypatch.setattr(db, "titres_documents_tous", lambda ids: {7: "Cours VLAN"})
    monkeypatch.setattr(db, "decider_demande",
                        lambda quoi, i, oui, erreur: decisions.append((quoi, i, oui, erreur)) or {"compte_id": 2, "sujet": "VLAN"})
    notifs = []
    monkeypatch.setattr(db, "notifier_compte", lambda *a: notifs.append(a) or True)
    monkeypatch.setattr(db, "demander_scan", lambda **_: None)
    page = client.get("/demandes").text
    assert "camille" in page and "VLAN" in page and "Fais court" in page and "Cours VLAN" in page
    client.post("/demandes/revision/5", data={"reponse": "oui"})
    client.post("/demandes/revision/5", data={"reponse": "non", "raison": "trop long"})
    assert decisions[0][:3] == ("revision", 5, True)
    assert decisions[1][:3] == ("revision", 5, False) and "trop long" in decisions[1][3]
    assert len(notifs) == 1 and notifs[0][0] == 2          # seul le refus prévient tout de suite l'invité
    assert client.post("/demandes/document/5", data={"reponse": "oui"}).status_code == 400


def test_chaque_requete_travaille_pour_son_compte(client, monkeypatch):
    """La base est interrogée au nom du compte connecté (row-level security) ; « Tout voir » pour l'admin."""
    vus = []
    monkeypatch.setattr(db, "liste", lambda *a: vus.append((db.compte_actuel(), db._compte.get())) or [])
    invite, _ = _creer(_inviter(client))
    invite.get("/liste", params={"niveau": "BTS1", "matiere": "Réseaux", "type": "TP"})
    client.get("/liste", params={"niveau": "BTS1", "matiere": "Réseaux", "type": "TP"})
    assert vus[0] == (2, (2, False)) and vus[1] == (1, (1, False))
    client.post("/comptes/tout-voir", data={"actif": "1", "suite": "/liste"})
    r = client.get("/liste", params={"niveau": "BTS1", "matiere": "Réseaux", "type": "TP"})
    assert vus[-1] == (1, (1, True)) and "Revenir à mes données" in r.text
    invite.post("/comptes/tout-voir", data={"actif": "1"})            # refusé à un invité
    invite.get("/liste", params={"niveau": "BTS1", "matiere": "Réseaux", "type": "TP"})
    assert vus[-1] == (2, (2, False))


def test_admin_envoie_une_notification_de_test_aux_comptes_choisis(client, faux_comptes, monkeypatch):
    invite, _ = _creer(_inviter(client))
    _creer(_inviter(client), identifiant="lea")
    monkeypatch.setattr(db, "nb_appareils_par_compte", lambda: {2: 2, 3: 1})
    page = client.get("/comptes/2").text
    assert "Envoyer une notification de test" in page and "2 appareils abonnés" in page
    assert "aucun appareil abonné" in client.get("/comptes/1").text
    envois = []

    def faux_envoi(titre, corps, url, tag="", compte_id=None):
        envois.append((compte_id, corps, db.compte_actuel()))
        return (2, []) if compte_id == 2 else (0, [])
    monkeypatch.setattr(main.notifications, "envoyer_a_tous", faux_envoi)
    r = client.post("/comptes/notification-test", data={"comptes": ["2", "3"], "texte": "  Coucou   toi "})
    assert r.status_code == 200
    assert envois == [(2, "Coucou toi", 2), (3, "Coucou toi", 3)]   # chacun sur ses appareils, sa pastille
    assert "camille : reçue sur 2 appareils" in r.text and "lea : aucun appareil abonné" in r.text
    envois.clear()
    client.post("/comptes/notification-test", data={"comptes": ["3", "99"]})
    assert envois == [(3, pages_administration.TEXTE_TEST, 3)]                       # compte inconnu ignoré, texte par défaut
    assert client.post("/comptes/notification-test", data={}).status_code == 400
    assert invite.post("/comptes/notification-test", data={"comptes": ["1"]}).status_code == 403   # admin seul


def test_desactiver_supprimer_et_garde_fous(client, faux_comptes):
    invite, _ = _creer(_inviter(client))
    r = client.post("/comptes/2/modifier", data={"role": "invite", "droits": ["bibliotheque"], "nom": "Camille"},
                    follow_redirects=False)
    assert r.status_code == 303 and not faux_comptes.comptes[2]["actif"]
    assert invite.get("/bibliotheque", follow_redirects=False).status_code == 303   # déconnecté
    r = client.post("/connexion", data={"utilisateur": "camille", "mot_de_passe": MDP})
    assert "désactivé" in TestClient(main.app).post(
        "/connexion", data={"utilisateur": "camille", "mot_de_passe": MDP}).text
    # pas d'admin qui se retire ses droits, pas de suppression du compte d'origine
    assert client.post("/comptes/1/modifier", data={"role": "invite", "actif": "1"}).status_code == 400
    assert client.post("/comptes/1/supprimer", data={"confirmation": "admin"}).status_code == 400
    assert client.post("/comptes/2/supprimer", data={"confirmation": "autre"}).status_code == 400
    assert client.post("/comptes/2/supprimer", data={"confirmation": "camille"}, follow_redirects=False).status_code == 303
    # Supprimé : plus de connexion, mais ses données restent tant que la personne ne demande pas de les effacer
    k = faux_comptes.comptes[2]
    assert k["supprime_le"] and not k["actif"]
    page = client.get("/comptes").text
    assert "Comptes supprimés (1)" in page and "Effacer ses données" in page
    # Plus aucune action dessus (ni réactivation, ni lien de mot de passe), sauf l'effacement
    assert client.post("/comptes/2/modifier", data={"role": "invite", "actif": "1"}).status_code == 404
    assert client.post("/comptes/2/mot-de-passe").status_code == 404
    assert not faux_comptes.comptes[2]["actif"]
    assert client.post("/comptes/2/effacer", data={"confirmation": "camille"}).status_code == 400
    assert 2 in faux_comptes.comptes
    r = client.post("/comptes/2/effacer", data={"confirmation": "effacer camille"}, follow_redirects=False)
    assert r.status_code == 303 and 2 not in faux_comptes.comptes


def test_effacer_seulement_un_compte_supprime(client, faux_comptes):
    _creer(_inviter(client))
    assert client.post("/comptes/2/effacer", data={"confirmation": "effacer camille"}).status_code == 404
    assert 2 in faux_comptes.comptes


def test_lien_de_nouveau_mot_de_passe(client, faux_comptes):
    _creer(_inviter(client))
    r = client.post("/comptes/2/mot-de-passe")
    assert "Lien de nouveau mot de passe pour « camille »" in r.text
    jeton = _jeton(r.text)
    c = TestClient(main.app)
    assert "choisis ton nouveau mot de passe" in c.get("/invitation", params={"jeton": jeton}).text
    r = c.post("/invitation", data={"jeton": jeton, "mot_de_passe": "nouveau-mot-de-passe",
                                    "confirmation": "nouveau-mot-de-passe"}, follow_redirects=False)
    assert r.status_code == 303
    assert TestClient(main.app).post("/connexion", data={"utilisateur": "camille", "mot_de_passe": "nouveau-mot-de-passe"},
                                     follow_redirects=False).status_code == 303


def test_nouvelles_conditions_a_accepter(client, faux_comptes, monkeypatch):
    monkeypatch.setattr(comptes, "CONDITIONS_VERSION", "2099-01-01")
    comptes.oublier()
    r = client.get("/bibliotheque", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/conditions"
    assert "ont changé" in client.get("/conditions").text
    assert client.post("/conditions", data={"accepte": "1"}, follow_redirects=False).status_code == 303
    assert faux_comptes.comptes[1]["conditions_version"] == "2099-01-01"
    assert client.get("/bibliotheque").status_code == 200


def test_pages_juridiques_publiques(anonyme):
    for page, mot in (("/conditions", "non commercial"), ("/tes-donnees", "CNIL")):
        r = TestClient(main.app).get(page)
        assert r.status_code == 200 and mot in r.text and "conseil juridique" in r.text


def test_disque(monkeypatch):
    for cle in ("le", "valeur"):   # rien de faux ne reste en cache pour les tests suivants
        monkeypatch.setitem(disque._cache, cle, disque._cache.get(cle))
    def faux(go_libres, total=40):
        monkeypatch.setattr(disque, "mesurer", lambda chemin="/": {"total": total * disque.GO, "utilise": 0,
                                                                   "libre": go_libres * disque.GO})
        disque._cache["le"] = float("-inf")
        return disque.etat()
    assert faux(30)["niveau"] == "ok"
    assert faux(10)["niveau"] == "juste"
    assert faux(4)["niveau"] == "attention" and disque.a_signaler(disque.etat())
    assert faux(1)["niveau"] == "critique"
    assert faux(30, total=1000)["niveau"] == "attention"     # moins de 10 % libres


def test_chacun_relie_son_pronote(client, monkeypatch):
    """Chaque compte avec « Agenda » relie SON Pronote : le service reçoit son numéro de compte."""
    from claunote import pronote
    appels = []

    class Faux:
        def __init__(self, *a, compte_id=None, **k):
            self.compte = compte_id or pronote.compte_courant()

        def etat(self):
            return {"connecte": False}

        def connexion_identifiants(self, url, identifiant, mdp):
            appels.append(("connexion", self.compte))

        def deconnexion(self):
            appels.append(("deconnexion", self.compte))

    monkeypatch.setattr(pronote, "Client", Faux)
    monkeypatch.setattr(pronote, "synchroniser", lambda *a, **k: {"connecte": True, "evenements": 0})
    invite, _ = _creer(_inviter(client, ["agenda"]))
    r = invite.post("/agenda/connexion", data={"url": "http://10.0.0.1", "identifiant": "x", "mot_de_passe": "y"})
    assert r.status_code == 200 and "Rien que pour toi" in invite.get("/agenda").text
    invite.post("/agenda/deconnexion")
    client.post("/agenda/deconnexion")
    assert [a[0] for a in appels] == ["connexion", "deconnexion", "deconnexion"]
    assert appels[0][1] == appels[1][1] != 1 and appels[2][1] == 1
    assert not comptes.peut({"role": "invite", "droits": ["bibliotheque"], "actif": True}, "agenda")
    assert comptes.droit_requis("/agenda/connexion", "POST") == "agenda"
    assert pronote.Client is Faux and "agenda" in comptes.DROITS_INVITE
    # Sans « Réviser » : pas de bouton Préparer, et la route refuse (la révision créée lui serait fermée)
    assert 'action="/agenda/preparer"' not in invite.get("/agenda").text
    assert invite.post("/agenda/preparer", data={"ev_id": "cours:x"}).status_code == 403


def test_invite_voit_les_cours_publics_en_lecture_seule(client, monkeypatch):
    invite, _ = _creer(_inviter(client, ["bibliotheque"]))
    monkeypatch.setattr(db, "bibliotheque_partagee", lambda: [
        {"niveau": "BTS1", "matiere": "Réseau", "type": "cours", "n": 3, "auteurs": ["admin"]}])
    monkeypatch.setattr(db, "liste_partagee", lambda n, m, t: [
        {"id": 9, "titre": "VLAN", "nom": "vlan.pdf", "chapitre": None, "date_doc": None, "auteur": "admin"}])
    page = invite.get("/bibliotheque").text
    assert "Cours publics des autres" in page and "Lecture seule" in page and "/partages/liste?niveau=BTS1" in page
    assert "/bibliotheque/visibilite" not in page.split("Cours publics des autres")[1]    # pas de bouton Public / Privé
    assert "Demander l'accès" not in page and "acces-cours" not in page          # fonction retirée
    liste = invite.get("/partages/liste", params={"niveau": "BTS1", "matiere": "Réseau", "type": "cours"}).text
    assert 'href="/partages/doc/9"' in liste and 'href="/doc/9"' not in liste and "lecture seule" in liste
    icone = liste.split('class="doux ligne-icone">')[1].split("</svg>")[0]
    assert "<path" in icone   # nom d'icône inconnu : dessin vide
    # L'admin aussi voit les cours publics des autres comptes dans son onglet Cours
    assert "Cours publics des autres" in client.get("/bibliotheque").text


def test_invite_se_sert_des_partages_sur_reviser_et_le_chat():
    invite = {"id": 2, "role": "invite"}
    assert comptes.lit_les_partages(invite, "/demander") and comptes.lit_les_partages(invite, "/demander/message/3")
    assert comptes.lit_les_partages(invite, "/reviser/nouvelle") and comptes.lit_les_partages(invite, "/reviser", "POST")
    assert comptes.lit_les_partages(invite, "/campagne", "POST") and comptes.lit_les_partages(invite, "/reviser/lancer", "POST")
    assert not comptes.lit_les_partages(invite, "/reviser") and not comptes.lit_les_partages(invite, "/revision/4/modifier", "POST")
    assert not comptes.lit_les_partages(invite, "/organiser") and not comptes.lit_les_partages(invite, "/bibliotheque")
    assert not comptes.lit_les_partages({"id": 1, "role": "admin"}, "/demander")   # l'admin : comme avant


def test_plus_de_demande_d_acces_a_tous_les_cours(client):
    invite, _ = _creer(_inviter(client, ["bibliotheque"]))
    assert invite.post("/acces-cours/demander").status_code in (404, 405)
    assert client.post("/demandes/acces/2", data={"reponse": "oui"}).status_code in (400, 404, 405, 422)
    assert "Accès à tous les cours" not in client.get("/demandes").text


def test_forfait_claude_a_trois_niveaux(client, monkeypatch):
    assert comptes.avec_forfait(["reviser", "claude"], "demande") == ["reviser", "claude_demande"]
    assert comptes.avec_forfait(["reviser"], "autonomie") == ["reviser", "claude"]
    assert comptes.avec_forfait(["reviser", "claude_demande"], "aucun") == ["reviser"]
    assert comptes.niveau_forfait({"role": "admin", "droits": []}) == "autonomie"
    assert comptes.niveau_forfait({"role": "invite", "droits": ["claude_demande"]}) == "demande"
    assert comptes.niveau_forfait({"role": "invite", "droits": []}) == "aucun"
    page = client.get("/comptes/inviter").text
    assert "En autonomie" in page and "Sur demande" in page and 'name="forfait"' in page
    assert 'value="claude"' not in page and 'value="claude_demande"' not in page   # plus des cases à cocher
    page = client.get("/comptes/1").text   # un admin : une phrase au lieu de cases grisées
    assert "tous les droits" in page and 'name="forfait"' not in page and 'name="droits"' not in page
    client.post("/comptes/inviter", data={"role": "invite", "droits": ["bibliotheque", "reviser"], "forfait": "aucun"})
    invite, _ = _creer(_inviter(client, ["bibliotheque", "reviser"]), "dominique")
    k = db.compte_par_identifiant("dominique")
    client.post(f"/comptes/{k['id']}/modifier", data={"role": "invite", "droits": ["bibliotheque", "reviser"],
                                                      "actif": "1", "forfait": "aucun"})
    assert db.compte_par_identifiant("dominique")["droits"] == ["bibliotheque", "reviser"]
    comptes.oublier()
    r = invite.post("/reviser", data={"genre": "fiche", "niveau_matiere": "BTS1|Réseaux"})
    assert r.status_code == 403 and "forfait Claude" in r.text                      # « Aucun » : refusé tout de suite
    client.post(f"/comptes/{k['id']}/modifier", data={"role": "invite", "droits": ["bibliotheque", "reviser"],
                                                      "actif": "1", "forfait": "autonomie"})
    assert db.compte_par_identifiant("dominique")["droits"] == ["bibliotheque", "reviser", "claude"]


def test_migration_invites_sur_demande(faux_comptes, monkeypatch):
    etat = {}
    monkeypatch.setattr(db, "etat_valeur", lambda cle: etat.get(cle))
    monkeypatch.setattr(db, "etat_ecrire", lambda cle, v: etat.__setitem__(cle, v))
    a = faux_comptes.creer_compte("camille", "h", "invite", ["reviser"])
    b = faux_comptes.creer_compte("dominique", "h", "invite", ["reviser", "claude"])
    comptes.migrer_forfait()
    assert faux_comptes.comptes[a]["droits"] == ["reviser", "claude_demande"]
    assert faux_comptes.comptes[b]["droits"] == ["reviser", "claude"] and faux_comptes.comptes[1]["droits"] == []
    faux_comptes.comptes[a]["droits"] = ["reviser"]                 # l'admin choisit « Aucun » ensuite
    comptes.migrer_forfait()                                         # une seule fois : son choix reste
    assert faux_comptes.comptes[a]["droits"] == ["reviser"]


def test_fil_par_defaut_reserve_a_l_admin():
    assert comptes.droit_requis("/actualites/defaut", "POST") == "admin"
    assert comptes.droit_requis("/actualites/suivre-defaut", "POST") == "actualites"


IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.1 Mobile/15E148 Safari/604.1")


def test_appareil_lisible():
    from claunote import connexions
    assert connexions.systeme_navigateur(IPHONE) == "iPhone · Safari"
    assert connexions.systeme_navigateur(IPHONE.replace(" Safari/604.1", "").replace("Version/18.1 ", "")) == "iPhone · appli"
    assert connexions.systeme_navigateur("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like "
                                         "Gecko) Chrome/131.0 Safari/537.36 Edg/131.0") == "Windows · Edge"
    assert connexions.systeme_navigateur("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0 Mobile "
                                         "Safari/537.36") == "Android · Chrome"
    assert connexions.systeme_navigateur("Mozilla/5.0 (Macintosh; Intel Mac OS X 14.6; rv:132.0) Gecko/20100101 "
                                         "Firefox/132.0") == "Mac · Firefox"
    assert connexions.systeme_navigateur("") == "appareil inconnu"
    maintenant = dt.datetime(2026, 11, 30, 18, tzinfo=dt.timezone.utc)
    assert connexions.depuis(maintenant - dt.timedelta(seconds=20), maintenant) == "à l'instant"
    assert connexions.depuis(maintenant - dt.timedelta(minutes=12), maintenant) == "il y a 12 min"
    assert connexions.depuis(maintenant - dt.timedelta(hours=3), maintenant) == "il y a 3 h"
    assert connexions.depuis(maintenant - dt.timedelta(hours=30), maintenant) == "hier"
    assert connexions.depuis(maintenant - dt.timedelta(days=5), maintenant) == "il y a 5 jours"
    assert connexions.depuis(None) == ""
    assert connexions.en_ligne(maintenant - dt.timedelta(minutes=2), maintenant)
    assert not connexions.en_ligne(maintenant - dt.timedelta(minutes=6), maintenant) and not connexions.en_ligne(None)


def test_admin_voit_la_derniere_connexion_et_activite(client, faux_comptes):
    jeton = _inviter(client)
    page = client.get("/comptes").text
    invite = TestClient(main.app, headers={"User-Agent": IPHONE})
    r = invite.post("/invitation", data={"jeton": jeton, "identifiant": "camille", "mot_de_passe": MDP,
                                         "confirmation": MDP, "accepte": "1"}, follow_redirects=False)
    assert r.status_code == 303
    k = faux_comptes.comptes[2]
    assert k["connecte_le"] and k["vu_le"] and k["connexion_appareil"] == "iPhone · Safari · VPN"
    assert "Actif maintenant" in client.get("/comptes").text
    page = client.get("/comptes/2").text
    assert "Actif maintenant</dt>" in page and "Dernière connexion" in page and "Dernière activité" not in page
    assert "iPhone · Safari · VPN" in page and "● en ligne" in page
    # l'activité est notée au plus une fois par minute, sans repasser par le mot de passe
    avant = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    k.update(vu_le=avant, connecte_le=avant)
    invite.get("/")
    assert k["vu_le"] == avant   # moins d'une minute depuis la connexion : rien d'écrit
    main.connexions._dernier_ecrit.clear()
    invite.get("/")
    assert k["vu_le"] > avant and k["connecte_le"] == avant   # activité, pas une nouvelle connexion
    page = client.get("/comptes/2").text
    assert "01/01/2026 01:00" in page   # heure de Paris


def test_resume_montre_la_derniere_activite_pas_le_vieux_mot_de_passe(client, faux_comptes):
    """Bug signalé : une session dure 30 jours, la page disait « Dernière connexion : il y a 8 jours »
    pour des comptes qui avaient ouvert le site le jour même."""
    _creer(_inviter(client))
    maintenant = dt.datetime.now(dt.timezone.utc)
    faux_comptes.comptes[2].update(connecte_le=maintenant - dt.timedelta(days=8), connexion_appareil="Mac · Safari · VPN",
                                   vu_le=maintenant - dt.timedelta(hours=3), vu_appareil="iPhone · appli · par Internet (iPhone de Camille)")
    page = client.get("/comptes").text
    resume = page.split('id="compte-2"')[1].split("</a>")[0]
    assert "Vu il y a 3 h" in resume and "iPhone de Camille" in resume
    assert "il y a 8 jours" not in resume and "● en ligne" not in resume
    assert "il y a 8 jours" in client.get("/comptes/2").text   # la vraie dernière connexion reste dans le détail


def test_derniere_fois_prend_le_plus_recent():
    t1 = dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc)
    t2 = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
    assert connexions.derniere_fois({"connecte_le": t1, "connexion_appareil": "A", "vu_le": t2, "vu_appareil": "B"}) == \
        {"quand": t2, "appareil": "B"}
    # compte d'avant la dernière activité : la connexion seule
    assert connexions.derniere_fois({"connecte_le": t2, "connexion_appareil": "A", "vu_le": None}) == {"quand": t2, "appareil": "A"}
    assert connexions.derniere_fois({"connecte_le": None, "vu_le": None}) is None


def test_activite_notee_chaque_minute():
    """Avec 5 min entre deux écritures et « en ligne » = moins de 5 min, un compte actif clignotait hors ligne."""
    assert connexions.ACTIVITE_S <= 60 < connexions.EN_LIGNE_S


def test_compte_jamais_connecte(client, faux_comptes):
    _creer(_inviter(client))
    faux_comptes.comptes[2].update(connecte_le=None, vu_le=None, connexion_appareil=None, vu_appareil=None)
    assert "Jamais connecté" in client.get("/comptes").text
    page = client.get("/comptes/2").text
    assert "<strong>Jamais connecté</strong>" in page and "ne s'est encore jamais connecté" in page


def test_voir_en_tant_que_ne_compte_pas_comme_activite(client, faux_comptes):
    _creer(_inviter(client))
    faux_comptes.comptes[2].update(vu_le=None)
    main.connexions._dernier_ecrit.clear()
    assert client.post("/comptes/2/apercu", follow_redirects=False).status_code == 303
    client.get("/")
    assert faux_comptes.comptes[2]["vu_le"] is None


def test_ranger_ses_matieres_ignore_tout_voir():
    """Chaque formulaire de la page Matières part vers une adresse où l'admin ne touche que ses propres données."""
    import pathlib
    import re
    pages = pathlib.Path(comptes.__file__).parent / "templates"
    adresses = {a for f in ("matieres.html", "_matieres_ia.html")
                for a in re.findall(r'(?:action|formaction|hx-post)="(/[^"?]+)"', (pages / f).read_text(encoding="utf-8"))}
    assert "/organiser/reorganiser" in adresses and "/organiser/formation" in adresses
    admin = {"role": "admin", "tout_voir": True}
    assert [a for a in sorted(adresses) if comptes.tout_voir(admin, a)] == []
def test_fin_d_acces_ne_ferme_pas_le_dernier_admin_dehors(client, faux_comptes):
    for jour in ("2020-01-01", "2099-01-01"):   # tout de suite, ou le jour venu
        r = client.post("/comptes/1/acces", data={"actif": "1", "expire_le": jour})
        assert r.status_code == 400 and "sans fin d&#39;accès" in r.text and not db.compte(1)["expire_le"]
    # Un autre admin : oui, tant qu'il en reste un sans date ; lui ne peut plus enlever l'admin d'origine
    i = faux_comptes.creer_compte("dominique", auth.hacher(MDP), "admin", [])
    faux_comptes.comptes[i]["conditions_version"] = comptes.CONDITIONS_VERSION
    client.post(f"/comptes/{i}/acces", data={"actif": "1", "expire_le": "2099-01-01"})
    assert db.compte(i)["expire_le"] and db.nb_admins_actifs(sauf=1) == 0
    autre = TestClient(main.app)
    autre.post("/connexion", data={"utilisateur": "dominique", "mot_de_passe": MDP})
    assert autre.post("/comptes/1/acces", data={"actif": ""}).status_code == 400 and db.compte(1)["actif"]
    assert autre.post("/comptes/1/acces", data={"actif": "1", "expire_le": "2098-01-01"}).status_code == 400
    # Sa propre fiche s'enregistre toujours : sa date ne change pas
    r = autre.post(f"/comptes/{i}/modifier", data={"role": "admin", "actif": "1", "nom": "Dom", "expire_le": "2099-01-01"},
                   follow_redirects=False)
    assert r.status_code == 303 and db.compte(i)["nom"] == "Dom"


def test_fiche_d_un_admin_garde_ses_droits_d_invite(client, faux_comptes):
    i = faux_comptes.creer_compte("dominique", auth.hacher(MDP), "admin", ["bibliotheque", "reviser", "claude"])
    client.post(f"/comptes/{i}/modifier", data={"role": "admin", "actif": "1", "nom": "Dom"})
    client.post(f"/comptes/{i}/modifier", data={"role": "invite", "actif": "1", "nom": "Dom"})
    assert db.compte(i)["role"] == "invite" and db.compte(i)["droits"] == ["bibliotheque", "reviser", "claude"]


def test_longueur_du_mot_de_passe_annoncee(client):
    page = client.get("/compte").text
    assert f"({comptes.MDP_MIN} caractères minimum)" in page and page.count(f'minlength="{comptes.MDP_MIN}"') == 2


def test_textes_sur_un_compte_supprime(client, monkeypatch):
    """Supprimé : données gardées, contenu public redevenu privé ; effacé sur demande, fichiers compris (db.supprimer_compte)."""
    _creer(_inviter(client))
    assert comptes.PUBLIC_APRES_SUPPRESSION in client.get("/comptes/2").text
    client.post("/comptes/2/supprimer", data={"confirmation": "camille"})
    for chemin in ("/tes-donnees", "/comptes"):
        page = client.get(chemin).text
        assert comptes.PUBLIC_APRES_SUPPRESSION in page and "corbeille" in page and "copie de sauvegarde sur kDrive" not in page
    assert "part avec lui" not in client.get("/tes-donnees").text
    monkeypatch.setenv("STOCKAGE", "les_deux")                 # la copie sur kDrive, elle, n'est jamais effacée
    assert all("copie de sauvegarde sur kDrive" in client.get(c).text for c in ("/tes-donnees", "/comptes"))
