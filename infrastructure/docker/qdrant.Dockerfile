# Hardened non-root wrapper over official Qdrant v1.13.4 base image.
# Uses UID/GID 10001 to match backend.Dockerfile and frontend.Dockerfile and
# initializes /qdrant/storage and /qdrant/snapshots with non-root ownership.
FROM qdrant/qdrant:v1.13.4

RUN groupadd --gid 10001 nexa \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin nexa \
    && mkdir -p /qdrant/storage /qdrant/snapshots \
    && chown -R nexa:nexa /qdrant/storage /qdrant/snapshots

ENV QDRANT_INIT_FILE_PATH=/tmp/.qdrant-initialized

USER nexa:nexa
