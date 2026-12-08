#!/usr/bin/env bash
set -euo pipefail

legacy_source=$(realpath "${1:?Pass a pristine 8c6341e upstream archive directory}")
# Keep the virtual environment's interpreter symlink intact.
python315=$(realpath -s "${2:?Pass the Python 3.15 interpreter}")
mode=${3:-source}
if [[ $# -gt 3 || ( $mode != source && $mode != installed ) ]]; then
    echo 'Usage: run.sh LEGACY_SOURCE PYTHON315 [source|installed]' >&2
    exit 2
fi
root=$(cd "$(dirname "$0")/../.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
image='python@sha256:6c1ffdff499e29ea663e6e67c9b6b9a3b401d554d2c9f061f9a45344e3992363'
legacy() {
    docker run --rm -i --network none --read-only --tmpfs /tmp         -e PYTHONPATH=/source -v "$legacy_source:/source:ro"         -v "$root/docs/port-fixtures:/test:ro" "$image" sh -ec "$1"
}
port() {
    if [[ $mode == installed ]]; then
        "$python315" -I -B "$root/docs/port-fixtures/xmlrpc_roundtrip.py" "$@" installed
    else
        PYTHONPATH="$root" "$python315" -B "$root/docs/port-fixtures/xmlrpc_roundtrip.py" "$@"
    fi
}
manifest() {
    (cd "$1/pages"; find . -type f \( -path '*/revisions/*' -o -path '*/attachments/*' -o -name current \)         -print0 | sort -z | xargs -0 sha256sum)
}

legacy 'python -B /test/xmlrpc_roundtrip.py seed /tmp/data >&2; tar -C /tmp -cf - data'     | tar -xf - -C "$scratch"
cp -a "$scratch/data" "$scratch/working"
manifest "$scratch/working" > "$scratch/before"
port read "$scratch/working"
manifest "$scratch/working" > "$scratch/after"
diff -u "$scratch/before" "$scratch/after"
port browser "$scratch/working"
port editor "$scratch/working"

mkdir "$scratch/write"
cp -a "$scratch/data" "$scratch/write/data"
port write "$scratch/write/data"
tar -C "$scratch/write" -cf - data | legacy     'tar -xf - -C /tmp; python -B /test/xmlrpc_roundtrip.py reopen /tmp/data'
