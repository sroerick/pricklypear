# syntax=docker/dockerfile:1.7
# Pricklypear OS — Multi-target OCI image (web, worker, showcase)
# Platform: linux/amd64 (static x86-64 Tree Calculus VM binaries)

FROM alpine:3.21 AS extract
ARG RELEASE_TAR=dist/pricklypear-os-release.tar.gz
WORKDIR /stage
COPY ${RELEASE_TAR} /tmp/pricklypear-os-release.tar.gz
RUN mkdir -p /opt/pricklypear-os \
 && tar -xzf /tmp/pricklypear-os-release.tar.gz -C /opt/pricklypear-os \
 && chmod -R go-w /opt/pricklypear-os \
 && rm -f /tmp/pricklypear-os-release.tar.gz

# ---------------------------------------------------------------------------
# 1. Web / Data Container (caps [store] only — NEVER sees vault.key or LLM keys)
# ---------------------------------------------------------------------------
FROM alpine:3.21 AS web
LABEL org.opencontainers.image.title="Pricklypear OS" \
      org.opencontainers.image.description="Minimal Tree-Calculus OS, Filmstrip Shell & Horse Agent Habitat" \
      org.opencontainers.image.source="https://github.com/sroerick/pricklypear"

RUN apk add --no-cache bash ca-certificates curl jq openssl socat \
 && addgroup -g 1000 pricklypear \
 && adduser -D -u 1000 -G pricklypear -h /data -s /sbin/nologin pricklypear \
 && mkdir -p /opt/pricklypear-os /data/store /data/plugins \
 && chown -R pricklypear:pricklypear /data \
 && chmod 2770 /data /data/store /data/plugins

COPY --from=extract /opt/pricklypear-os/bin/tcvm /usr/local/bin/tcvm
COPY --from=extract /opt/pricklypear-os/tpacks /opt/pricklypear-os/tpacks
COPY --from=extract /opt/pricklypear-os/catalog /opt/pricklypear-os/catalog
COPY docker/entrypoint-web.sh /usr/local/bin/entrypoint-web.sh
COPY docker/pp-docker-ctl /usr/local/bin/pp-ctl
RUN chmod 0755 /usr/local/bin/tcvm /usr/local/bin/entrypoint-web.sh /usr/local/bin/pp-ctl

ENV PP_STORE_DIR=/data/store \
    PP_PLUGINS_DIR=/data/plugins \
    PP_PORT=18080

EXPOSE 18080
VOLUME ["/data"]
USER pricklypear:pricklypear
WORKDIR /data

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
  CMD curl -fsS http://127.0.0.1:${PP_PORT}/api/health >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint-web.sh"]

# ---------------------------------------------------------------------------
# 2. Isolated Horse Worker Container (SOLE holder of vault.key & LLM API keys)
# ---------------------------------------------------------------------------
FROM alpine:3.21 AS worker
LABEL org.opencontainers.image.title="Pricklypear OS Horse Worker" \
      org.opencontainers.image.description="Capability-separated X25519 sealed-box unsealer & LLM runner" \
      org.opencontainers.image.source="https://github.com/sroerick/pricklypear"

RUN apk add --no-cache bash ca-certificates curl \
 && addgroup -g 1000 pricklypear \
 && adduser -D -u 1001 -G pricklypear -H -s /sbin/nologin pricklypear-worker \
 && mkdir -p /data/store /secrets \
 && chown pricklypear-worker:pricklypear /secrets \
 && chmod 0700 /secrets

COPY --from=extract /opt/pricklypear-os/tpacks /opt/pricklypear-os/tpacks
COPY --from=extract /opt/pricklypear-os/catalog /opt/pricklypear-os/catalog
COPY --from=extract /opt/pricklypear-os/bin/tcvm /usr/local/bin/tcvm
COPY --from=extract /opt/pricklypear-os/bin/pp-horse-worker-run /usr/local/bin/pp-horse-worker-run
COPY --from=extract /opt/pricklypear-os/bin/pp-horse-worker-bin /usr/local/bin/pp-horse-worker-bin
COPY --from=extract /opt/pricklypear-os/bin/pp-syncd /usr/local/bin/pp-syncd
COPY --from=extract /opt/pricklypear-os/bin/pp-syncd-bin /usr/local/bin/pp-syncd-bin
COPY docker/entrypoint-worker.sh /usr/local/bin/entrypoint-worker.sh
RUN chmod 0755 /usr/local/bin/tcvm /usr/local/bin/pp-horse-worker-run /usr/local/bin/pp-horse-worker-bin /usr/local/bin/pp-syncd /usr/local/bin/pp-syncd-bin /usr/local/bin/entrypoint-worker.sh \
 && chmod -R go-w /opt/pricklypear-os/tpacks /opt/pricklypear-os/catalog

ENV PP_TCVM_BIN=/usr/local/bin/tcvm \
    PP_STORE_DIR=/data/store \
    PP_VAULT_KEY=/secrets/vault.key \
    PP_VAULT_PUB=/secrets/vault.pub \
    PP_LLM_ENV=/secrets/llm.env \
    PP_WORKER_INTERVAL=3

VOLUME ["/secrets"]
USER pricklypear-worker:pricklypear
WORKDIR /data

ENTRYPOINT ["/usr/local/bin/entrypoint-worker.sh"]

# ---------------------------------------------------------------------------
# 3. Capability-Separated 1:1 Raw Blob Gateway (DigitalOcean Spaces / S3 / Local)
# ---------------------------------------------------------------------------
FROM alpine:3.21 AS blobs
LABEL org.opencontainers.image.title="Pricklypear OS Blob Gateway" \
      org.opencontainers.image.description="Capability-separated 1:1 raw blob sidecar (DigitalOcean Spaces / S3 / R2 / B2 / Local)" \
      org.opencontainers.image.source="https://github.com/sroerick/pricklypear"

RUN apk add --no-cache ca-certificates curl \
 && addgroup -g 1002 pricklypear-blobs \
 && adduser -D -u 1002 -G pricklypear-blobs -h /blobs -s /sbin/nologin pricklypear-blobs \
 && mkdir -p /blobs \
 && chown -R pricklypear-blobs:pricklypear-blobs /blobs

COPY --from=extract /opt/pricklypear-os/bin/pp-blobd /usr/local/bin/pp-blobd
COPY --from=extract /opt/pricklypear-os/bin/pp-blobd-bin /usr/local/bin/pp-blobd-bin
COPY --from=extract /opt/pricklypear-os/dist/pricklypear-linux-x86_64 /opt/pricklypear-os/dist/pricklypear-linux-x86_64
RUN chmod 0755 /usr/local/bin/pp-blobd /usr/local/bin/pp-blobd-bin /opt/pricklypear-os/dist/pricklypear-linux-x86_64

ENV PP_CORE_URL=http://pricklypear:18080 \
    PP_BLOB_BIND=0.0.0.0 \
    PP_BLOB_PORT=18086 \
    PP_BLOB_DIR=/blobs \
    PP_BLOB_BACKEND=auto \
    PP_EXPORT_BASE_BIN=/opt/pricklypear-os/dist/pricklypear-linux-x86_64

EXPOSE 18086
VOLUME ["/blobs"]
USER pricklypear-blobs:pricklypear-blobs
WORKDIR /blobs

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD curl -fsS http://127.0.0.1:${PP_BLOB_PORT}/api/drive/blobs/health >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/pp-blobd"]

# ---------------------------------------------------------------------------
# 3b. Capability-Separated Stripe Billing Sidecar (NEVER sees vault.key; web NEVER sees Stripe keys)
# ---------------------------------------------------------------------------
FROM alpine:3.21 AS billing
LABEL org.opencontainers.image.title="Pricklypear OS Billing Sidecar" \
      org.opencontainers.image.description="Capability-separated Stripe checkout, portal & webhook sidecar" \
      org.opencontainers.image.source="https://github.com/sroerick/pricklypear"

RUN apk add --no-cache ca-certificates curl python3 \
 && addgroup -g 1003 pricklypear-billing \
 && adduser -D -u 1003 -G pricklypear-billing -H -s /sbin/nologin pricklypear-billing

COPY --from=extract /opt/pricklypear-os/bin/pp_stripe_lib.py /usr/local/bin/pp_stripe_lib.py
COPY --from=extract /opt/pricklypear-os/bin/pp-billing /usr/local/bin/pp-billing
RUN chmod 0644 /usr/local/bin/pp_stripe_lib.py \
 && chmod 0755 /usr/local/bin/pp-billing

ENV PP_CORE_URL=http://pricklypear:18080 \
    PP_BILLING_BIND=0.0.0.0 \
    PP_BILLING_PORT=18088

EXPOSE 18088
USER pricklypear-billing:pricklypear-billing

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD curl -fsS http://127.0.0.1:${PP_BILLING_PORT}/api/billing/health >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/python3", "/usr/local/bin/pp-billing"]

# ---------------------------------------------------------------------------
# 4. Opt-In Showcase Apps Container (Office, Forge, Mail, Music, BitTorrent)
# ---------------------------------------------------------------------------
FROM alpine:3.21 AS showcase
LABEL org.opencontainers.image.title="Pricklypear OS Showcase Suite" \
      org.opencontainers.image.description="Opt-in pure-Tuna showcase apps (Office, Git Forge, Webmail, Music, BitTorrent)" \
      org.opencontainers.image.source="https://github.com/sroerick/pricklypear"

RUN apk add --no-cache bash ca-certificates curl git python3 \
 && addgroup -g 1000 pricklypear \
 && adduser -D -u 1000 -G pricklypear -h /suite -s /sbin/nologin pricklypear \
 && mkdir -p /opt/pricklypear-os/suite/bin /suite \
 && chown -R pricklypear:pricklypear /suite

COPY --from=extract /opt/pricklypear-os/suite/bin /opt/pricklypear-os/suite/bin
COPY --from=extract /opt/pricklypear-os/bin/seed-showcase.py /usr/local/bin/pp-seed-showcase
COPY docker/entrypoint-showcase.sh /usr/local/bin/entrypoint-showcase.sh
RUN chmod 0755 /opt/pricklypear-os/suite/bin/* /usr/local/bin/pp-seed-showcase /usr/local/bin/entrypoint-showcase.sh

VOLUME ["/suite"]
USER pricklypear:pricklypear
WORKDIR /suite

ENTRYPOINT ["/usr/local/bin/entrypoint-showcase.sh"]
