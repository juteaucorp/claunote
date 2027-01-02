"""Images reçues (images.py) : seuls les formats acceptés ont un décodeur, quel que soit le nom du fichier."""
import io
import re
from pathlib import Path

import pytest
from PIL import Image, UnidentifiedImageError

from claunote import agent, images, importation, ocr

RACINE = Path(__file__).resolve().parents[2]


def _image(format_: str, **options) -> bytes:
    sortie = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(sortie, format_, **options)
    return sortie.getvalue()


@pytest.mark.parametrize("format_", ["PCX", "TGA", "PPM", "ICO", "EPS", "SGI", "DDS", "GIF"])
def test_autre_format_deguise_en_jpg_refuse(tmp_path, format_):
    """Pillow se fie au contenu : sans la liste, chacun de ces « cours.jpg » partait dans le décodeur de son vrai format."""
    chemin = tmp_path / "cours.jpg"
    chemin.write_bytes(_image(format_))
    Image.open(chemin).close()   # Pillow seul le reconnaît
    for lire in (images.ouvrir, lambda c: ocr.image_pour_ocr(c, tmp_path), ocr.encre, agent.heic_en_jpeg, importation.miniature,
                 lambda c: importation.fusionner_pdf([c])):
        with pytest.raises(UnidentifiedImageError):
            lire(chemin)


@pytest.mark.parametrize("format_", ["JPEG", "PNG", "WEBP", "TIFF", "BMP", "HEIF"])
def test_formats_acceptes(tmp_path, format_):
    pytest.importorskip("pillow_heif").register_heif_opener()
    chemin = tmp_path / "scan"
    chemin.write_bytes(_image(format_))
    assert images.ouvrir(chemin).size == (60, 40)
    assert Image.open(io.BytesIO(importation.miniature(chemin))).format == "JPEG"


def test_photo_mpo_acceptee():
    """Photo en deux vues de certains téléphones : un JPEG suivi d'un autre, reconnu après coup par Pillow."""
    vue = Image.new("RGB", (60, 40), "white")
    sortie = io.BytesIO()
    vue.save(sortie, "MPO", save_all=True, append_images=[vue])
    image = images.ouvrir(io.BytesIO(sortie.getvalue()))
    assert image.format == "MPO" and image.convert("RGB").size == (60, 40)


def test_toute_image_passe_par_la_liste():
    """Aucun « Image.open » sans formats= dans le site, le worker et le service lecture."""
    oublis = [f"{f.name} : {ligne.strip()}" for d in ("app/claunote", "lecture") for f in (RACINE / d).rglob("*.py")
              for ligne in f.read_text("utf-8").splitlines() if re.search(r"\bImage\.open\((?!.*formats=)", ligne)]
    assert not oublis, oublis
