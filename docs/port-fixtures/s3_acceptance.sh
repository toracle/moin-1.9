#!/usr/bin/env bash
# Verify the installed [s3] wheel against a disposable loopback MinIO.
set -euo pipefail

python3=$(realpath -s "${1:?Pass the installed Python interpreter with the S3 extra}")
cd "$(dirname "$0")"
image='minio/minio@sha256:14cea493d9a34af32f524e538b8346cf79f3321eff8e708c1e2960462bd8936e'
container=$(docker run --detach --rm -p 127.0.0.1::9000 \
    -e MINIO_ROOT_USER=fixtureadmin -e MINIO_ROOT_PASSWORD=fixturepassword \
    "$image" server /data)
trap 'docker stop "$container" >/dev/null 2>&1 || true' EXIT
endpoint=$(docker port "$container" 9000/tcp)
"$python3" -I -B headless_s3.py "http://$endpoint"
