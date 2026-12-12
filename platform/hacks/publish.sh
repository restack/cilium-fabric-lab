#!/usr/bin/env bash
# Publish the working tree to the in-fabric Git server that Argo CD watches.
# Builds a commit from a throwaway index, so local branches and the real
# index are untouched (no need to commit while iterating on the lab).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REPO_URL="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["gitops"]["repository"])' "${ROOT}/lab/plan.yaml")"
BRANCH="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["gitops"]["revision"])' "${ROOT}/lab/plan.yaml")"

cd "${ROOT}"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
# git refuses an empty pre-existing index file, so point at a fresh path
export GIT_INDEX_FILE="${TMP}/index"
git add -A
TREE="$(git write-tree)"
COMMIT="$(git commit-tree "${TREE}" -m "lab snapshot $(date -u +%Y-%m-%dT%H:%M:%SZ)")"
unset GIT_INDEX_FILE

git push --force "${REPO_URL}" "${COMMIT}:refs/heads/${BRANCH}"
echo "published ${COMMIT:0:12} -> ${REPO_URL} (${BRANCH})"
