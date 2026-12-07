#!/usr/bin/env bash
# One focused synthetic FE lane; no backend, DB, Next, real model or providers.
set -euo pipefail
umask 077
die() { printf 'ADMIN_ACTION_UI_HOSTED_REFUSED %s\n' "$1" >&2; exit 1; }
bounded() { timeout --kill-after=8s "$@"; }
[[ $# == 2 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == ilovedrrealty/realty-api &&
   ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 &&
   ${GITHUB_RUN_ATTEMPT:-} == 1 && ${GITHUB_REF:-} == refs/heads/codex-ci-admin-actions-ui-20261207 &&
   ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && ${GITHUB_RUN_ID:-} =~ ^[1-9][0-9]{0,19}$ ]] || die EXACT_HOSTED_EVENT_REQUIRED
ops="$1"; frontend="$2"
[[ "$ops" == "$GITHUB_WORKSPACE/build-ops" && "$frontend" == "$GITHUB_WORKSPACE/frontend-source" ]] || die EXACT_CHECKOUT_PATHS_REQUIRED
recipe="$ops/ci/admin-actions-ui-20261207"
verify_host() { bounded 120s python3 -I -S -B "$recipe/verify-source.py" host "$ops" "$frontend"; }
verify_host || die EXACT_SOURCE_REQUIRED
[[ -d ${RUNNER_TEMP:-} && $(realpath "$RUNNER_TEMP") == "$RUNNER_TEMP" ]] || die HOST_SCRATCH_REQUIRED
nonce=$(python3 -I -S -B -c 'from uuid import uuid4; print(uuid4().hex)')
[[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || die NONCE_REQUIRED
state=$(mktemp -d "$RUNNER_TEMP/ildr-admin-actions-ui.XXXXXXXX")
label='org.ilovedrrealty.admin.actions.ui'
run_key="$GITHUB_RUN_ID-$nonce"
cleanup() {
  local status=$? clean=1 ids id
  trap - EXIT
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  for id in $ids; do
    if [[ "$id" =~ ^[a-f0-9]{64}$ && $(bounded 15s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$id") == "$run_key" ]]; then
      bounded 15s docker rm -f -v "$id" >/dev/null 2>&1 || clean=0
    else clean=0; fi
  done
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  [[ -z "$ids" ]] || clean=0
  if [[ "$state" == "$RUNNER_TEMP"/ildr-admin-actions-ui.* && $(realpath "$state") == "$state" && -O "$state" && ! -L "$state" ]]; then
    if python3 -I -S -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_OWNER'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);marker=root/'OWNERSHIP.json';info=marker.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and info.st_size<256
assert json.loads(marker.read_bytes())=={'run':sys.argv[2],'ops':sys.argv[3]}
PY_OWNER
    then bounded 40s rm --recursive --force --one-file-system -- "$state" || clean=0
    else clean=0; fi
  else clean=0; fi
  [[ ! -e "$state" && "$clean" == 1 ]] || die OWNED_CLEANUP_NOT_VERIFIED
  printf 'ADMIN_ACTION_UI_OWNED_CLEANUP operations=%s run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
  exit "$status"
}
trap cleanup EXIT
python3 -I -S -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_MARK'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);marker=root/'OWNERSHIP.json'
assert root.resolve(strict=True)==root and root.stat().st_uid==os.getuid() and stat.S_IMODE(root.stat().st_mode)==0o700 and not marker.exists()
with marker.open('x') as stream:json.dump({'run':sys.argv[2],'ops':sys.argv[3]},stream,separators=(',',':'))
os.chmod(marker,0o600)
PY_MARK
mkdir "$state/frontend-work" "$state/npm-cache" "$state/browser-run"
frontend_commit=adbe29b22f0073973b6c0762344d059129e6ced3
git -C "$frontend" archive --format=tar "$frontend_commit" | tar -xf - -C "$state/frontend-work" || die SOURCE_ARCHIVE_REQUIRED
verify_source() { bounded 120s python3 -I -S -B "$recipe/verify-source.py" copy "$ops" "$frontend" "$state/frontend-work"; }
verify_source || die COPIED_SOURCE_REQUIRED
(
  cd "$state/frontend-work"
  sha256sum --check --status <<'PACKAGE_PINS'
8df3c4c580c65694bc727488fc0ec02d88ab1577e5fa16c509f4897b58e60f33  package-lock.json
4f4587eb432013b20c771d3a045fb04b67d146794c47c007e805299d2c562a43  apps/dashboard/package.json
45893e6dfebaad4d2e73f7e7d6b26f176883bc1ba8c8dc025f188cc1b4d12344  apps/landing/package.json
PACKAGE_PINS
) || die EXISTING_PACKAGE_LOCK_REQUIRED
node_image='node:24.22.1-bookworm-slim@sha256:be8204d4bd327363357f532187b752ff62759c31bedf98e9e18fc08c9cbd605c'
browser_image='mcr.microsoft.com/playwright@sha256:ee15712262f017b8157421b212b12099146645f44b1bc5c0514cbbe6a229b1d0'
for image in "$node_image" "$browser_image"; do
  bounded 180s docker pull --platform linux/amd64 "$image" >/dev/null || die PINNED_IMAGE_PULL_REQUIRED
  [[ $(bounded 15s docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] || die PINNED_IMAGE_PLATFORM_REQUIRED
done
uid="$(id -u):$(id -g)"
inspect_state() {
  bounded 10s docker inspect --format '{"state":{{json .State}},"memory":{{.HostConfig.Memory}},"swap":{{.HostConfig.MemorySwap}},"pids":{{.HostConfig.PidsLimit}},"nano_cpus":{{.HostConfig.NanoCpus}},"read_only":{{.HostConfig.ReadonlyRootfs}},"cap_drop":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},"network":{{json .HostConfig.NetworkMode}},"user":{{json .Config.User}}}' "$1"
}
run_node() {
  local phase="$1" seconds="$2" network="$3" id native=0 running
  shift 3
  local extra=()
  [[ "$phase" == install ]] && extra+=(--mount "type=bind,src=$state/npm-cache,dst=/npm-cache")
  id=$(bounded 25s docker create --label "$label=$run_key" --user "$uid" --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --memory 8g --memory-swap 8g --pids-limit 256 --cpus 2 \
    --tmpfs /tmp:rw,exec,size=128m --workdir /work --network "$network" \
    --mount "type=bind,src=$state/frontend-work,dst=/work" "${extra[@]}" "$node_image" "$@") || die NODE_CREATE_REQUIRED
  [[ "$id" =~ ^[a-f0-9]{64}$ && $(bounded 10s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$id") == "$run_key" ]] || die OWNED_NODE_REQUIRED
  bounded "${seconds}s" docker start --attach "$id" >"$state/$phase.log" 2>&1 || native=$?
  running=$(bounded 10s docker inspect --format '{{.State.Running}}' "$id") || die NODE_STATE_REQUIRED
  if [[ "$running" == true ]]; then [[ "$native" != 0 ]] || native=124; bounded 20s docker stop --time 10 "$id" >/dev/null || die NODE_STOP_REQUIRED; fi
  inspect_state "$id" >"$state/$phase-state.json" || die NODE_STATE_REQUIRED
  bounded 25s python3 -I -S -B "$recipe/result.py" "$phase" "$state/$phase.log" "$state/$phase-state.json" "$native" "$uid" "$network" "$state/frontend-work" || die NODE_PHASE_REQUIRED
  bounded 15s docker rm -v "$id" >/dev/null || die NODE_REMOVE_REQUIRED
}
run_node install 500 bridge env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1024 \
  npm_config_registry=https://registry.npmjs.org/ npm_config_userconfig=/tmp/ildr-user.npmrc npm_config_globalconfig=/tmp/ildr-global.npmrc \
  npm_config_cache=/npm-cache npm_config_update_notifier=false npm_config_audit=false npm_config_fund=false npm_config_ignore_scripts=true \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js ci --ignore-scripts --no-audit --no-fund --include=dev --include=optional
verify_source || die INSTALL_ALTERED_SOURCE
run_node tests 240 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  node --test --test-reporter=tap tests/internal-assistant-actions.test.cjs
verify_source || die TESTS_ALTERED_SOURCE
run_node typecheck 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js run typecheck --workspace=dashboard
verify_source || die TYPES_ALTERED_SOURCE
for mode in off on; do
  [[ ! -e "$state/frontend-work/apps/dashboard/dist" ]] || die FRESH_BUILD_OUTPUT_REQUIRED
  enabled=(VITE_INTERNAL_ASSISTANT_ENABLED=true); [[ "$mode" == on ]] && enabled+=(VITE_INTERNAL_ASSISTANT_ACTIONS_ENABLED=true)
  run_node "build-$mode" 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
    npm_config_userconfig=/tmp/ildr-user.npmrc npm_config_globalconfig=/tmp/ildr-global.npmrc npm_config_cache=/tmp/npm \
    npm_config_audit=false npm_config_fund=false npm_config_update_notifier=false \
    VITE_API_URL=http://127.0.0.1:8918 VITE_LANDING_URL=http://127.0.0.1:4176 VITE_GOOGLE_CLIENT_ID=synthetic-ci.apps.googleusercontent.com \
    "${enabled[@]}" node /usr/local/lib/node_modules/npm/bin/npm-cli.js run build --workspace=dashboard
  [[ ! -e "$state/dashboard-$mode" ]] || die NEW_OWNED_DIST_REQUIRED
  mv -- "$state/frontend-work/apps/dashboard/dist" "$state/dashboard-$mode"
  verify_source || die BUILD_ALTERED_SOURCE
done
cp "$recipe/run-browser.mjs" "$state/browser-run/run-browser.mjs"
bounded 120s python3 -I -S -B "$recipe/prepare-browser.py" "$state/frontend-work" "$state/browser-run" "$nonce" "$frontend_commit" || die PINNED_BROWSER_ASSETS_REQUIRED
fixture=$(bounded 25s docker create --label "$label=$run_key" --user "$uid" --network none --read-only --init --cap-drop ALL \
  --security-opt no-new-privileges:true --memory 192m --memory-swap 192m --pids-limit 256 --cpus 2 --tmpfs /tmp:rw,size=32m \
  --mount "type=bind,src=$state/dashboard-on,dst=/dashboard-on,readonly" --mount "type=bind,src=$state/dashboard-off,dst=/dashboard-off,readonly" \
  --mount "type=bind,src=$state/browser-run,dst=/browser-run,readonly" --mount "type=bind,src=$recipe/serve-fixture.mjs,dst=/serve-fixture.mjs,readonly" \
  "$node_image" env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api node /serve-fixture.mjs) || die FIXTURE_CREATE_REQUIRED
[[ "$fixture" =~ ^[a-f0-9]{64}$ && $(bounded 10s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$fixture") == "$run_key" ]] || die OWNED_FIXTURE_REQUIRED
bounded 20s docker start "$fixture" >/dev/null || die FIXTURE_START_REQUIRED
ready=0
for _attempt in $(seq 1 30); do
  if bounded 5s docker exec "$fixture" node -e 'Promise.all([8918,4175,4176].map(p=>fetch("http://127.0.0.1:"+p+(p===8918?"/health":"/calculator"),{signal:AbortSignal.timeout(1500)}).then(r=>{if(r.status!==200)throw Error()}))).catch(()=>process.exit(1))' >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ "$ready" == 1 ]] || die OWNED_LOOPBACK_READY_REQUIRED
browser=$(bounded 25s docker create --label "$label=$run_key" --user "$uid" --network "container:$fixture" --read-only --init --cap-drop ALL \
  --security-opt no-new-privileges:true --memory 2g --memory-swap 2g --pids-limit 256 --cpus 2 --shm-size 256m \
  --tmpfs /tmp:rw,exec,size=256m --workdir /browser-run --mount "type=bind,src=$state/browser-run,dst=/browser-run,readonly" \
  "$browser_image" env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api \
  PLAYWRIGHT_BROWSERS_PATH=/ms-playwright node /browser-run/run-browser.mjs) || die BROWSER_CREATE_REQUIRED
[[ "$browser" =~ ^[a-f0-9]{64}$ && $(bounded 10s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$browser") == "$run_key" ]] || die OWNED_BROWSER_REQUIRED
native=0
bounded 420s docker start --attach "$browser" >"$state/browser.log" 2>&1 || native=$?
if [[ $(bounded 10s docker inspect --format '{{.State.Running}}' "$browser") == true ]]; then
  [[ "$native" != 0 ]] || native=124; bounded 20s docker stop --time 10 "$browser" >/dev/null || die BROWSER_STOP_REQUIRED
fi
inspect_state "$browser" >"$state/browser-state.json" || die BROWSER_STATE_REQUIRED
browser_ok=0; fixture_ok=0
bounded 25s python3 -I -S -B "$recipe/result.py" browser "$state/browser.log" "$state/browser-state.json" "$native" "$uid" "container:$fixture" "$state/frontend-work" || browser_ok=$?
bounded 20s docker stop --time 10 "$fixture" >/dev/null || die FIXTURE_STOP_REQUIRED
bounded 10s docker logs "$fixture" >"$state/fixture.log" 2>&1 || die FIXTURE_LOG_REQUIRED
inspect_state "$fixture" >"$state/fixture-state.json" || die FIXTURE_STATE_REQUIRED
fixture_native=$(bounded 10s docker inspect --format '{{.State.ExitCode}}' "$fixture")
bounded 25s python3 -I -S -B "$recipe/result.py" fixture "$state/fixture.log" "$state/fixture-state.json" "$fixture_native" "$uid" none "$state/frontend-work" || fixture_ok=$?
[[ "$browser_ok" == 0 && "$fixture_ok" == 0 ]] || die FOCUSED_UI_PROOF_REQUIRED
verify_source || die BROWSER_ALTERED_SOURCE
verify_host || die FINAL_EXACT_SOURCE_REQUIRED
printf 'ADMIN_ACTION_UI_HOSTED_RESULT operations=%s frontend=%s cases=28 standalone_tsc=true vite_builds=2 locales=2 journeys=18 geometries=4 synthetic_HTTP_only=true provider_calls=0 run=%s attempt=1\n' "$GITHUB_SHA" "$frontend_commit" "$GITHUB_RUN_ID"
