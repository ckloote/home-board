FROM python:3.12-slim

RUN pip install --no-cache-dir "fastapi>=0.110" "uvicorn>=0.29" "pyyaml>=6" \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin board

WORKDIR /app
COPY app.py ./
COPY static ./static

USER board
ENV BOARD_DATA=/data BOARD_CONFIG=/config/config.yaml
