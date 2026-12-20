# Container image for the cookie-auth monarch-mcp server behind mcp-proxy.
#
# Reproducible and minimal by construction:
#  - the base image is pinned by digest;
#  - every Python package, mcp-proxy and the build tools included, is installed
#    from requirements.container.txt with --require-hashes --no-deps, so nothing
#    unpinned or unhashed is fetched. Regenerate it after changing uv.lock:
#      uv export --frozen --no-dev --group container --no-emit-project \
#        --format requirements-txt -o requirements.container.txt
#  - .dockerignore keeps .git, local virtualenvs, caches and any .env out, so
#    the version comes from MONARCH_MCP_VERSION instead of git;
#  - the server runs as an unprivileged user with Python's user site disabled.
#
# No keyring is enabled by default. Configure a secure backend, or explicitly
# opt into keyrings.alt.file.PlaintextKeyring for local use. Its /data volume
# stores reusable cookies unencrypted and must be protected accordingly.
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

ARG MONARCH_MCP_VERSION=0.0.0+container

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.container.txt /tmp/requirements.container.txt
RUN pip install --no-cache-dir --no-deps --require-hashes \
        -r /tmp/requirements.container.txt \
    && rm /tmp/requirements.container.txt

COPY . /app/monarch-mcp
WORKDIR /app/monarch-mcp
RUN SETUPTOOLS_SCM_PRETEND_VERSION_FOR_MONARCH_MCP="${MONARCH_MCP_VERSION}" \
        pip install --no-cache-dir --no-deps --no-build-isolation . \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin monarch \
    && mkdir -p /data \
    && chown monarch /data

# Require an explicit keyring choice in headless containers.
ENV PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring \
    XDG_DATA_HOME=/data \
    HOME=/data \
    PYTHONNOUSERSITE=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 10001
EXPOSE 7012

# Serve: mcp-proxy runs the `monarch-mcp` stdio server, exposed as SSE.
# mcp-proxy >=0.14 rejects unknown Host headers (DNS-rebinding guard, HTTP 421);
# trust the compose service name the gateways use.
CMD ["mcp-proxy", "--pass-environment", "--host", "0.0.0.0", "--port", "7012", \
     "--allowed-host", "monarch-money-mcp", "--allowed-host", "monarch-money-mcp:7012", \
     "--named-server-config", "/config/servers.json"]
