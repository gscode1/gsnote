#!/bin/sh
set -e

export DB_PATH="${DB_PATH:-./data/gsnote.db}"  # litestream.yml reads it
export S3_PATH="${S3_PATH:-gsnote}"  # replica prefix in the bucket; one per instance
mkdir -p "$(dirname "$DB_PATH")"

if [ "${LITESTREAM_ENABLED:-false}" = "true" ]; then
    if [ ! -f "$DB_PATH" ]; then
        echo "Litestream enabled, no local DB found — attempting restore from S3..."
        # -if-replica-exists already succeeds when there is no backup. Any other failure (S3
        # unreachable, bad credentials) must stop the container: starting empty would replicate
        # an empty database over the backup.
        litestream restore -if-replica-exists -config /etc/litestream.yml "$DB_PATH"
    fi
    echo "Starting with Litestream replication..."
    exec litestream replicate -config /etc/litestream.yml -exec "$*"
fi

exec "$@"
