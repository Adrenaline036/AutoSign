FROM python:3.11.15-slim-bookworm@sha256:d29f48a31a8b408ed19272ca1e7b10ebae13b240a27e862d3d4217c528e2e0c3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=90
WORKDIR /app
COPY requirements.docker.lock /opt/requirements.lock
RUN python -m pip install --no-deps --only-binary=:all: -r /opt/requirements.lock && python -m pip check
RUN mkdir -p /opt/apt-parts /opt/sources && \
    sed 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources > /opt/sources/debian.sources && \
    printf '%s\n' 'Dir::Etc::Parts "/opt/apt-parts";' 'Dir::Etc::sourceparts "/opt/sources";' 'Acquire::Retries "3";' > /opt/apt.conf && \
    export APT_CONFIG=/opt/apt.conf && \
    apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        chromium tigervnc-standalone-server novnc fonts-noto-cjk && \
    dpkg-query -W > /opt/debian-packages.tsv
RUN APT_CONFIG=/opt/apt.conf DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        chromium-sandbox="$(dpkg-query -W -f='${Version}' chromium)" && \
    dpkg-query -W chromium-sandbox > /opt/sandbox-version.txt
RUN APT_CONFIG=/opt/apt.conf DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        matchbox-window-manager && dpkg-query -W > /opt/with-wm.tsv
RUN mkdir -p /opt/novnc /tmp/.X11-unix /work/db && chmod 1777 /tmp/.X11-unix && \
    cp -RL /usr/share/novnc/core /usr/share/novnc/vendor /opt/novnc/ && \
    useradd --create-home --uid 10001 autosign && chown -R autosign:autosign /work
COPY frontend/ /app/frontend/
COPY src/autosign/ /app/src/autosign/
COPY docker-entrypoint.sh /opt/entrypoint.sh
COPY LICENSE /app/LICENSE
ARG VCS_REF
LABEL org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.source="https://github.com/Adrenaline036/AutoSign" \
      org.opencontainers.image.revision="${VCS_REF}"
USER autosign
EXPOSE 8000
ENTRYPOINT ["/bin/sh", "/opt/entrypoint.sh"]
