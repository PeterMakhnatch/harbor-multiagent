FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYGAME_HIDE_SUPPORT_PROMPT=1 SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt /opt/farama/requirements.txt
RUN python -m pip install --no-input --no-cache-dir --only-binary=:all: --require-hashes -r /opt/farama/requirements.txt
WORKDIR /opt/farama
COPY app/ /opt/farama/
