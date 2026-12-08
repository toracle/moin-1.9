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
"$venv_python" -I -B "$root/docs/port-fixtures/web_storage.py" "$scratch/headless/seed" \
    > "$results/installed-web-storage.txt"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_read.py" "$scratch/headless/seed" \
    > "$results/installed-headless-read.txt"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_render.py" "$scratch/headless/seed" \
    > "$results/installed-headless-render.txt"
mkdir "$scratch/headless-sqlite"
tar -xf "$scratch/seed.tar" -C "$scratch/headless-sqlite"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_sqlite.py" "$scratch/headless-sqlite/seed" \
    > "$results/installed-headless-storage.txt"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_http.py" \
    > "$results/installed-headless-http.txt"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_lambda.py" \
    > "$results/installed-headless-lambda.txt"
mkdir "$scratch/headless-edit" "$scratch/intervening"
tar -xf "$scratch/seed.tar" -C "$scratch/headless-edit"
tar -xf "$scratch/seed.tar" -C "$scratch/intervening"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_edit.py" "$scratch/headless-edit/seed" \
    > "$results/installed-headless-edit.txt"
"$venv_python" -I -B "$root/docs/port-fixtures/http_acceptance.py" installed "$scratch/intervening/seed" \
    headless-edit-intervene > "$results/installed-headless-edit-intervene.json"
"$venv_python" -I -B "$root/docs/port-fixtures/headless_edit.py" "$scratch/intervening/seed" intervened \
    >> "$results/installed-headless-edit.txt"
tar -C "$scratch/headless-edit" -cf - seed | \
    legacy 'tar -xf - -C /tmp; python -B /test/http_acceptance.py legacy /tmp/seed headless-edit-reopen' \
    > "$results/legacy-headless-edit-reopen.json"
"$venv_python" -I -B "$root/docs/port-fixtures/http_acceptance.py" installed "$scratch/headless-edit/seed" \
    headless-edit-reopen > "$results/installed-headless-edit-reopen.json"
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
