# Home Assistant add-on image. Build from the REPOSITORY ROOT so the source is in the context:
#   docker build -f addon/Dockerfile --build-arg BUILD_FROM=ghcr.io/home-assistant/amd64-base:3.20 .
# Multi-arch: docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7 -f addon/Dockerfile \
#   --build-arg BUILD_FROM=<per-arch base from addon/build.yaml> -t ghcr.io/elvin-li/unihome-<arch> --push .
ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base:3.20
FROM ${BUILD_FROM}
# Distro wheels avoid compiling cryptography/aiohttp on armv7.
RUN apk add --no-cache python3 py3-pip py3-aiohttp py3-cryptography
COPY pyproject.toml /src/pyproject.toml
COPY unihome /src/unihome
RUN python3 -m venv --system-site-packages /opt/unihome \
    && /opt/unihome/bin/pip install --no-cache-dir --no-deps /src \
    && rm -rf /src
ENV PATH="/opt/unihome/bin:${PATH}"
COPY unihome/daemon/config.example.yaml /usr/share/unihome/config.example.yaml
COPY addon/run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
