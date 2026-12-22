"""Contre-contrôle des menus revus, sur une vraie base : ce qui était faux dans un cas limite."""
import datetime as dt
import json

import pytest

from claunote import db
from claunote.emploi_du_temps import PARIS
from tests.demo import parcours
from tests.test_base_comptes import URL, base  # noqa: F401  (fixture)
from tests.test_base_routes_droits import demo  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not URL, reason="CLAUNOTE_TEST_DB non défini (base PostgreSQL jetable)")

MINUTE = (lambda m: m.hour * 60 + m.minute)(dt.datetime.now(PARIS))
MINUIT = pytest.mark.skipif(not 45 <= MINUTE <= 1415, reason="cours à cheval sur minuit")


def poser_edt(*creneaux):
    """Emploi du temps de l'admin, par le lien iCal ; créneau = (matière, début, fin, extra) en minutes autour de maintenant."""
    m = dt.datetime.now(PARIS)
    iso = lambda n: (m + dt.timedelta(minutes=n)).isoformat()  # noqa: E731
    db.etat_ecrire("pronote_ical", "https://exemple.test/x.ics")
    db.etat_ecrire("pronote_edt", json.dumps({"du": iso(-1440), "au": iso(1440 * 10), "creneaux": [
        {"matiere": n, "debut": iso(a), "fin": iso(b), "genre": "lesson", "dispense": False, **x} for n, a, b, x in creneaux]}))
    return m


@MINUIT
def test_deux_cours_a_la_meme_heure_le_plus_long_n_est_pas_fini(demo):  # noqa: F811
    """TP de 8 h à 12 h et cours de 8 h à 10 h : à 11 h, on est en TP, la journée n'est pas finie."""
    m = poser_edt(("RESEAUX", -20, 20, {}), ("CEJM", -20, -5, {}), ("ANGLAIS", 1440, 1500, {}))
    with parcours.client("admin") as c:
        page = c.get("/agenda?vue=emploi-du-temps").text
    carte = page.split('aria-label="Aujourd\'hui"')[1].split("</section>")[0]
    assert "Maintenant" in carte and "Cours terminés" not in carte
    assert f'data-jour="{m.date().isoformat()}"\n      aria-selected="true"' in page


@MINUIT
def test_deux_cours_a_la_fois_scolarite_et_nouvelle_note_disent_le_meme(demo):  # noqa: F811
    poser_edt(("RESEAUX", -40, 20, {}), ("CEJM", -10, 20, {}), ("ANGLAIS", 1440, 1500, {}))
    with parcours.client("admin") as c:
        carte = c.get("/agenda").text.split('aria-label="Aujourd\'hui"')[1].split("</section>")[0]
        note = c.get("/notes/nouvelle").text
    assert "CEJM" in carte and 'value="Cours de CEJM du' in note
