"""Lien iCal de Pronote (emploi du temps de secours) et pause quand Pronote bloque Claunote."""
import datetime as dt
import json

import httpx
import pytest

from claunote import db, ical, pronote

PARIS = pronote.PARIS

# Ce que Pronote exporte (lignes repliées à 75 caractères, échappements, fuseau Europe/Paris ou UTC)
ICS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//Index Education//PRONOTE//FR\r
BEGIN:VEVENT\r
UID:Cours-1\r
DTSTART;TZID=Europe/Paris:20261201T080000\r
DTEND;TZID=Europe/Paris:20261201T100000\r
SUMMARY;LANGUAGE=fr:SISR - RESEAUX - DUPONT J.\r
LOCATION;LANGUAGE=fr:B12\r
DESCRIPTION;LANGUAGE=fr:Matière : SISR - RESEAUX\\nProfesseur : DUPONT J.\\nSal\r
 le : B12\\n\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:Cours-2\r
DTSTART:20261201T130000Z\r
DTEND:20261201T150000Z\r
SUMMARY:MATHEMATIQUES - Prof. absent\r
DESCRIPTION:Matière : MATHEMATIQUES\\nProfesseur : MARTIN C.\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:Cours-3\r
DTSTART;TZID=Europe/Paris:20261202T080000\r
DTEND;TZID=Europe/Paris:20261202T120000\r
SUMMARY:CEJM\r
DESCRIPTION:Matière : CEJM\\nStatut : Dispensé\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:Vacances\r
DTSTART;VALUE=DATE:20261219\r
DTEND;VALUE=DATE:20270104\r
SUMMARY:Vacances de Noël\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:Loin\r
DTSTART;TZID=Europe/Paris:20270301T080000\r
DTEND;TZID=Europe/Paris:20270301T090000\r
SUMMARY:ANGLAIS\r
END:VEVENT\r
END:VCALENDAR\r
"""
DU = dt.datetime(2026, 11, 30, tzinfo=PARIS)
AU = DU + dt.timedelta(days=28)


def test_lire_cours_pronote():
    cours = ical.lire(ICS, DU, AU)
    assert [c["matiere"] for c in cours] == ["SISR - RESEAUX", "MATHEMATIQUES", "CEJM"]   # ni vacances, ni mars
    r, m, cejm = cours
    assert r["salle"] == "B12" and r["prof"] == "DUPONT J." and not r["annule"] and not r["dispense"]
    assert dt.datetime.fromisoformat(r["debut"]) == dt.datetime(2026, 12, 1, 8, tzinfo=PARIS)
    assert dt.datetime.fromisoformat(m["debut"]).hour == 14          # 13:00 UTC = 14:00 à Paris en hiver
    assert m["annule"] and m["statut"] == "Prof. absent" and m["prof"] == "MARTIN C."
    assert cejm["dispense"] and not cejm["annule"]


@pytest.mark.parametrize("colle, attendu", [
    ("webcal://lycee.index-education.net/pronote/ical/x.ics?icalsecurise=abc",
     "https://lycee.index-education.net/pronote/ical/x.ics?icalsecurise=abc"),
    ("  https://lycee.index-education.net/pronote/ical/x.ics  ", "https://lycee.index-education.net/pronote/ical/x.ics"),
])
def test_valider(colle, attendu):
    assert ical.valider(colle) == attendu


@pytest.mark.parametrize("colle", ["", "http://lycee.fr/x.ics", "file:///etc/passwd", "https://moi:mdp@lycee.fr/x"])
def test_valider_refuse(colle):
    with pytest.raises(ical.ErreurIcal):
        ical.valider(colle)


def test_masque_cache_le_jeton():
    assert ical.masque("https://l.index-education.net/pronote/ical/x.ics?icalsecurise=SECRET") == \
        "l.index-education.net/pronote/ical/x.ics?…"


def _client(statut=200, corps=ICS):
    return httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(statut, text=corps)))


def test_telecharger_erreurs():
    assert "BEGIN:VCALENDAR" in ical.telecharger("https://l.fr/x.ics", _client())
    with pytest.raises(ical.ErreurIcal, match="périmé"):
        ical.telecharger("https://l.fr/x.ics", _client(404))
    with pytest.raises(ical.ErreurIcal, match="pas un calendrier"):
        ical.telecharger("https://l.fr/x.ics", _client(corps="<html>Connexion</html>"))


@pytest.fixture
def etat(monkeypatch):
    valeurs = {}
    monkeypatch.setattr(db, "etat_valeur", lambda k: valeurs.get(k))
    monkeypatch.setattr(db, "etat_ecrire", lambda k, v: valeurs.pop(k, None) if v is None else valeurs.update({k: v}))
    return valeurs


def test_synchroniser_remplit_l_emploi_du_temps(etat, monkeypatch):
    from claunote import alertes
    suivis = []
    monkeypatch.setattr(alertes, "suivre_cours", lambda cours, du, au, m=None, cle="": suivis.append((len(cours), cle)))
    assert ical.synchroniser(1) is None                          # pas de lien : rien
    etat["pronote_ical"] = "https://l.fr/x.ics"
    assert ical.synchroniser(1, DU, _client()) == 2              # le cours annulé n'occupe pas de créneau
    edt = json.loads(etat["pronote_edt"])
    assert [c["matiere"] for c in edt["creneaux"]] == ["SISR - RESEAUX", "CEJM"]
    assert suivis == [(3, "ical_cours")]                         # relevé à part de celui de Pronote
    assert etat["ical_maj"] and "ical_erreur" not in etat
    with pytest.raises(ical.ErreurIcal):
        ical.synchroniser(1, DU, _client(500))
    assert "HTTP 500" in etat["ical_erreur"] and json.loads(etat["pronote_edt"])["creneaux"]   # l'ancien reste


def test_retirer_le_lien_oublie_tout(etat):
    etat.update({"pronote_ical:3": "https://l.fr/x.ics", "ical_maj:3": "x", "ical_cours:3": "{}"})
    ical.enregistrer(None, 3)
    assert etat == {}


# --- Pause quand Pronote bloque -------------------------------------------------------------

MAINTENANT = dt.datetime(2026, 11, 30, 10, 0, tzinfo=PARIS)


def test_pause_si_pronote_bloque_puis_double(etat):
    bloque = pronote.ErreurPronote("Pronote a bloqué l'adresse IP", bloque=True, statut=502)
    p = pronote.noter_echec(bloque, 1, MAINTENANT)
    assert p["jusqu"] == MAINTENANT + dt.timedelta(hours=2) and p["premiere"]
    assert pronote.pause(1, MAINTENANT + dt.timedelta(hours=1))["bloque"]
    assert pronote.pause(1, MAINTENANT + dt.timedelta(hours=2, minutes=1)) is None   # fini : un seul essai
    p = pronote.noter_echec(bloque, 1, MAINTENANT + dt.timedelta(hours=2))
    assert p["jusqu"] == MAINTENANT + dt.timedelta(hours=6) and not p["premiere"]    # 4 h cette fois
    for _ in range(6):
        p = pronote.noter_echec(bloque, 1, MAINTENANT)
    assert p["jusqu"] == MAINTENANT + pronote.PAUSE_MAX                               # 24 h au plus


def test_pause_apres_trois_echecs(etat):
    panne = pronote.ErreurPronote("Pronote est indisponible", statut=502)
    assert pronote.noter_echec(panne, 4, MAINTENANT) is None
    assert pronote.noter_echec(panne, 4, MAINTENANT) is None
    assert pronote.noter_echec(panne, 4, MAINTENANT)["jusqu"] == MAINTENANT + dt.timedelta(hours=1)
    assert "pronote_pause:4" in etat and "pronote_pause" not in etat                 # chaque compte la sienne


def test_echecs_qui_ne_comptent_pas(etat):
    assert pronote.noter_echec(pronote.ErreurPronote("Le service Pronote ne répond pas"), 1, MAINTENANT) is None
    assert pronote.noter_echec(pronote.ErreurPronote("pas connecté", statut=409), 1, MAINTENANT) is None
    assert etat == {}


def test_succes_leve_la_pause(etat):
    pronote.noter_echec(pronote.ErreurPronote("bloqué", bloque=True, statut=502), 1, MAINTENANT)
    etat["ical_cours"] = "{}"
    pronote.noter_succes(1)
    assert "pronote_pause" not in etat and "ical_cours" not in etat


def test_garde_refuse_pendant_la_pause_et_compte_les_echecs(etat, monkeypatch):
    from claunote import notifications
    prevenus = []
    monkeypatch.setattr(notifications, "pronote_bloque", lambda i, jusqu, bloque: prevenus.append(i))

    def bloque():
        raise pronote.ErreurPronote("IP suspendue", bloque=True, statut=502)
    with pytest.raises(pronote.ErreurPronote):
        pronote._garde(1, bloque)
    assert prevenus == [1] and pronote.pause(1)
    appels = []
    with pytest.raises(pronote.PronoteEnPause, match="lien iCal"):
        pronote._garde(1, lambda: appels.append(1))
    assert appels == []                                       # pendant la pause : aucun appel à Pronote
    # La pause finie, la connexion marche : relevé Pronote d'avant oublié, pause levée
    etat["pronote_pause_ip"] = json.dumps({**json.loads(etat["pronote_pause_ip"]), "jusqu": "2000-01-01T00:00+01:00"})
    etat["pronote_cours"] = "{}"
    assert pronote._garde(1, lambda: {"connecte": True}) == {"connecte": True}
    assert "pronote_cours" not in etat and not pronote.pause(1)
    # Le niveau reste (un nouveau blocage repart plus long), plus rien qui ressemble à une pause en cours
    assert set(json.loads(etat["pronote_pause_ip"])) == {"niveau", "dernier_blocage"}
    etat["pronote_cours"] = "{}"
    pronote._garde(1, lambda: {"connecte": True})
    assert etat["pronote_cours"] == "{}"                        # relevé gardé hors retour de pause


def test_client_lit_le_blocage():
    def repondre(req):
        return httpx.Response(502, json={"erreur": "Pronote a bloqué l'adresse IP", "bloque": True})
    c = pronote.Client(transport=httpx.MockTransport(repondre), compte_id=1)
    with pytest.raises(pronote.ErreurPronote) as e:
        c.synchro()
    assert e.value.bloque and e.value.statut == 502


def test_blocage_met_en_pause_tous_les_comptes(etat):
    """Pronote voit une seule IP : un compte bloqué = tous les comptes en pause."""
    pronote.noter_echec(pronote.ErreurPronote("IP suspendue", bloque=True, statut=502), 3, MAINTENANT)
    assert "pronote_pause_ip" in etat and "pronote_pause:3" not in etat
    for compte in (1, 3, 7):
        assert pronote.pause(compte, MAINTENANT + dt.timedelta(minutes=30))["bloque"]


def test_niveau_garde_trois_jours_apres_un_succes(etat):
    bloque = pronote.ErreurPronote("IP suspendue", bloque=True, statut=502)
    pronote.noter_echec(bloque, 1, MAINTENANT)
    pronote.noter_succes(1, MAINTENANT + dt.timedelta(hours=3))
    # Rebloqué le lendemain : 4 h et plus 2 h (Claunote avait déjà été bloqué)
    p = pronote.noter_echec(bloque, 1, MAINTENANT + dt.timedelta(days=1))
    assert p["jusqu"] == MAINTENANT + dt.timedelta(days=1, hours=4) and not p["premiere"]
    pronote.noter_succes(1, MAINTENANT + dt.timedelta(days=1, hours=5))
    # 3 jours sans blocage : on repart de 2 h
    p = pronote.noter_echec(bloque, 1, MAINTENANT + dt.timedelta(days=5))
    assert p["jusqu"] == MAINTENANT + dt.timedelta(days=5, hours=2) and p["premiere"]


def test_prudence_deux_jours_apres_un_blocage(etat):
    assert not pronote.prudence(MAINTENANT)
    pronote.noter_echec(pronote.ErreurPronote("IP suspendue", bloque=True, statut=502), 1, MAINTENANT)
    pronote.noter_succes(1, MAINTENANT + dt.timedelta(hours=3))
    assert pronote.prudence(MAINTENANT + dt.timedelta(days=1))
    assert not pronote.prudence(MAINTENANT + dt.timedelta(days=2, minutes=1))


def test_limite_de_claunote_ni_echec_ni_pause(etat, monkeypatch):
    def repondre(req):
        return httpx.Response(429, json={"erreur": "Claunote attend 40 s", "limite": True, "attendre": 40})
    c = pronote.Client(transport=httpx.MockTransport(repondre), compte_id=1)
    with pytest.raises(pronote.PronoteLimite) as e:
        pronote._garde(1, c.synchro)
    assert e.value.attendre == 40 and isinstance(e.value, pronote.PronoteEnPause)
    assert pronote.noter_echec(e.value, 1, MAINTENANT) is None
    assert not any(k.startswith("pronote_pause") for k in etat)


def test_retour_de_pause_oublie_les_releves_de_tous_les_comptes(etat, monkeypatch):
    """La pause de l'IP est commune : le premier compte qui repasse l'efface. Les relevés d'avant des AUTRES comptes
    aussi, sinon des changements déjà vus par le lien iCal sonnaient une deuxième fois chez eux."""
    monkeypatch.setattr(pronote, "comptes_relies", lambda: [1, 2])
    finie = json.dumps({"jusqu": "2000-01-01T00:00+01:00", "niveau": 1})
    vieux = {k: "vieux" for k in ("pronote_cours", "ical_cours", "pronote_cours:2", "ical_cours:2")}
    etat.update(vieux, pronote_pause_ip=finie)

    def relever():
        etat["pronote_cours"] = "neuf"
        return {"connecte": True}
    pronote._garde(1, relever)
    assert {k: v for k, v in etat.items() if "cours" in k} == {"pronote_cours": "neuf"}
    # Reconnexion depuis le site : la pause est levée avant la synchro, le relevé d'avant part aussi
    etat.update(vieux, pronote_pause_ip=finie)
    pronote.noter_succes(1)
    assert not any("cours" in k for k in etat)
    # Pause d'un seul compte (3 échecs) : les autres gardent leur relevé
    etat.update(vieux, **{"pronote_pause:2": finie})
    pronote.noter_succes(2)
    assert "pronote_cours" in etat and "ical_cours" in etat and "pronote_cours:2" not in etat


@pytest.mark.parametrize("adresse", ["https://[abc", "https://lycee.fr:abc/x.ics", "https://a b.fr/x.ics",
                                     "https://" + "a" * 70 + ".fr/x.ics"])
def test_lien_mal_colle_message_clair(adresse):
    with pytest.raises(ical.ErreurIcal, match="https://|mal écrit"):
        ical.telecharger(ical.valider(adresse))
