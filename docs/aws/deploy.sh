#!/usr/bin/env bash
set -euo pipefail

if (( $# < 4 || $# > 6 )); then
    echo 'Usage: bash docs/aws/deploy.sh STACK REGION ARTIFACT_BUCKET APP_DIR [REVISION_BACKEND] [SESSION_BACKEND]' >&2
    exit 2
fi

stack=$1
region=$2
artifact_bucket=$3
app_dir=$(cd -- "$4" && pwd)
revision_backend=${5:-s3}
session_backend=${6:-s3}
enable_edits=${WIKI_ENABLE_EDITS:-false}
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)

case "$revision_backend" in
    s3|dynamodb|dynamodb-s3) ;;
    *) echo 'Revision backend must be s3, dynamodb, or dynamodb-s3.' >&2; exit 2 ;;
esac
case "$session_backend" in
    s3|dynamodb) ;;
    *) echo 'Session backend must be s3 or dynamodb.' >&2; exit 2 ;;
esac
case "$enable_edits" in
    false|true) ;;
    *) echo 'WIKI_ENABLE_EDITS must be false or true.' >&2; exit 2 ;;
esac

if [[ ! -f "$app_dir/lambda_entry.py" ]]; then
    echo 'APP_DIR must contain lambda_entry.py with a handler callable.' >&2
    exit 2
fi

build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
payload="$build_dir/payload"
mkdir -- "$payload"
cp -R -- "$app_dir/." "$payload/"

dependencies=("${repo}[s3]")
if [[ -f "$app_dir/requirements.txt" ]]; then
    dependencies+=(-r "$app_dir/requirements.txt")
fi
python3.15 -m pip install --no-compile --target "$payload" "${dependencies[@]}"
(
    cd -- "$payload"
    python3.15 -m zipfile -c "$build_dir/wiki.zip" ./*
)
digest=$(sha256sum "$build_dir/wiki.zip")
artifact_key="moin-wiki/${digest%% *}.zip"

aws s3 cp "$build_dir/wiki.zip" "s3://$artifact_bucket/$artifact_key" --region "$region"
aws cloudformation deploy \
    --region "$region" \
    --stack-name "$stack" \
    --template-file "$repo/docs/aws/wiki.yaml" \
    --capabilities CAPABILITY_IAM \
    --no-fail-on-empty-changeset \
    --parameter-overrides \
        "ArtifactBucket=$artifact_bucket" "ArtifactKey=$artifact_key" \
        "RevisionBackend=$revision_backend" "SessionBackend=$session_backend" \
        "EnableEdits=$enable_edits"
