"""File des notifications sur une vraie base : anti-doublons, reprise après un arrêt, réglages de chaque admin.
Lancé seulement si CLAUNOTE_TEST_DB donne une base JETABLE (voir test_base_comptes.py)."""
import datetime as dt
import json

import pytest

from claunote import alertes, db, notifications as nt
from tests.test_alertes import cours, h
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture : base vide à chaque test)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")


def test_dernieres_notifications_de_la_page(base):
    with db.pour_compte(1):
        for i in range(3):
            db.notifier(f"edt:{i}", f"Cours annulé {i}", "c", "/agenda")
        assert [n["titre"] for n in db.notifications_recentes(2)] == ["Cours annulé 2", "Cours annulé 1"]


def test_file_reprise_apres_un_arret_en_plein_envoi(base):
    db.notifier("a:1", "A")
    db.notifier("a:2", "B")
    partie, reste = db.reserver_notifications()
    db.maj_notification(partie["id"], "envoye")
    db.notification_directe("securite:connexion:1", "Alerte", "x", "/securite")   # envoyée par le site, pas par la file
    assert db.reserver_notifications() == []      # le worker s'est arrêté ici
    assert db.reprendre_notifications() == 1
    assert [n["cle"] for n in db.reserver_notifications()] == [reste["cle"]]


def test_second_admin_coupe_les_rappels_pour_lui(base, monkeypatch):
    autre = db.creer_compte("dominique", "h", "admin", [])
    for i in (1, autre):
        with db.pour_compte(i):
            db.enregistrer_abonnement(f"https://push/{i}", "p", "a", "tel")
            nt.enregistrer_preferences({**nt.DEFAUT, "silence_debut": "00:00", "silence_fin": "00:00", "rappel": i == 1})
    recus = []
    monkeypatch.setattr(nt, "envoyer", lambda abo, charge: recus.append((abo["compte_id"], charge["titre"])))
    monkeypatch.setattr(nt, "rappel_du_jour", lambda jour: ("Rappel", "x", "/"))
    maintenant = dt.datetime.now(nt.PARIS).replace(hour=19, minute=0)
    nt._planifier_admin(maintenant)
    db.notifier("sante:x", "Alerte du serveur", "y")   # le reste arrive toujours à tous les admins
    nt.vider_file(maintenant)
    assert sorted(recus) == sorted([(1, "Rappel"), (1, "Alerte du serveur"), (autre, "Alerte du serveur")])


def test_reannulation_le_meme_jour_sonne_malgre_l_anti_doublon(base):
    """Même texte en moins de 20 h : d'habitude pas renvoyé. Annulé, rétabli, annulé de nouveau : si."""
    maintenant = dt.datetime.now(alertes.PARIS)
    j = maintenant.date()
    du, au = h(j, 0).isoformat(), h(j + dt.timedelta(days=9), 0).isoformat()
    jours = [j + dt.timedelta(days=n) for n in (3, 4, 4, 4)]
    prevus = [cours(jours[0], 8), *(cours(jours[1], hh) for hh in (8, 10, 14))]   # un cours seul, et 3 le même jour
    annules = [{**c, "annule": True} for c in prevus]
    with db.pour_compte(1):
        db.enregistrer_abonnement("https://push/1", "p", "a", "tel")
        for minutes, liste in enumerate((prevus, annules, prevus, annules)):
            alertes.suivre_cours(liste, du, au, maintenant + dt.timedelta(minutes=30 * minutes))
        # Le site et le worker voient le même changement en même temps : une seule fois
        db.etat_ecrire("pronote_cours", json.dumps({"du": du, "au": au, "cours": prevus}))
        alertes.suivre_cours(annules, du, au, maintenant + dt.timedelta(minutes=91))
        parties = db.notifications_recentes(50)[::-1]
    seul = [n for n in parties if n["titre"].endswith("RESEAUX")]
    assert [n["titre"].split(" : ")[0] for n in seul] == ["Cours annulé", "Cours rétabli", "Cours annulé"]
    assert "de nouveau, vu à" in seul[2]["corps"]
    assert [n["titre"].split(" ", 3)[2] for n in parties if n not in seul] == ["annulés", "modifiés", "annulés"]
