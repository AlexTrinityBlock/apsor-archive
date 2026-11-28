# syntax=docker/dockerfile:1
#
# PostgreSQL 17 on Alpine with the pgvector extension compiled from source.
#
# The base is the same `postgres:17-alpine` image the stack used before, so an
# existing data volume (same major version, same musl collations) starts
# unchanged. Only the extension's shared library and SQL scripts are added;
# the migration that needs it runs `CREATE EXTENSION IF NOT EXISTS vector`.
#
# pgvector is built for a portable x86-64/arm64 baseline (`OPTFLAGS=""`, no
# `-march=native`) and without LLVM bitcode (`with_llvm=no`): JIT inlining of
# the vector functions is not needed and the LLVM toolchain is large. The
# halfvec distance functions still pick their F16C/FMA path at run time.
ARG POSTGRES_IMAGE=postgres:17-alpine
FROM ${POSTGRES_IMAGE}

# Vector recall's error bound analyses this release's distance code
# (backend/app/module/knowledge/domain/vector_recall_domain.py); re-check that
# proof before changing the version.
ARG PGVECTOR_VERSION=0.8.7
ARG PGVECTOR_SHA256=cac0b10c360f05b2d521200105ba3697e773d4cd3731f5a915a7e37ebe0bea85

RUN set -eux; \
    apk add --no-cache --virtual .pgvector-build build-base; \
    mkdir -p /usr/src/pgvector; \
    wget -q -O /tmp/pgvector.tar.gz \
        "https://github.com/pgvector/pgvector/archive/refs/tags/v${PGVECTOR_VERSION}.tar.gz"; \
    echo "${PGVECTOR_SHA256}  /tmp/pgvector.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/pgvector.tar.gz -C /usr/src/pgvector --strip-components=1; \
    make -C /usr/src/pgvector OPTFLAGS="" with_llvm=no; \
    make -C /usr/src/pgvector OPTFLAGS="" with_llvm=no install; \
    rm -rf /usr/src/pgvector /tmp/pgvector.tar.gz; \
    apk del --no-network .pgvector-build; \
    test -f "$(pg_config --sharedir)/extension/vector.control"

LABEL org.opencontainers.image.title="apsor-archive-postgres" \
      org.opencontainers.image.description="PostgreSQL 17 (Alpine) with pgvector ${PGVECTOR_VERSION}"
