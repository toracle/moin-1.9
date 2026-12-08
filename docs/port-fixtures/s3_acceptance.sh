#!/usr/bin/env bash
# Verify the installed [s3] wheel against a disposable MinIO process.
set -euo pipefail

python_bin=$(realpath -s "${1:?Pass the installed Python interpreter with the S3 extra}")
fixture_dir=$(cd "$(dirname "$0")" && pwd)
release='RELEASE.2025-09-07T16-13-09Z'
case "$(uname -sm)" in
    'Linux x86_64')
        platform='linux-amd64'
        checksum='7c5bd8512c6e966455b1d198209358b2d191c77a83ab377c4073281065fb855f'
        ;;
    'Linux aarch64')
        platform='linux-arm64'
        checksum='5c83cd2cf151717ba0243f73e1c7802ff36e272b67144bdd7f1f7d684fd6f03d'
        ;;
    *)
        echo 'The MinIO fixture supports Linux x86_64 and aarch64.' >&2
        exit 1
        ;;
esac

scratch=$(mktemp -d)
minio_pid=''
cleanup() {
    if [[ -n "$minio_pid" ]]; then
        kill "$minio_pid" 2>/dev/null || true
        wait "$minio_pid" 2>/dev/null || true
    fi
    rm -rf -- "$scratch"
}
trap cleanup EXIT

if [[ -n "${MOIN_FIXTURE_MINIO_BINARY:-}" ]]; then
    cp -- "$MOIN_FIXTURE_MINIO_BINARY" "$scratch/minio"
else
    curl --fail --location --silent --show-error --retry 3 \
        --output "$scratch/minio" \
        "https://github.com/minio/minio/releases/download/$release/minio.$platform.$release"
fi
printf '%s  %s\n' "$checksum" "$scratch/minio" | sha256sum --check
chmod +x "$scratch/minio"

MINIO_ROOT_USER=fixtureadmin MINIO_ROOT_PASSWORD=fixturepassword MINIO_UPDATE=off \
    "$scratch/minio" --certs-dir "$scratch/certs" server \
        --address 127.0.0.1:0 --console-address localhost:0 "$scratch/data" \
        > "$scratch/minio.log" 2>&1 &
minio_pid=$!
for ((attempt = 0; attempt < 80; attempt++)); do
    endpoint=$(sed -nE 's/^API:[[:space:]]+(http:\/\/127\.0\.0\.1:[0-9]+).*/\1/p' "$scratch/minio.log")
    if [[ -n "$endpoint" ]]; then
        "$python_bin" -I -B "$fixture_dir/headless_s3.py" "$endpoint"
        exit
    fi
    if ! kill -0 "$minio_pid" 2>/dev/null; then
        break
    fi
    sleep 0.25
done
cat "$scratch/minio.log" >&2
exit 1
