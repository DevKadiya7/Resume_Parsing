# PostgreSQL 16 on Alpine + the pgvector extension, for the development stack.
#
# Why not the official `pgvector/pgvector:pg16` image? It is Debian-based (glibc);
# the development database was created by `postgres:16-alpine` (musl). The two
# order text differently, so pointing an EXISTING data volume at the Debian image
# leaves text indexes in the wrong order (verified with amcheck: "item order
# invariant violated for index skills_name_key"). Building pgvector on the same
# Alpine base keeps the C library identical, so existing volumes keep working
# unchanged and no REINDEX or dump/restore is needed.
#
# pgvector is compiled generically (OPTFLAGS="") rather than with -march=native,
# so the image runs on any x86-64 CPU, and without LLVM bitcode (with_llvm=no),
# which avoids needing clang in the build stage.

FROM postgres:16-alpine AS build
ARG PGVECTOR_VERSION=v1.0.0
RUN apk add --no-cache build-base git \
 && git clone --depth 1 --branch "${PGVECTOR_VERSION}" https://github.com/pgvector/pgvector.git /tmp/pgvector \
 && cd /tmp/pgvector \
 && make OPTFLAGS="" with_llvm=no \
 && make with_llvm=no install DESTDIR=/out

FROM postgres:16-alpine
COPY --from=build /out/ /
