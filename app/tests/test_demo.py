"""Copie de démonstration (tests/demo) : rien ne sort de cette machine, et seule une base jetable d'ici est effacée."""
import pytest

from tests.demo import graine, lancer


@pytest.mark.parametrize("evenement, arguments", [
    ("socket.connect", (None, ("2001:db8::1", 80, 0, 0))), ("socket.sendto", (None, ("192.0.2.1", 53))),
    ("socket.getaddrinfo", ("127.exemple.fr", 443, 0, 0, 0)), ("socket.gethostbyname", ("exemple.fr",)),
    ("subprocess.Popen", ("claude", ["claude", "-p"], None, None)),
    ("subprocess.Popen", ("/usr/bin/env", ["env", "/opt/bin/claude"], None, None))])
def test_rien_ne_sort_de_la_machine(evenement, arguments):
    with pytest.raises(OSError, match="copie de démonstration"):
        lancer._sans_internet(evenement, arguments)


def test_cette_machine_reste_joignable():
    for hote in ("localhost", "127.0.0.1", "::1", "", None, b"127.0.0.1"):
        lancer._sans_internet("socket.getaddrinfo", (hote, 5432, 0, 0, 0))
    lancer._sans_internet("socket.connect", (None, "/var/run/postgresql/.s.PGSQL.5432"))
    lancer._sans_internet("subprocess.Popen", ("git", ["git", "log"], None, None))


@pytest.mark.parametrize("url, bonne", [
    ("postgresql://u@localhost/x_test", True), ("postgresql://u@127.0.0.1:5499/x_demo", True), ("postgresql:///x_test_gw0", True),
    ("postgresql://u@localhost/claunote", False), ("postgresql://u@127.exemple.fr/x_test", False),
    ("postgresql://u@localhost/x_test?host=exemple.fr", False), ("postgresql://u@localhost/x_test?hostaddr=192.0.2.1", False)])
def test_seule_une_base_jetable_d_ici_est_effacee(url, bonne):
    if bonne:
        return graine.verifier(url)
    with pytest.raises(SystemExit):
        graine.verifier(url)
