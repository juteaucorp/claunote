# Service lecture : Docling (PDF, et formules avec CodeFormulaV2), FlashRank (tri des passages), sur processeur seul.
FROM python:3.14-slim
# OpenCV (modèles de mise en page de Docling) a besoin de ces bibliothèques système
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\n' \
       > /etc/apt/apt.conf.d/80-reseau \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libgl1 libglib2.0-0
# PyTorch sans CUDA : ~200 Mo au lieu de plusieurs Go
# Cache de téléchargement gardé entre deux constructions : PyTorch n'est téléchargé qu'une fois
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install torch==2.14.1 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cpu
WORKDIR /srv
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt
# Modèles (Docling, formules, FlashRank) téléchargés au premier usage dans le volume /modeles : gardés d'une
# construction à l'autre
ENV HF_HOME=/modeles/hf LECTURE_MODELES=/modeles
COPY serveur.py .
# Sécurité (ANSSI) : pas de root dans le conteneur. Le volume /modeles lui est donné au démarrage par le service
# « permissions » (docker-compose.yml) ; HOME pour les petits caches des bibliothèques (PyTorch…)
RUN useradd --uid 10002 --gid 0 --no-user-group --create-home --shell /usr/sbin/nologin lecture
USER lecture
CMD ["uvicorn", "serveur:app", "--host", "0.0.0.0", "--port", "8000"]
