"""PDF (WeasyPrint) et schémas (Graphviz) fabriqués à partir d'un texte écrit par un compte (note, révision) :
le serveur n'y va chercher ni une adresse du réseau ni un fichier du disque."""
import http.server
import subprocess
import threading

import pytest

from claunote import pdf, schemas


def test_ressources_permises_dans_un_pdf():
    assert pdf.ressource_permise(pdf.LOGO)                              # le logo du site
    assert pdf.ressource_permise("data:image/png;base64,iVBORw0KGgo=")  # image embarquée
    assert not pdf.ressource_permise("http://127.0.0.1:8080/")
    assert not pdf.ressource_permise("https://exemple.fr/x.png")
    assert not pdf.ressource_permise("ftp://exemple.fr/x.png")
    assert not pdf.ressource_permise("file:///etc/passwd")
    assert not pdf.ressource_permise(pdf.LOGO.replace("static/logo.svg", "static/../db.py"))
    assert not pdf.ressource_permise(pdf.LOGO.replace("static/logo.svg", "static%2F..%2Fdb.py"))
    assert not pdf.ressource_permise("relatif.png")


@pytest.fixture
def serveur():
    """Petit serveur local qui note chaque adresse demandée."""
    vues = []

    class Gestion(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            vues.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    s = http.server.HTTPServer(("127.0.0.1", 0), Gestion)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", vues
    s.shutdown()


def test_pdf_d_une_note_ne_charge_rien_du_reseau(serveur):
    """Une note « ![](http://service-interne/…) » : le PDF se fait, sans que le serveur appelle l'adresse."""
    pytest.importorskip("weasyprint")
    url, vues = serveur
    note = {"titre": "Piège", "contenu": f"![a]({url}/note)\n\n![b](file:///etc/hostname)\n\n![c](../../db.py)",
            "matiere": None, "niveau": None}
    assert pdf.note_pdf(note).startswith(b"%PDF")
    rev = {"sujet": "Piège", "genre": "resume", "statut": "pret", "contenu": f"![x]({url}/revision)", "reperes": {}}
    assert pdf.revision_pdf(rev, {}).startswith(b"%PDF")
    assert vues == []


def test_graphviz_sans_fichiers_ni_secrets(monkeypatch):
    """Un schéma qui ouvrirait un fichier du disque est refusé sans lancer Graphviz ; Graphviz ne reçoit pas .env."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("KDRIVE_TOKEN", "secret")
    vus = []

    def faux_run(cmd, **kw):
        vus.append(kw["env"])
        return subprocess.CompletedProcess(cmd, 1, b"", b"")

    monkeypatch.setattr(schemas, "graphviz_present", lambda: True)
    monkeypatch.setattr(schemas.subprocess, "run", faux_run)
    schemas.dot_en_svg.cache_clear()
    for piege in ('digraph { a [image="/etc/secret.png"] }', 'digraph { a [shapefile="/x"] }',
                  'digraph { graph [imagepath="/"] }', 'digraph { a [label=<<TABLE><TR><TD><IMG SRC="/x"/></TD></TR></TABLE>>] }'):
        assert schemas.dot_en_svg(piege) is None
    assert vus == []
    schemas.dot_en_svg("digraph { a -> b }")
    schemas.dot_en_svg.cache_clear()
    assert len(vus) == 1 and "DATABASE_URL" not in vus[0] and "KDRIVE_TOKEN" not in vus[0] and "PATH" in vus[0]


def test_graphviz_attribut_deguise_refuse(monkeypatch):
    """Le nom d'un attribut qui lit un fichier, écrit autrement (guillemets, morceaux collés, commentaire, ligne
    coupée) : toujours refusé sans lancer Graphviz. Un schéma qui parle d'image dans une étiquette passe."""
    vus = []
    monkeypatch.setattr(schemas, "graphviz_present", lambda: True)
    monkeypatch.setattr(schemas.subprocess, "run", lambda cmd, **kw: vus.append(kw) or subprocess.CompletedProcess(cmd, 1, b"", b""))
    schemas.dot_en_svg.cache_clear()
    for piege in ('digraph { a ["image"="/etc/secret.png"] }', 'digraph { a [<image>="/x"] }',
                  'digraph { a ["ima" + "ge"="/x"] }', 'digraph { a [image/* c */="/x"] }',
                  'digraph { a ["ima\\\nge"="/x"] }', 'digraph { node ["shapefile" = "/x"] }',
                  'digraph { a ["ima"/**/+/**/"ge"="/x"] }', 'digraph { graph ["imagepath"="/"] }',
                  'digraph { a [label="/*" image="/x" b="*/"] }'):
        assert schemas.dot_en_svg(piege) is None, piege
    assert vus == []
    schemas.dot_en_svg('digraph { a [label="Traitement d\'image : filtre"] ; a -> b }')
    schemas.dot_en_svg.cache_clear()
    assert len(vus) == 1
