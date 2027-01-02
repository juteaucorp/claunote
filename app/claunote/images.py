"""Ouvrir une image venue d'ailleurs (photo déposée, page de scan, vignette d'un article).

Pillow reconnaît une image à son contenu, pas à son nom : un fichier « cours.jpg » qui contient en fait un PSD, un EPS ou
un FLI part dans le décodeur de CE format. Claunote n'accepte aucun de ces formats, mais leurs failles le touchaient quand
même (Pillow 13.0.0, janvier 2027 : IPTC ouvert comme un EPS, PSD…). Ici, seuls les formats acceptés ont un décodeur.
"""

# Ceux d'importation.IMAGES. Une photo MPO (certains téléphones) s'ouvre par le décodeur JPEG ; HEIF : photos d'iPhone
FORMATS = ("JPEG", "PNG", "WEBP", "TIFF", "BMP", "HEIF")


def ouvrir(source, formats: tuple[str, ...] = FORMATS):
    """L'image (chemin ou fichier en mémoire). Tout autre format : PIL.UnidentifiedImageError (une OSError), comme un
    fichier abîmé."""
    from PIL import Image
    if "HEIF" in formats:
        try:
            from pillow_heif import register_heif_opener
            register_heif_opener()
        except ImportError:   # poste de développement
            formats = tuple(f for f in formats if f != "HEIF")
    return Image.open(source, formats=formats)
