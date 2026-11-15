# RepoMedic verification sandbox.
# Built once (network is allowed at BUILD time to install pytest). Untrusted code only
# ever runs in containers started from this image with --network none and the other
# restrictions in src/repomedic/sandbox.py.
FROM python:3.12-slim

RUN pip install --no-cache-dir pytest==8.3.4 \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001
WORKDIR /work
