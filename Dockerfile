FROM python:3.12-slim

# fonts-dejavu-core: the fonts eink.py draws with. tzdata (pip): local times on the e-ink picture.
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "fastapi>=0.110" "uvicorn>=0.29" "pyyaml>=6" "pillow>=10.1" tzdata \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin board

WORKDIR /app
COPY app.py eink.py ./
COPY static ./static

USER board
ENV BOARD_DATA=/data BOARD_CONFIG=/config/config.yaml
