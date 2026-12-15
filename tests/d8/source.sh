#!/bin/bash
# Record the exact workspace member at pack, continue and test time (D8).
# Usage: bash tests/d8/source.sh KIND WORKFLOW PIPELINE_NUMBER PIPELINE_ID
set -euo pipefail
export LC_ALL=C
unset TAR_OPTIONS GZIP
umask 077

fail() {
  printf 'D8: %s\n' "$1" >&2
  exit 1
}

[[ $# == 4 ]] || fail 'expected kind, workflow, pipeline number and ID'
kind=$1
workflow=$2
pipeline_number=$3
pipeline=$4
[[ "$pipeline" == "${CIRCLE_PIPELINE_ID:-$pipeline}" ]] || fail 'wrong pipeline'
branch=${CIRCLE_BRANCH:-}
tag=${CIRCLE_TAG:-}
revision=$(git rev-parse HEAD)
[[ "$revision" =~ ^[0-9a-f]{40}$ && "$revision" == "$CIRCLE_SHA1" ]] || fail 'wrong checkout'
[[ ( -n "$branch" && -z "$tag" ) || ( -z "$branch" && -n "$tag" ) ]] || fail 'ambiguous ref'
[[ "$pipeline_number" =~ ^[1-9][0-9]*$ && "$CIRCLE_BUILD_NUM" =~ ^[1-9][0-9]*$ &&
   "$CIRCLE_NODE_INDEX" == 0 && -n "$CIRCLE_JOB" ]] || fail 'invalid pipeline or job'
for id in "$pipeline" "$CIRCLE_WORKFLOW_ID" "$CIRCLE_WORKFLOW_JOB_ID"; do
  [[ "$id" =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || fail 'invalid CircleCI ID'
done
project="gh/${CIRCLE_PROJECT_USERNAME:?}/${CIRCLE_PROJECT_REPONAME:?}"
continuation=test-deploy
if [[ "$branch" == "verify/ruff-110/$revision" ]]; then
  continuation=command-observation
fi

tmp=/tmp
archive=dist/orb_source.tar.gz
name=$CIRCLE_JOB
case "$kind:$workflow" in
  pack:lint-pack|pack:"$continuation")
    [[ "$name" == pack || "$name" == orb-tools/pack ]] || fail 'unexpected pack job'
    name=orb-tools/pack
    use=$archive
    ;;
  inline:lint-pack)
    [[ "$name" == continue || "$name" == orb-tools/continue ]] || fail 'unexpected continue job'
    name=orb-tools/continue
    use=dist/orb.yml
    ;;
  test:auto)
    workflow=$continuation
    if [[ "$workflow" == command-observation && "$name" == observe-command ]]; then
      name="h2-${COMPAT_VERSION:?}-${COMPAT_CASE:?}"
    fi
    use=$tmp/packed-orb.yml
    ;;
  *) fail 'unexpected kind or workflow' ;;
esac

# Other jobs can attach environment/ beside the archive. Only the fixed
# archive is a valid source. Never unpack archive paths into a working tree.
[[ -d dist && ! -L dist && -f "$archive" && ! -L "$archive" ]] || fail 'missing or linked archive'
[[ ! -e dist/orb.yml && ! -L dist/orb.yml ]] || fail 'stale dist/orb.yml'
[[ ! -L "$tmp/d8" ]] || fail 'linked artifact root'
output=$tmp/d8/$kind
[[ ! -e "$output" && ! -L "$output" ]] || fail 'stale artifact'
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
# Keep absolute names and escape embedded newlines in the listing. Check
# the listing command separately so corrupt archives cannot look complete.
tar --quoting-style=escape -iPtzf "$archive" > "$scratch/names"
tar --quoting-style=escape -iPtvzf "$archive" > "$scratch/types"
mapfile -t types < "$scratch/types"
member=
directory=
index=0
while IFS= read -r path; do
  case "$path" in
    ./)
      [[ ! "$directory" && "${types[index]}" == d* ]] || fail 'invalid archive root'
      directory=./
      ;;
    ./orb.yml|orb.yml)
      [[ ! "$member" && "${types[index]}" == -* ]] || fail 'duplicate or non-regular orb.yml'
      member=$path
      ;;
    *) fail 'unexpected archive member' ;;
  esac
  index=$((index + 1))
done < "$scratch/names"
[[ -n "$member" && "$index" == "${#types[@]}" ]] || fail 'missing or ambiguous orb.yml'

set -o noclobber
raw=$scratch/orb.yml
tar -xOzf "$archive" -- "$member" > "$raw"
[[ -s "$raw" ]] || fail 'empty orb.yml'
measured=$raw
if [[ "$kind" != pack ]]; then
  [[ ! -e "$use" && ! -L "$use" ]] || fail 'stale consumer input'
  cat "$raw" > "$use"
  cmp "$raw" "$use"
  measured=$use
fi

bytes=$(wc -c < "$measured")
digest=$(sha256sum "$measured")
jq -n --arg project "$project" --arg branch "$branch" --arg tag "$tag" --arg pipeline "$pipeline" \
  --arg revision "$revision" --argjson pipeline_number "$pipeline_number" \
  --arg workflow_name "$workflow" --arg workflow "$CIRCLE_WORKFLOW_ID" \
  --arg name "$name" --arg job "$CIRCLE_WORKFLOW_JOB_ID" --arg kind "$kind" \
  --argjson number "$CIRCLE_BUILD_NUM" --argjson node "$CIRCLE_NODE_INDEX" \
  --arg input "$archive!$member" --arg use "$use" \
  --argjson bytes "$bytes" --arg sha256 "${digest%% *}" '
  { $project, $branch, $tag, $revision, $pipeline, $pipeline_number,
    $workflow_name, $workflow, $name, $job, $number, $node,
    $kind, $input, $use, $bytes, $sha256 }
' > "$scratch/source.json"
printf 'candidate=%s workflow=%s job=%s\n' "$revision" "$CIRCLE_WORKFLOW_ID" "$CIRCLE_WORKFLOW_JOB_ID"
wc -c "$measured"
printf '%s\n' "$digest"
mkdir -p "$tmp/d8"
mkdir "$output"
mv "$scratch/source.json" "$raw" "$output/"
