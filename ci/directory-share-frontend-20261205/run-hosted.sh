#!/usr/bin/env bash
# One exact FE-only proof. No application server, database, browser or deployment.
set -euo pipefail
umask 077
die() { printf 'DIRECTORY_SHARE_FE_REFUSED %s\n' "$1" >&2; exit 1; }
bounded() { timeout --kill-after=8s "$@"; }
[[ $# == 2 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == ilovedrrealty/realty-api &&
   ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 &&
   ${GITHUB_RUN_ATTEMPT:-} == 1 && ${GITHUB_REF:-} == refs/heads/codex-ci-directory-share-frontend-20261205 &&
   ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && ${GITHUB_RUN_ID:-} =~ ^[1-9][0-9]{0,19}$ ]] || die EXACT_HOSTED_EVENT_REQUIRED
ops="$1"; frontend="$2"
[[ "$ops" == "$GITHUB_WORKSPACE/frontend-ops" && "$frontend" == "$GITHUB_WORKSPACE/frontend-source" ]] || die EXACT_PATHS_REQUIRED
for checkout in "$ops" "$frontend"; do
  [[ $(realpath "$checkout") == "$checkout" && -z $(git -C "$checkout" status --porcelain=v1 --untracked-files=all) &&
     ! -e "$checkout/.env" && ! -L "$checkout/.env" ]] || die CLEAN_SOURCE_REQUIRED
done
recipe="$ops/ci/directory-share-frontend-20261205"
plan="$recipe/PLAN.json"
bounded 120s python3 -I -B "$recipe/verify-source.py" operations "$ops" "$GITHUB_SHA" || die FROZEN_OPERATIONS_REQUIRED
bounded 120s python3 -I -B "$recipe/verify-source.py" frontend "$ops" "$frontend" "$frontend" || die FROZEN_FRONTEND_REQUIRED
[[ -d ${RUNNER_TEMP:-} && $(realpath "$RUNNER_TEMP") == "$RUNNER_TEMP" ]] || die OWNED_RUNNER_SCRATCH_REQUIRED
nonce=$(python3 -I -B -c 'from uuid import uuid4;print(uuid4().hex)')
[[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || die EXACT_NONCE_REQUIRED
state=$(mktemp -d "$RUNNER_TEMP/ildr-directory-share-fe.XXXXXXXX")
label=org.ilovedrrealty.directory-share-fe
run_key="$GITHUB_RUN_ID-$nonce"
node_image='node:24.22.1-bookworm-slim@sha256:be8204d4bd327363357f532187b752ff62759c31bedf98e9e18fc08c9cbd605c'
uid="$(id -u):$(id -g)"
python3 -I -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_MARK'
import json,os,sys
from pathlib import Path
root=Path(sys.argv[1]);assert root.is_dir() and not root.is_symlink() and root.stat().st_uid==os.getuid()
fd=os.open(root/'OWNERSHIP.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as handle:
    json.dump({'run':sys.argv[2],'ops':sys.argv[3]},handle,sort_keys=True,separators=(',',':'));handle.flush();os.fsync(handle.fileno())
PY_MARK
owned() { [[ "$1" =~ ^[a-f0-9]{64}$ && $(bounded 15s docker inspect --type container --format "{{index .Config.Labels \"$label\"}}" "$1") == "$run_key" ]]; }
cleanup() {
  local code=$? clean=1 ids id
  trap - EXIT
  set +e
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  for id in $ids; do
    if owned "$id"; then bounded 20s docker rm -f -v "$id" >/dev/null 2>&1 || clean=0; else clean=0; fi
  done
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  [[ -z "$ids" ]] || clean=0
  if [[ "$state" == "$RUNNER_TEMP"/ildr-directory-share-fe.* && -d "$state" && ! -L "$state" && -O "$state" && $(realpath "$state") == "$state" ]] &&
     python3 -I -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_CLEAN_MARK'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);marker=root/'OWNERSHIP.json';info=marker.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and info.st_size<256
assert json.loads(marker.read_bytes())=={'run':sys.argv[2],'ops':sys.argv[3]}
PY_CLEAN_MARK
  then bounded 40s rm --recursive --force --one-file-system -- "$state" || clean=0
  else clean=0; fi
  [[ "$clean" == 1 && ! -e "$state" ]] || die OWNED_CLEANUP_UNVERIFIED
  printf 'DIRECTORY_SHARE_FE_OWNED_CLEANUP operations=%s run=%s attempt=1 containers_absent=true scratch_absent=true\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
  exit "$code"
}
trap cleanup EXIT
mkdir "$state/frontend-work" "$state/npm-cache"
git -C "$frontend" archive --format=tar HEAD >"$state/frontend.tar" || die TRACKED_ARCHIVE_REQUIRED
tar --extract --no-same-owner --file "$state/frontend.tar" --directory "$state/frontend-work" || die TRACKED_COPY_REQUIRED
verify_source() {
  bounded 120s python3 -I -B "$recipe/verify-source.py" frontend "$ops" "$frontend" "$state/frontend-work" || return 1
  [[ -z $(git -C "$frontend" status --porcelain=v1 --untracked-files=all) && -z $(git -C "$ops" status --porcelain=v1 --untracked-files=all) ]]
}
verify_source || die ARCHIVED_SOURCE_REQUIRED
bounded 180s docker pull --platform linux/amd64 "$node_image" >/dev/null || die PINNED_NODE_PULL_REQUIRED
[[ $(bounded 15s docker image inspect --format '{{.Os}}/{{.Architecture}}' "$node_image") == linux/amd64 ]] || die PINNED_NODE_PLATFORM_REQUIRED
runtime=(--label "$label=$run_key" --user "$uid" --read-only --cap-drop ALL --security-opt no-new-privileges:true
         --memory 8g --memory-swap 8g --pids-limit 256 --cpus 2 --tmpfs /tmp:rw,exec,size=128m --workdir /work
         --mount "type=bind,src=$state/frontend-work,dst=/work")
run_phase() {
  local phase="$1" seconds="$2" network="$3" id native=0 running
  shift 3
  local mounts=()
  [[ "$phase" == install ]] && mounts+=(--mount "type=bind,src=$state/npm-cache,dst=/npm-cache")
  id=$(bounded 25s docker create "${runtime[@]}" "${mounts[@]}" --network "$network" "$node_image" "$@") || die PHASE_CONTAINER_CREATE_REQUIRED
  owned "$id" || die OWNED_PHASE_CONTAINER_REQUIRED
  bounded "${seconds}s" docker start --attach "$id" >"$state/$phase.log" 2>&1 || native=$?
  running=$(bounded 15s docker inspect --type container --format '{{.State.Running}}' "$id") || die PHASE_STATE_REQUIRED
  if [[ "$running" == true ]]; then [[ "$native" != 0 ]] || native=124; bounded 15s docker stop --time 5 "$id" >/dev/null || die PHASE_STOP_REQUIRED; fi
  bounded 15s docker inspect --type container --format '{"state":{{json .State}},"memory":{{.HostConfig.Memory}},"swap":{{.HostConfig.MemorySwap}},"pids":{{.HostConfig.PidsLimit}},"nano_cpus":{{.HostConfig.NanoCpus}},"read_only":{{.HostConfig.ReadonlyRootfs}},"cap_drop":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},"network":{{json .HostConfig.NetworkMode}},"user":{{json .Config.User}}}' "$id" >"$state/$phase-state.json" || die PHASE_STATE_REQUIRED
  if [[ "$phase" == build ]]; then
    python3 -I -B "$recipe/check-result.py" "$phase" "$plan" "$state/$phase.log" "$state/$phase-state.json" "$native" "$uid" "$state/frontend-work" dashboard || die PHASE_ACCEPTANCE_REQUIRED
  else
    python3 -I -B "$recipe/check-result.py" "$phase" "$plan" "$state/$phase.log" "$state/$phase-state.json" "$native" "$uid" "$state/frontend-work" || die PHASE_ACCEPTANCE_REQUIRED
  fi
  verify_source || die PHASE_ALTERED_TRACKED_SOURCE
  owned "$id" && bounded 20s docker rm -v "$id" >/dev/null || die OWNED_PHASE_REMOVE_REQUIRED
  if bounded 10s docker inspect --type container "$id" >/dev/null 2>&1; then die PHASE_CONTAINER_ABSENCE_REQUIRED; fi
}
run_phase install 500 bridge env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1024 \
  npm_config_registry=https://registry.npmjs.org/ npm_config_userconfig=/tmp/ildr-user.npmrc npm_config_globalconfig=/tmp/ildr-global.npmrc \
  npm_config_cache=/npm-cache npm_config_update_notifier=false npm_config_audit=false npm_config_fund=false npm_config_ignore_scripts=true \
  npm_config_fetch_retries=0 npm_config_fetch_timeout=30000 \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js ci --ignore-scripts --no-audit --no-fund --include=dev --include=optional
run_phase tests 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  node --test --test-reporter=tap tests/contact-export.test.cjs tests/contact-sharing-roles.test.cjs tests/contact-share.test.cjs
run_phase typecheck 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js run typecheck --workspace=dashboard
run_phase build 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  npm_config_userconfig=/tmp/ildr-user.npmrc npm_config_globalconfig=/tmp/ildr-global.npmrc npm_config_cache=/tmp/npm \
  npm_config_audit=false npm_config_fund=false npm_config_update_notifier=false \
  VITE_API_URL=http://127.0.0.1:8918 VITE_LANDING_URL=http://127.0.0.1:8917 VITE_GOOGLE_CLIENT_ID=synthetic-ci.apps.googleusercontent.com \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js run build --workspace=dashboard
verify_source || die FINAL_EXACT_SOURCE_REQUIRED
printf 'DIRECTORY_SHARE_FE_ACCEPTED tests=true standalone_typecheck=true dashboard_build=true production_changed=false browser_tested=false\n'
