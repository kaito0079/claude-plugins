#!/usr/bin/env bash
# Run scan-outgoing.py in a container that has no network access.
#
# Usage: scan-outgoing.sh WORK_DIR BASE
#   WORK_DIR  directory that holds repo/, pr-title.txt and pr-body.md
#   BASE      base revision in repo/ (e.g. origin/main)
#
# Exit codes: 0 nothing found, 1 something to handle, 2 the scan could not run
set -uo pipefail

fail() {
    echo "ERROR: $1" >&2
    exit 2
}

[ $# -eq 2 ] || fail "usage: scan-outgoing.sh WORK_DIR BASE"
skill_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || fail "cannot locate the skill directory"
work_dir="$(cd "$1" && pwd)" || fail "no such directory: $1"
config_dir="$HOME/.config/capture-decision"
[ -d "$config_dir" ] || fail "no such directory: $config_dir"
docker info >/dev/null 2>&1 || fail "Docker is not running or not installed"

# The tag follows the contents, so an updated skill rebuilds the image.
tag="$(cat "$skill_dir/Dockerfile" "$skill_dir/scan-outgoing.py" | git hash-object --stdin)" || fail "git failed"
image="capture-decision-scan:${tag:0:12}"
if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "Building $image (first run only)..." >&2
    docker build --quiet --build-arg PIP_INDEX_URL --tag "$image" "$skill_dir" >&2 || fail "docker build failed"
    # Drop images of older versions so that they do not pile up.
    docker image ls --format '{{.Repository}}:{{.Tag}}' capture-decision-scan | while read -r old; do
        [ "$old" = "$image" ] || docker image rm "$old" >/dev/null 2>&1
    done
fi

docker run --rm --network none --read-only \
    --volume "$work_dir:/work:ro" \
    --volume "$config_dir:/config:ro" \
    "$image" \
    --repo /work/repo --base "$2" \
    --terms /config/terms.txt --allowed /config/allowed.txt \
    --extra /work/pr-title.txt /work/pr-body.md
code=$?
[ "$code" -le 1 ] || exit 2
exit "$code"
