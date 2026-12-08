#!/usr/bin/env bash
set -euo pipefail

venv_python=$(realpath -s "${1:?Pass the clean-installed Python 3.15 interpreter}")
results=$(realpath -m "${2:?Pass an output directory for the JSON reports}")
root=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p -- "$results"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
image='python@sha256:6c1ffdff499e29ea663e6e67c9b6b9a3b401d554d2c9f061f9a45344e3992363'
upstream=8c6341e92bce1049214cd3abfdd0f29351480176
mkdir "$scratch/upstream"
git -C "$root" archive "$upstream" | tar -xf - -C "$scratch/upstream"
legacy() {
    docker run --rm -i --network none --read-only --tmpfs /tmp \
        -e PYTHONPATH=/source -v "$scratch/upstream:/source:ro" \
        -v "$root/docs/port-fixtures:/test:ro" "$image" sh -ec "$1"
}

legacy '
    python -B /test/xmlrpc_roundtrip.py seed /tmp/seed >&2
    touch /tmp/seed/.moin-http-fixture
    python -B /test/http_acceptance.py legacy /tmp/seed seed-sync >/dev/null
    tar -C /tmp -cf - seed
' > "$scratch/seed.tar"
mkdir "$scratch/headless"
tar -xf "$scratch/seed.tar" -C "$scratch/headless"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_read.py" "$scratch/headless/seed" \
    > "$results/installed-headless-read.txt"
for profile in normal raw-revisions disabled-rpc local-mail; do
    legacy "tar -xf - -C /tmp; python -B /test/http_acceptance.py legacy /tmp/seed $profile" \
        < "$scratch/seed.tar" > "$results/legacy-$profile.json"
    mkdir "$scratch/$profile"
    tar -xf "$scratch/seed.tar" -C "$scratch/$profile"
    "$venv_python" -I -B "$root/docs/port-fixtures/http_acceptance.py" installed "$scratch/$profile/seed" "$profile" \
        > "$results/installed-$profile.json"
done
tar -C "$scratch/normal" -cf - seed | \
    legacy 'tar -xf - -C /tmp; python -B /test/http_acceptance.py legacy /tmp/seed reopen' \
    > "$results/legacy-reopen.json"
"$venv_python" -I -B "$root/docs/port-fixtures/compare_acceptance.py" "$results"
