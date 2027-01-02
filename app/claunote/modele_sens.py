"""Recherche par le sens : quel modèle d'embeddings, comment lui parler, et à partir de quand deux textes n'ont plus rapport.

    question ──► « task: search result | query: … » ──┐
                                                      ├─► Ollama ─► vecteur (768 nombres) ─► distance cosinus
    passage  ──► « title: TP VLAN | text: … » ────────┘

EmbeddingGemma (Google, ~340 Mo) comprend le français ; nomic-embed-text, utilisé jusqu'en janvier 2027, est un modèle
anglais. Mesuré sur 259 questions et 203 passages (4 cœurs, sans carte graphique), le bon document arrive en premier :

                                       mots d'élève   texte de loi   terme exact   nom ou adresse
                                       (80)           (100)          « CNAME » 47  « SRV-AD03 » 32
    avant : nomic, rangs réciproques     36 %            46 %           96 %          72 %
    EmbeddingGemma + POIDS_MOTS          80 %            77 %           98 %         100 %

Les vecteurs de deux modèles ne se comparent pas : chaque vecteur porte la SIGNATURE de celui qui l'a calculé, la recherche
n'utilise que ceux du modèle actuel, et le worker recalcule les autres (index.py). Changer de modèle ou de consigne, c'est
donc changer SIGNATURE, et refaire ces mesures : les seuils ci-dessous ne valent que pour EmbeddingGemma.
"""
import os

DEFAUT = "embeddinggemma:300m-qat-q8_0"
# L'ancien modèle par défaut, recopié de .env.example dans le .env des installations d'avant : remplacé d'office
ANCIENS = ("nomic-embed-text", "nomic-embed-text:latest")
_choisi = (os.environ.get("OLLAMA_EMBED") or "").strip()
MODELE = DEFAUT if not _choisi or _choisi in ANCIENS else _choisi
CONSIGNES = 1                            # à augmenter si question() ou document() changent : tout est alors recalculé
SIGNATURE = f"{MODELE}#{CONSIGNES}"

# Distances cosinus mesurées : 0,45 à 0,80 entre une question et le bon passage, 0,79 et plus hors sujet
DISTANCE_PASSAGES = 0.8
# Notes, titres de fiches et d'articles (textes courts) : hors sujet à partir de 0,78
DISTANCE_COURTS = 0.75
# Deux cours entiers (carte des notions) : 0,22 en moyenne au hasard, 0,40 à 0,55 pour des sujets voisins
SIMILITUDE_COURS = 0.42
# Mélange des mots et du sens : similitude + POIDS_MOTS × (score des mots, ramené entre 0 et 1). Juste de quoi départager
# des passages proches en faveur de celui qui contient le terme exact ; au-delà de 0,08, le bruit des mots reprend le dessus
POIDS_MOTS = 0.05
# Similitude supposée d'un passage trouvé par les mots dont le sens n'est pas (encore) calculé : celle d'un bon passage moyen
SIMILITUDE_INCONNUE = 0.3


def _gemma() -> bool:
    return MODELE.split("/")[-1].startswith("embeddinggemma")


def question(texte: str) -> str:
    """Ce qu'on donne au modèle pour une question (les autres modèles lisent le texte tel quel)."""
    return f"task: search result | query: {texte}" if _gemma() else texte


def document(titre: str | None, texte: str) -> str:
    """Ce qu'on donne au modèle pour un texte où chercher."""
    titre = " ".join((titre or "").split())
    return f"title: {titre or 'none'} | text: {texte}" if _gemma() else f"{titre}\n{texte}"


def document_titre_en_tete(texte: str) -> str:
    """Note, révision ou article : la première ligne est le titre (db.sens_a_calculer)."""
    titre, _, reste = texte.partition("\n")
    return document(titre, reste.strip()) if reste.strip() else document(None, titre)
