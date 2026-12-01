# syntax=docker/dockerfile:1
# Build from the repository root:  docker build -t unihome .
# Multi-arch:  docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7 -t <repo>/unihome --push .
FROM python:3.12-slim AS build
# armv7 has no manylinux wheel for `cryptography`; pass piwheels for that platform:
#   --build-arg PIP_EXTRA_INDEX_URL=https://www.piwheels.org/simple
ARG PIP_EXTRA_INDEX_URL=""
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY pyproject.toml ./
COPY unihome ./unihome
RUN pip install --prefix=/install .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UNIHOME_HTTP_HOST=0.0.0.0
RUN useradd --system --uid 10001 --user-group --no-create-home unihome \
    && mkdir -p /config /usr/share/unihome \
    && chown unihome:unihome /config
COPY --from=build /install /usr/local
COPY unihome/daemon/config.example.yaml /usr/share/unihome/config.example.yaml
USER 10001:10001
WORKDIR /config
VOLUME /config
EXPOSE 8099
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('UNIHOME_HTTP_PORT','8099'), timeout=4).status==200 else 1)"]
ENTRYPOINT ["unihome"]
CMD ["run", "--config", "/config/unihome.yaml"]
