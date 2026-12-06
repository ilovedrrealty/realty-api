#!/usr/bin/env bash
# Fresh current633/TSC/builds, current107 sharing12, and genuine108 EN/ES UI.
set -euo pipefail
umask 077
die() { printf 'PLATFORM_VERIFY_REFUSED %s\n' "$1" >&2; exit 1; }
bounded() { timeout --kill-after=8s "$@"; }
[[ $# == 9 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == ilovedrrealty/realty-api &&
   ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 &&
   ${GITHUB_RUN_ATTEMPT:-} == 1 && ${GITHUB_REF:-} == refs/heads/codex-ci-platform-verification-20261206 &&
   ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && ${GITHUB_RUN_ID:-} =~ ^[1-9][0-9]{0,19}$ ]] || die HOSTED_EXACT_EVENT_REQUIRED
ops="$1"; frontend="$2"; baseline="$3"; backend="$4"; migration="$5"; relay="$6"; previous="$7"; reference="$8"; contact_helpers="$9"
[[ "$ops" == "$GITHUB_WORKSPACE/build-ops" && "$frontend" == "$GITHUB_WORKSPACE/frontend-source" &&
   "$baseline" == "$GITHUB_WORKSPACE/current-platform" && "$backend" == "$GITHUB_WORKSPACE/browser-backend" &&
   "$migration" == "$GITHUB_WORKSPACE/migration-relay" && "$relay" == "$GITHUB_WORKSPACE/browser-relay" &&
   "$previous" == "$GITHUB_WORKSPACE/browser-previous" && "$reference" == "$GITHUB_WORKSPACE/profile-baseline106" &&
   "$contact_helpers" == "$GITHUB_WORKSPACE/contact-helper-source" ]] || die EXACT_CHECKOUT_PATHS_REQUIRED
recipe="$ops/ci/platform-verification-20261206"
verify_host() { bounded 120s python3 -I -B "$recipe/verify-source.py" host "$ops" "$frontend" "$baseline" "$backend" "$migration" "$relay" "$previous" "$reference" "$contact_helpers"; }
verify_host || die EXACT_FROZEN_SOURCES_REQUIRED
backend_commit=2cb9baf8a883dcdb4085406cba51ac210734477f
backend_tree=13fd16765050bc213a82b66c21b02cb3cccb19b8
frontend_commit=649124c1d45ca28e1decfe1605d55bbea84dc1ad
frontend_tree=9a3d1fe3bbbbdce3f5ca735f5843285f5761a6b3
frontend_paths=649
printf 'CUSTOMER_WORKFLOWS_BUILD_SCOPE current_tests_required=633 current_files_required=72 standalone_tsc_required=true privacy_compatible_api=true publication_candidate=true fresh_builds=required phases=2 retained_signup21_only=true\n'
python3 -I -B - "$baseline/requirements.txt" "$backend/requirements.txt" <<'PY_REQUIREMENTS'
from pathlib import Path
import sys
assert Path(sys.argv[2]).read_bytes()==Path(sys.argv[1]).read_bytes()+b'openpyxl==3.1.5\ndefusedxml==0.7.1\net-xmlfile==2.0.0\n'
PY_REQUIREMENTS
[[ -d ${RUNNER_TEMP:-} && $(realpath "$RUNNER_TEMP") == "$RUNNER_TEMP" ]] || die HOST_SCRATCH_REQUIRED
nonce=$(python3 -I -B -c 'from uuid import uuid4; print(uuid4().hex)')
[[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || die EXACT_NONCE_REQUIRED
state=$(mktemp -d "$RUNNER_TEMP/ildr-integrated.XXXXXXXX")
label='org.ilovedrrealty.customer.workflows.acceptance'
run_key="$GITHUB_RUN_ID-$nonce"
app_image="ildr-platform-browser:$run_key"
cleanup() {
  local status=$? clean=1 ids id
  trap - EXIT
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  for id in $ids; do
    if [[ "$id" =~ ^[a-f0-9]{64}$ && $(bounded 15s docker inspect --type container --format "{{index .Config.Labels \"$label\"}}" "$id") == "$run_key" ]]; then
      bounded 15s docker rm -f -v "$id" >/dev/null 2>&1 || clean=0
    else
      clean=0
    fi
  done
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  [[ -z "$ids" ]] || clean=0
  images=$(bounded 15s docker image ls -q --no-trunc --filter "label=$label=$run_key" | sort -u) || clean=0
  if [[ -n "$images" ]]; then
    tagged=$(bounded 15s docker image inspect --format '{{.Id}}' "$app_image") || clean=0
    if [[ "$images" =~ ^sha256:[a-f0-9]{64}$ && "$images" == "$tagged" ]]; then
      bounded 15s docker image rm "$app_image" >/dev/null 2>&1 || clean=0
    else
      clean=0
    fi
  fi
  images=$(bounded 15s docker image ls -q --no-trunc --filter "label=$label=$run_key") || clean=0
  [[ -z "$images" ]] || clean=0
  if [[ "$state" == "$RUNNER_TEMP"/ildr-integrated.* && $(realpath "$state") == "$state" && -O "$state" && ! -L "$state" ]]; then
    if python3 -I -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_OWNER_VERIFY'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);marker=root/'OWNERSHIP.json';info=marker.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and info.st_size<256
assert json.loads(marker.read_bytes())=={'run':sys.argv[2],'ops':sys.argv[3]}
PY_OWNER_VERIFY
    then bounded 40s rm --recursive --force --one-file-system -- "$state" || clean=0
    else clean=0; fi
  else
    clean=0
  fi
  [[ ! -e "$state" && "$clean" == 1 ]] || die OWNED_CLEANUP_NOT_VERIFIED
  printf 'INTEGRATED_FRONTEND_OWNED_CLEANUP operations=%s run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
  exit "$status"
}
trap cleanup EXIT
python3 -I -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_OWNER_MARK'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);marker=root/'OWNERSHIP.json'
assert root.is_absolute() and root.resolve(strict=True)==root and root.is_dir() and not root.is_symlink()
assert root.stat().st_uid==os.getuid() and stat.S_IMODE(root.stat().st_mode)==0o700 and not marker.exists()
with marker.open('x') as stream:json.dump({'run':sys.argv[2],'ops':sys.argv[3]},stream,separators=(',',':'))
os.chmod(marker,0o600)
PY_OWNER_MARK
mkdir "$state/frontend-work" "$state/npm-cache"
source_repo="$frontend"
git -C "$source_repo" archive --format=tar "$frontend_commit" | tar -xf - -C "$state/frontend-work" || die ARCHIVE_REQUIRED
printf 'PLATFORM_FRONTEND_DIRECT_SOURCE commit=%s tree=%s review_base=06d7f74965896ae23d47e7701fc1dbfd9815cc40 paths=%s\n' \
  "$frontend_commit" "$frontend_tree" "$frontend_paths"
verify_source() {
  bounded 120s python3 -I -B "$recipe/verify-source.py" copy "$ops" "$frontend" "$state/frontend-work"
}
verify_source || die ARCHIVED_FRONTEND_MISMATCH
python3 -I -B - "$state/frontend-work/tests" <<'PY_TEST_FILES'
from pathlib import Path
import sys
assert len(list(Path(sys.argv[1]).glob('*.test.cjs')))==72
PY_TEST_FILES
(
  cd "$state/frontend-work"
  sha256sum --check --status <<'PINS'
8df3c4c580c65694bc727488fc0ec02d88ab1577e5fa16c509f4897b58e60f33  package-lock.json
4f4587eb432013b20c771d3a045fb04b67d146794c47c007e805299d2c562a43  apps/dashboard/package.json
45893e6dfebaad4d2e73f7e7d6b26f176883bc1ba8c8dc025f188cc1b4d12344  apps/landing/package.json
PINS
) || die PACKAGE_SHA256_REQUIRED

node_image='node:24.22.1-bookworm-slim@sha256:be8204d4bd327363357f532187b752ff62759c31bedf98e9e18fc08c9cbd605c'
bounded 180s docker pull --platform linux/amd64 "$node_image" >/dev/null || die PINNED_NODE_PULL_FAILED
[[ $(bounded 15s docker image inspect --format '{{.Os}}/{{.Architecture}}' "$node_image") == linux/amd64 ]] || die PINNED_NODE_PLATFORM_REQUIRED
prepare=(--rm --label "$label=$run_key" --user "$(id -u):$(id -g)" --read-only --cap-drop ALL
         --security-opt no-new-privileges:true --memory 8g --memory-swap 8g --pids-limit 256 --cpus 2
         --tmpfs /tmp:rw,exec,size=128m --workdir /work)
node_root="$state/frontend-work"
run_node() {
  local phase="$1" seconds="$2" network="$3" id native=0 running
  shift 3
  local extra=()
  [[ "$phase" == install ]] && extra+=(--mount "type=bind,src=$state/npm-cache,dst=/npm-cache")
  id=$(bounded 25s docker create --label "$label=$run_key" --user "$(id -u):$(id -g)" --read-only \
    --cap-drop ALL --security-opt no-new-privileges:true --memory 8g --memory-swap 8g --pids-limit 256 --cpus 2 \
    --tmpfs /tmp:rw,exec,size=128m --workdir /work --network "$network" \
    --mount "type=bind,src=$node_root,dst=/work" "${extra[@]}" "$node_image" "$@") || die NODE_CREATE_REQUIRED
  [[ "$id" =~ ^[a-f0-9]{64}$ && $(bounded 10s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$id") == "$run_key" ]] || die OWNED_NODE_REQUIRED
  bounded "${seconds}s" docker start --attach "$id" >"$state/$phase.log" 2>&1 || native=$?
  running=$(bounded 10s docker inspect --format '{{.State.Running}}' "$id") || die NODE_STATE_REQUIRED
  if [[ "$running" == true ]]; then [[ "$native" != 0 ]] || native=124; bounded 20s docker stop --time 10 "$id" >/dev/null || die NODE_STOP_REQUIRED; fi
  bounded 10s docker inspect --format '{"state":{{json .State}},"memory":{{.HostConfig.Memory}},"swap":{{.HostConfig.MemorySwap}},"pids":{{.HostConfig.PidsLimit}},"nano_cpus":{{.HostConfig.NanoCpus}},"read_only":{{.HostConfig.ReadonlyRootfs}},"cap_drop":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},"network":{{json .HostConfig.NetworkMode}},"user":{{json .Config.User}}}' "$id" >"$state/$phase-state.json" || die NODE_STATE_REQUIRED
  bounded 25s python3 -I -S -B "$recipe/frontend-result.py" "$phase" "$state/$phase.log" "$state/$phase-state.json" "$native" "$(id -u):$(id -g)" "$network" "$node_root" || die CURRENT_NODE_PHASE_REQUIRED
  bounded 15s docker rm -v "$id" >/dev/null || die NODE_REMOVE_REQUIRED
}
native=0
run_node install 500 bridge env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1024 \
  npm_config_registry=https://registry.npmjs.org/ npm_config_userconfig=/tmp/ildr-user.npmrc \
  npm_config_globalconfig=/tmp/ildr-global.npmrc npm_config_cache=/npm-cache \
  npm_config_update_notifier=false npm_config_audit=false npm_config_fund=false npm_config_ignore_scripts=true \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js ci --ignore-scripts --no-audit --no-fund --include=dev --include=optional
python3 -I -B - "$state/install.log" "$native" <<'PY' || die LOCKED_INSTALL_REQUIRED
from pathlib import Path
import re, sys

with Path(sys.argv[1]).open("rb") as log:
    log.seek(max(0, Path(sys.argv[1]).stat().st_size - 131072))
    data = log.read(131072)
allowed = {b'ENOSPC', b'ENOMEM', b'EINTEGRITY', b'EAI_AGAIN', b'ENOTFOUND', b'ETIMEDOUT', b'ECONNRESET', b'E429', b'E502', b'E503', b'E504', b'EACCES', b'EUSAGE'}
codes = set(re.findall(rb"(?m)^npm (?:error|ERR!) code ([A-Z0-9_]{2,45})\s*$", data)) & allowed
print(f"INTEGRATED_FRONTEND_INSTALL native={int(sys.argv[2])} codes=" + (b",".join(sorted(codes)).decode("ascii") or "none"))
assert sys.argv[2] == "0"
PY
verify_source || die INSTALLED_FRONTEND_MISMATCH

run_node tests 600 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  sh -c 'node --test --test-reporter=tap tests/*.test.cjs'
verify_source || die TESTS_ALTERED_SOURCE
run_node typecheck 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  node /usr/local/lib/node_modules/npm/bin/npm-cli.js run typecheck --workspace=dashboard
verify_source || die TYPECHECK_ALTERED_SOURCE

native=0
run_node dashboard 360 none env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
  npm_config_userconfig=/tmp/ildr-user.npmrc npm_config_globalconfig=/tmp/ildr-global.npmrc \
  npm_config_cache=/tmp/npm npm_config_audit=false npm_config_fund=false npm_config_update_notifier=false \
  VITE_API_URL=http://127.0.0.1:8918 VITE_LANDING_URL=http://127.0.0.1:8917 \
  VITE_GOOGLE_CLIENT_ID=synthetic-ci.apps.googleusercontent.com \
  sh -c 'npm run build --workspace=dashboard'
python3 -I -B - "$state/dashboard.log" "$state/frontend-work/apps/dashboard/dist/index.html" "$native" <<'PY' || die ACTUAL_DASHBOARD_BUILD_REQUIRED
from pathlib import Path
import re, sys

log, index = map(Path, sys.argv[1:3])
assert log.stat().st_size <= 1048576
data = log.read_bytes()
if sys.argv[3] != "0":
    for file, line, col, code in re.findall(
        rb"(?m)^((?:src|\.\./\.\./packages)/[A-Za-z0-9_./-]+\.(?:ts|tsx))\(([0-9]{1,5}),([0-9]{1,5})\): error (TS[0-9]{4}):", data
    )[:12]:
        print(f"INTEGRATED_DASHBOARD_DIAGNOSTIC {file.decode()}:{line.decode()}:{col.decode()} {code.decode()}")
    print(f"INTEGRATED_DASHBOARD native={int(sys.argv[3])}")
    raise SystemExit(1)
assert b"vite build" in data and index.is_file() and not index.is_symlink()
assert b"127.0.0.1:8918" in b"".join(f.read_bytes() for f in index.parent.glob("assets/*.js") if f.is_file())
print("CUSTOMER_WORKFLOWS_DASHBOARD native=0 build=success standalone_typecheck=current_actual0")
PY
verify_source || die DASHBOARD_ALTERED_SOURCE

tools="$recipe"
diagnostic_tools="$tools"
cat >"$state/fixture-launch.py" <<'PY_FIXTURE_IDENTITY'
from hashlib import sha256
from importlib.util import module_from_spec,spec_from_file_location
import os
from pathlib import Path
import sys
source=Path('/ci-tools/platform-verification-20261206/serve_fixture.py')
if not (source.is_file() and not source.is_symlink() and os.statvfs(source).f_flag & os.ST_RDONLY
        and sha256(source.read_bytes()).hexdigest()=='a22a3ed7ef309396a7de9c261a323599aaa0a30d4de7732f91e4b63504b813f5'):
    raise SystemExit(1)
spec=spec_from_file_location('owned_current_platform_fixture',source);module=module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
if (module.COMMIT,module.TREE)!=('2cb9baf8a883dcdb4085406cba51ac210734477f','13fd16765050bc213a82b66c21b02cb3cccb19b8'):raise SystemExit(1)
try:module.run()
except BaseException as error:
    if not module.REPORTED:module.diagnostic('CUSTOMER_WORKFLOWS_FIXTURE_FAILURE',error)
    sys.exit(1)
PY_FIXTURE_IDENTITY
driver_tools="$tools"
inbox_helpers="$ops/ci/native-inbox/verify.py"
landing_server="$ops/ci/buyer-phone/serve-landing.mjs"
dockerfile="$migration/ci/migration/services163.Dockerfile"
dashboard_server="$relay/ci/platform-browser/accepted/serve_dashboard_fixture.mjs"
printf '%s  %s\n' \
  e546d8c5668b87ef28e604107bbb330e6f4b3873cf0208b4d24ca378bd0851f9 "$dockerfile" \
  29e0041be48ea60430b9166c65f00190cf726452a0e62979a6075156f9b81ff3 "$dashboard_server" \
  f03f06dae7c31f3415dad15492ff581ff94f6c87a519449f84d64780c10e0cbd "$landing_server" \
  388fcae33bf63234df9739ac7405c1a2d49b4914af2a32d56e9023fdb7ed144e "$inbox_helpers" | sha256sum --check --status || die ACCEPTED_RUNTIME_TOOLS_REQUIRED
python_digest='sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60'
python_image="docker.io/library/python:3.11-slim@$python_digest"
postgres_image='docker.io/library/postgres:17.6@sha256:b86568d3e0fe1dfaeff52714f9da36f206a30e4c49131b82bf96982d78627409'
browser_image='mcr.microsoft.com/playwright@sha256:ee15712262f017b8157421b212b12099146645f44b1bc5c0514cbbe6a229b1d0'
for image in "$python_image" "$postgres_image" "$browser_image"; do
  bounded 180s docker pull --platform linux/amd64 "$image" >/dev/null || die PINNED_RUNTIME_IMAGE_PULL_FAILED
  [[ $(bounded 15s docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] || die EXACT_RUNTIME_IMAGE_PLATFORM_REQUIRED
done
mkdir "$state/python-context" "$state/fixtures" "$state/browser-run"
cp "$baseline/requirements.txt" "$state/python-context/requirements.txt"
cp "$dockerfile" "$state/python-context/Dockerfile"
cat >>"$state/python-context/Dockerfile" <<'DOCKER_READERS'
RUN mkdir -p /opt/contact-import && /usr/local/bin/python -I -B -c "import importlib.metadata as m,json,re;from pathlib import Path;Path('/opt/contact-import/baseline-inventory.json').write_text(json.dumps({re.sub(r'[-_.]+','-',d.metadata['Name'].lower()):d.version for d in m.distributions()},sort_keys=True))"
RUN mkdir -p /opt/assignment-native && cp /opt/contact-import/baseline-inventory.json /opt/assignment-native/baseline-inventory.json
COPY readers.txt /opt/contact-import/readers.txt
RUN /usr/local/bin/python -I -B -m pip install --retries 0 --timeout 30 --no-cache-dir --no-compile --no-deps --only-binary=:all: --require-hashes --requirement /opt/contact-import/readers.txt \
    && /usr/local/bin/python -I -B -m pip check
DOCKER_READERS
cat >"$state/python-context/readers.txt" <<'READER_WHEELS'
openpyxl==3.1.5 --hash=sha256:5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2
defusedxml==0.7.1 --hash=sha256:a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61
et-xmlfile==2.0.0 --hash=sha256:7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa
READER_WHEELS

cp -R "$tools/." "$state/browser-run/"
cp "$driver_tools/run-browser.mjs" "$state/browser-run/run-browser.mjs"
bounded 600s docker build --platform linux/amd64 --pull=false --quiet --label "$label=$run_key" \
  --build-arg "PYTHON_DIGEST=$python_digest" --file "$state/python-context/Dockerfile" --tag "$app_image" "$state/python-context" \
  >"$state/python-build.log" 2>&1 || die PINNED_API_DEPENDENCIES_REQUIRED

python3 -I -B - "$state/frontend-work" "$state/browser-run" <<'PY_BROWSER'
import base64, hashlib, io, json, tarfile, urllib.request
from pathlib import Path, PurePosixPath
import sys
workspace, browser = map(Path, sys.argv[1:])
output = workspace/'apps/dashboard/dist'
assert (output/'index.html').is_file() and (output/'templates/contact-import.csv').is_file()
for language in ('en', 'es'):
    def copy(name):
        return json.loads((workspace/f'apps/dashboard/src/locale/{language}/{name}.json').read_bytes())
    (browser/f'{language}.json').write_text(json.dumps({'admin':copy('admin'),'nav':copy('nav'),'communications':copy('communications'),'professionals':copy('professionals'),'auth':json.loads((workspace/f'apps/landing/src/locales/{language}/auth.json').read_bytes())},ensure_ascii=False),encoding='utf-8')
url = 'https://registry.npmjs.org/playwright-core/-/playwright-core-1.64.1.tgz'
with urllib.request.urlopen(url, timeout=30) as response:
    assert response.geturl() == url
    raw = response.read(20 * 1024 * 1024 + 1)
assert 0 < len(raw) <= 20 * 1024 * 1024
assert base64.b64encode(hashlib.sha512(raw).digest()).decode() == 'BC4s8y6SEVA6Q1rSxZTto8hI1KUI3xXlHGZgvGqP4IqPdI/a6FX9H29IDNz7vKo9l21b6LfYosScPL6M3xxyDQ=='
target = browser/'node_modules/playwright-core'
target.mkdir(parents=True)
with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
    members = archive.getmembers()
    assert len(members) <= 6000 and sum(member.size for member in members) <= 90 * 1024 * 1024
    for member in members:
        parts = PurePosixPath(member.name).parts
        assert parts and parts[0] == 'package' and '..' not in parts and (member.isdir() or member.isfile())
        path = target.joinpath(*parts[1:])
        if member.isdir():
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(archive.extractfile(member).read())
assert json.loads((target/'package.json').read_bytes())['version'] == '1.64.1'
PY_BROWSER

pg=$(bounded 25s docker create --label "$label=$run_key" --network none \
  --security-opt no-new-privileges:true --memory 768m --memory-swap 768m --pids-limit 96 --cpus 1 \
  --tmpfs /var/lib/postgresql/data:rw,size=384m \
  --env POSTGRES_HOST_AUTH_METHOD=trust --env POSTGRES_DB=postgres \
  "$postgres_image" postgres -p 55449 -h 127.0.0.1) || die POSTGRES_CREATE_FAILED
[[ "$pg" =~ ^[a-f0-9]{64}$ && $(bounded 15s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$pg") == "$run_key" &&
   $(bounded 15s docker inspect --format '{{.HostConfig.NetworkMode}}' "$pg") == none ]] || die OWNED_LOOPBACK_DATABASE_REQUIRED
bounded 25s docker start "$pg" >/dev/null || die POSTGRES_START_FAILED
ready=0
for ((attempt=0; attempt<60; attempt++)); do
  if bounded 3s docker exec "$pg" pg_isready -h 127.0.0.1 -p 55449 -U postgres -d postgres >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ "$ready" == 1 && $(bounded 5s docker exec "$pg" ls /sys/class/net) == lo ]] || die POSTGRES_READY_REQUIRED
bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -c 'CREATE ROLE anon NOLOGIN NOINHERIT; CREATE ROLE authenticated NOLOGIN NOINHERIT; CREATE ROLE service_role NOLOGIN NOINHERIT' \
  >/dev/null || die SYNTHETIC_DATABASE_ROLES_REQUIRED
[[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres \
  -v ON_ERROR_STOP=1 -c 'SHOW server_version_num') == 170006 ]] || die EXACT_POSTGRES_REQUIRED

runtime=(--label "$label=$run_key" --network "container:$pg" --user "$(id -u):$(id -g)" --read-only --init
         --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 256 --cpus 2)
# Retained old signup21 only; current assignment native53 is a separate required lane.
printf 'CUSTOMER_WORKFLOWS_RETAINED_NATIVE tested_commit=26ca867a1008868f7dc5f322d28dc289a7763980 tested_tree=3a30b7e8c5b53827b97374c18806a7cb03ef9c5c tests=21 errors=0 failures=0 skipped=0 providers=0 current_native_tests=false unchanged_signup21_only=true run=45914574770 job=140230615311 primary_sha256=4246446edd27d15f895a679e9f5eb93a4b71e9f1d9268b4661ff0ca50b21e4d8 independent_phase_receipt_sha256=167b65b4918f3c091396b85155cf3fabab1ea00928a52c3f9403b48c7267d754\n'

printf 'CUSTOMER_WORKFLOWS_RETAINED_ASSIGNMENT_NATIVE tests=53 assignment=28 admin_assignment=8 lead_tracking=17 current_native_tests=false unchanged_assignment_source_only=true current_professional_native=false run=45927195017 job=140271195854 source=4880569cd1efefcc63b129bffa9e31373d5d5960 primary_sha256=6bf8097b72fd9012a319cf594c9b750534c395c3d5b7b63a2bf9c6a712bb037a root_receipt_sha256=fe84fb8175127283e216528a469172e1674d343dbb37684ef37483846858496b independent_receipt_sha256=f6628a6723eb7da0b0bf93cb9de84d3f1aa7652f7e9c7d211d21d3844370c294 live_provider_calls=0\n'

printf 'CUSTOMER_WORKFLOWS_RETAINED_PROFESSIONAL_NATIVE tests=50 professionals=37 paused=6 catalog=7 current_native_tests=false source=f9315a9fee76f46df7ecbf8e5d67d26de1bd2d4b run=45945871950 job=140330315020 primary_sha256=f6c845f8ec51ae595b2beea7cfece054b3fdcb862cc2c0bb260e7a81a2106bfd unchanged_models_migrations_professional_source=true live_provider_calls=0\n'

# Fresh model-created107 schema on a separately marked DB; not a migration claim.
unit_db=ildr_platform_test_20261025
contact_marker="ildr-contact-sharing-roles-ci:$nonce"
contact_start=$(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'SELECT pg_postmaster_start_time()::text')
[[ -n "$contact_start" && $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die FRESH_CONTACT_DATABASE_REQUIRED
bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE $unit_db TEMPLATE template0" -c "COMMENT ON DATABASE $unit_db IS '$contact_marker'" >/dev/null || die CONTACT_DATABASE_CREATE_REQUIRED
contact=$(bounded 25s docker create --label "$label=$run_key" --network "container:$pg" \
  --user "$(id -u):$(id -g)" --read-only --init --cap-drop ALL --security-opt no-new-privileges:true \
  --pids-limit 192 --cpus 2 --memory 1536m --memory-swap 1536m --tmpfs /tmp:rw,exec,size=128m \
  --mount "type=bind,src=$backend,dst=/application,readonly" --mount "type=bind,src=$ops/ci,dst=/ci-tools,readonly" \
  --mount "type=bind,src=$contact_helpers,dst=/contact-helpers,readonly" "$app_image" \
  env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
  GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api ILDR_BROWSER_APPLICATION_ROOT=/application ILDR_BROWSER_CI_NONCE="$nonce" \
  python -I -B /ci-tools/platform-verification-20261206/contact-verify.py contacts) || die CONTACT_CONTAINER_CREATE_REQUIRED
[[ "$contact" =~ ^[a-f0-9]{64}$ && $(bounded 10s docker inspect --format "{{index .Config.Labels \"$label\"}}" "$contact") == "$run_key" ]] || die OWNED_CONTACT_CLIENT_REQUIRED
contact_native=0
bounded 180s docker start --attach "$contact" >"$state/contacts.log" 2>&1 || contact_native=$?
read -r contact_exit contact_running contact_oom <<<"$(bounded 10s docker inspect --format '{{.State.ExitCode}} {{.State.Running}} {{.State.OOMKilled}}' "$contact")"
[[ "$contact_native" =~ ^[0-9]{1,3}$ && "$contact_exit" =~ ^[0-9]{1,3}$ && "$contact_running" =~ ^(true|false)$ && "$contact_oom" =~ ^(true|false)$ ]] || die TYPED_CONTACT_PROCESS_REQUIRED
contact_ok=0
python3 -I -S -B "$recipe/contact-result.py" contacts "$state/contacts.log" "$contact_native" "$contact_exit" "$contact_running" "$contact_oom" || contact_ok=1
if [[ "$contact_running" == true ]]; then bounded 20s docker stop --time 10 "$contact" >/dev/null || die CONTACT_STOP_REQUIRED; fi
[[ $(bounded 10s docker inspect --format '{{.State.Running}}' "$contact") == false && $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$unit_db'") == "$contact_marker" ]] || die CONTACT_DROP_GUARD_REQUIRED
bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE $unit_db" >/dev/null || die CONTACT_DROP_REQUIRED
[[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die CONTACT_ABSENCE_REQUIRED
bounded 15s docker rm -v "$contact" >/dev/null || die CONTACT_REMOVE_REQUIRED
read -r contact_pg_running contact_pg_oom <<<"$(bounded 10s docker inspect --format '{{.State.Running}} {{.State.OOMKilled}}' "$pg")"
[[ "$contact_ok" == 0 && "$contact_pg_running" == true && "$contact_pg_oom" == false && $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'SELECT pg_postmaster_start_time()::text') == "$contact_start" ]] || die CURRENT107_CONTACT12_ACCEPTANCE_REQUIRED
printf 'PLATFORM_VERIFY_CURRENT_CONTACT12 tests=12 models=107 model_created=true genuine_migration=false db_absent=true client_stopped=true pg_same_start=true providers=0\n'

dashboard=$(bounded 25s docker create "${runtime[@]}" --memory 192m --memory-swap 192m \
  --tmpfs /tmp:rw,size=32m --mount "type=bind,src=$state/frontend-work/apps/dashboard/dist,dst=/dashboard-dist,readonly" \
  --mount "type=bind,src=$dashboard_server,dst=/serve-dashboard.mjs,readonly" "$node_image" \
  env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api \
  node /serve-dashboard.mjs) || die DASHBOARD_SERVER_CREATE_FAILED
bounded 20s docker start "$dashboard" >/dev/null || die STATIC_SERVER_START_FAILED

phases=(en es)
drivers=(run-browser.mjs run-browser.mjs)
for index in "${!phases[@]}"; do
  phase="${phases[$index]}"
  phase_root="$state/frontend-$phase"
  python3 -I -B - "$state" "$phase" <<'PY_PHASE_COPY'
from pathlib import Path
import os,shutil,sys
state=Path(sys.argv[1]);phase=sys.argv[2];source=state/'frontend-work';target=state/('frontend-'+phase)
assert phase in ('en','es') and state.is_absolute() and state.resolve(strict=True)==state and not state.is_symlink()
assert not target.exists() and not target.is_symlink()
for root in (source,source/'apps/landing'):
    for name in ('.next','out'):assert not (root/name).exists() and not (root/name).is_symlink()
shutil.copytree(source,target,symlinks=True)
assert target.resolve(strict=True)==target and target.stat().st_uid==os.getuid()
print('PLATFORM_VERIFY_LOCALE_COPY locale='+phase+' fresh_output=true source_root_distinct=true',flush=True)
PY_PHASE_COPY
  bounded 120s python3 -I -B "$recipe/verify-source.py" copy "$ops" "$frontend" "$phase_root" || die EXACT_LOCALE_COPY_REQUIRED
  phase_nonce=$(python3 -I -B -c 'from uuid import uuid4; print(uuid4().hex)')
  [[ "$phase_nonce" =~ ^[a-f0-9]{32}$ ]] || die PHASE_NONCE_REQUIRED
  db="ildr_browser_ci_$phase_nonce"
  marker="ildr-customer-workflows-browser-ci:$phase_nonce:$phase"
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE $db" -c "COMMENT ON DATABASE $db IS '$marker'" >/dev/null || die OWNED_PHASE_DATABASE_REQUIRED
  mkdir "$state/fixtures/$phase"
  [[ ! -e "$state/fixtures/$phase/browser-phase.json" && ! -L "$state/fixtures/$phase/browser-phase.json" ]] || die INITIAL_BROWSER_PHASE_ABSENCE_REQUIRED
  api=$(bounded 25s docker create "${runtime[@]}" --memory 2g --memory-swap 2g --tmpfs /tmp:rw,exec,size=128m \
    --mount "type=bind,src=$backend,dst=/application,readonly" --mount "type=bind,src=$previous,dst=/previous,readonly" --mount "type=bind,src=$reference,dst=/baseline106,readonly" --mount "type=bind,src=$ops/ci,dst=/ci-tools,readonly" \
    --mount "type=bind,src=$state/fixtures/$phase,dst=/browser-fixtures" --mount "type=bind,src=$state/fixture-launch.py,dst=/fixture-launch.py,readonly" "$app_image" \
    env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
    GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api ILDR_BROWSER_CI_NONCE="$phase_nonce" \
    ILDR_BROWSER_CI_OPERATIONS="$GITHUB_SHA" ILDR_BROWSER_CI_FRONTEND="$frontend_commit" \
    python -I -B /fixture-launch.py "$phase") || die API_CREATE_FAILED
  bounded 20s docker start "$api" >/dev/null || die API_START_FAILED
  ready=0
  for ((attempt=0; attempt<240; attempt++)); do
    if [[ -f "$state/fixtures/$phase/fixtures.json" ]] && bounded 4s docker exec "$api" python -I -B -c \
      'import urllib.request; assert all(urllib.request.urlopen(url,timeout=2).status==200 for url in ("http://127.0.0.1:8918/health","http://127.0.0.1:4175/users"))' >/dev/null 2>&1; then
      ready=1; break
    fi
    [[ $(bounded 4s docker inspect --format '{{.State.Running}}' "$api") == true ]] || break
    sleep 1
  done
  if [[ "$ready" != 1 ]]; then
    bounded 8s docker logs "$api" >"$state/api-$phase.log" 2>&1 || true
    python3 -I -B "$diagnostic_tools/check-result.py" api "$state/api-$phase.log" 1 "$phase" || true
    bounded 35s docker stop --time 25 "$api" >/dev/null || die FAILED_API_STOP_REQUIRED
    [[ $(bounded 5s docker inspect --format '{{.State.Running}}' "$api") == false &&
       $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
         -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$db'") == "$marker" ]] || die FAILED_PHASE_DROP_GUARD_REQUIRED
    bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
      -c "DROP DATABASE $db" >/dev/null || die FAILED_PHASE_DATABASE_DROP_REQUIRED
    [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
      -c "SELECT count(*) FROM pg_database WHERE datname='$db'") == 0 ]] || die FAILED_PHASE_DATABASE_ABSENCE_REQUIRED
    bounded 15s docker rm -v "$api" >/dev/null || die FAILED_PHASE_API_REMOVAL_REQUIRED
    printf 'CUSTOMER_WORKFLOWS_DATABASE_ABSENCE phase=%s count=0 api_ready=false\n' "$phase"
    die ACTUAL_PHASE_API_REQUIRED
  fi
  landing_native=0
  node_root="$phase_root"
  run_node "landing-$phase" 480 "container:$pg" env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp CI=true NODE_OPTIONS=--max-old-space-size=1536 \
    NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_API_URL=http://127.0.0.1:8918 NEXT_PUBLIC_SITE_ENV=ci \
    NEXT_PUBLIC_DASHBOARD_URL=http://127.0.0.1:4175 \
    sh -c 'npm run build --workspace=landing'
  node_root="$state/frontend-work"
  python3 -I -B - "$state/landing-$phase.log" "$phase_root/apps/landing/out" "$landing_native" <<'PY_LANDING' || die ACTUAL_NEXT_SIGNUP_EXPORT_REQUIRED
from pathlib import Path
import sys
log,output=map(Path,sys.argv[1:3])
assert log.stat().st_size<=2*1024*1024
exports=[output/name/'index.html' for name in ('login','signup','verify','team','blog','calculator')]
print('CUSTOMER_WORKFLOWS_LANDING_BUILD native='+sys.argv[3]+' required_exports='+str(sum(path.is_file() and not path.is_symlink() for path in exports)))
assert sys.argv[3]=='0' and all(path.is_file() and not path.is_symlink() for path in exports)
PY_LANDING
  verify_source || die LANDING_ALTERED_FRONTEND_SOURCE
  landing=$(bounded 25s docker create "${runtime[@]}" --memory 192m --memory-swap 192m \
    --tmpfs /tmp:rw,size=32m --mount "type=bind,src=$phase_root/apps/landing/out,dst=/landing-out,readonly" \
    --mount "type=bind,src=$landing_server,dst=/serve-landing.mjs,readonly" "$node_image" \
    env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api \
    node /serve-landing.mjs) || die LANDING_SERVER_CREATE_FAILED
  bounded 20s docker start "$landing" >/dev/null || die LANDING_SERVER_START_FAILED
  bounded 10s docker exec "$api" python -I -B -c \
    'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8917/team/",timeout=5).status==200' \
    >/dev/null || die ACTUAL_LANDING_SIGNUP_REQUIRED
  # Export and landing readiness are complete. One host-owned filesystem marker
  # starts the browser phase without an extra API request or reset of any ledger.
  python3 -I -B - "$state/fixtures/$phase" "$phase_nonce" "$phase" "$GITHUB_SHA" "$frontend_commit" "$backend_commit" "$ops/ci/platform-verification-20261206/serve_fixture.py" <<'PY_BROWSER_PHASE' || die OWNED_BROWSER_PHASE_REQUIRED
from pathlib import Path
from hashlib import sha256
import json,os,re,stat,sys
directory=Path(sys.argv[1]);nonce,locale,operations,frontend,backend=sys.argv[2:7];source=Path(sys.argv[7])
assert directory.is_absolute() and directory.resolve(strict=True)==directory and directory.is_dir() and not directory.is_symlink()
assert directory.stat().st_uid==os.getuid() and stat.S_IMODE(directory.stat().st_mode)==0o700
assert re.fullmatch('[a-f0-9]{32}',nonce) and locale in ('en','es') and re.fullmatch('[a-f0-9]{40}',operations)
assert frontend=='649124c1d45ca28e1decfe1605d55bbea84dc1ad' and backend=='2cb9baf8a883dcdb4085406cba51ac210734477f'
assert source.is_file() and not source.is_symlink()
marker=directory/'browser-phase.json'
assert not marker.exists() and not marker.is_symlink()
value={'phase':'browser','locale':locale,'nonce':nonce,'operations':operations,'frontend':frontend,'backend':backend,'fixture_sha256':sha256(source.read_bytes()).hexdigest()}
raw=(json.dumps(value,sort_keys=True,separators=(',',':'))+'\n').encode()
assert 0<len(raw)<=512
fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as stream:
    stream.write(raw);stream.flush();os.fsync(stream.fileno())
info=marker.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and marker.read_bytes()==raw
print('CUSTOMER_WORKFLOWS_BROWSER_PHASE_READY phase='+locale+' source_bound=true expected_build_reads=1')
PY_BROWSER_PHASE
  browser_native=0
  browser=$(bounded 25s docker create "${runtime[@]}" --memory 2g --memory-swap 2g --shm-size 256m \
    --tmpfs /tmp:rw,exec,size=256m --workdir /browser-run \
    --mount "type=bind,src=$state/browser-run,dst=/browser-run,readonly" \
    --mount "type=bind,src=$state/fixtures/$phase,dst=/browser-fixtures,readonly" "$browser_image" \
    env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api \
    ILDR_BROWSER_FIXTURES=/browser-fixtures/fixtures.json PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    node /browser-run/run-browser.mjs) || die BROWSER_CREATE_FAILED
  bounded 600s docker start --attach "$browser" >"$state/browser-$phase.log" 2>&1 || browser_native=$?
  if [[ $(bounded 5s docker inspect --format '{{.State.Running}}' "$browser") == true ]]; then
    bounded 35s docker stop --time 25 "$browser" >/dev/null || die BROWSER_STOP_REQUIRED
  fi
  browser_exit=$(bounded 5s docker inspect --format '{{.State.ExitCode}}' "$browser")
  browser_oom=$(bounded 5s docker inspect --format '{{.State.OOMKilled}}' "$browser")
  browser_running=$(bounded 5s docker inspect --format '{{.State.Running}}' "$browser")
  # Preserve the genuine API final-state proof even when browser assertions fail.
  bounded 35s docker stop --time 25 "$api" >/dev/null || die API_GRACEFUL_STOP_REQUIRED
  api_native=$(bounded 5s docker inspect --format '{{.State.ExitCode}}' "$api")
  api_running=$(bounded 5s docker inspect --format '{{.State.Running}}' "$api")
  api_oom=$(bounded 5s docker inspect --format '{{.State.OOMKilled}}' "$api")
  pg_running=$(bounded 5s docker inspect --format '{{.State.Running}}' "$pg")
  pg_oom=$(bounded 5s docker inspect --format '{{.State.OOMKilled}}' "$pg")
  [[ "$api_native" =~ ^[0-9]{1,3}$ && "$api_running" =~ ^(true|false)$ && "$api_oom" =~ ^(true|false)$ &&
     "$pg_running" =~ ^(true|false)$ && "$pg_oom" =~ ^(true|false)$ && "$browser_exit" =~ ^[0-9]{1,3}$ && "$browser_running" =~ ^(true|false)$ && "$browser_oom" =~ ^(true|false)$ ]] || die FINITE_PHASE_PROCESS_OBSERVATIONS_REQUIRED
  printf 'CUSTOMER_WORKFLOWS_PHASE_PROCESS phase=%s api_exit=%s api_running=%s api_oom=%s postgres_running=%s postgres_oom=%s browser_exit=%s browser_running=%s browser_oom=%s\n' \
    "$phase" "$api_native" "$api_running" "$api_oom" "$pg_running" "$pg_oom" "$browser_exit" "$browser_running" "$browser_oom"
  bounded 10s docker logs "$api" >"$state/api-$phase.log" 2>&1 || die API_LOG_REQUIRED
  browser_ok=0; api_ok=0
  python3 -I -B "$diagnostic_tools/check-result.py" browser "$state/browser-$phase.log" "$browser_native" "$phase" || browser_ok=$?
  python3 -I -B "$diagnostic_tools/check-result.py" api "$state/api-$phase.log" "$api_native" "$phase" || api_ok=$?
  [[ "$api_running" == false && "$pg_running" == true ]] || die STOPPED_API_AND_RUNNING_DATABASE_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres \
    -v ON_ERROR_STOP=1 -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$db'") == "$marker" ]] || die OWNED_DATABASE_DROP_GUARD
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE $db" >/dev/null || die OWNED_DATABASE_DROP_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres \
    -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_database WHERE datname='$db'") == 0 ]] || die OWNED_DATABASE_ABSENCE_REQUIRED
  printf 'CUSTOMER_WORKFLOWS_DATABASE_ABSENCE phase=%s count=0 api_ready=true\n' "$phase"
  bounded 15s docker rm -v "$api" >/dev/null || die PHASE_API_REMOVAL_REQUIRED
  bounded 15s docker rm -v "$browser" >/dev/null || die BROWSER_REMOVAL_REQUIRED
  bounded 25s docker stop --time 10 "$landing" >/dev/null || die LANDING_STOP_REQUIRED
  bounded 15s docker rm -v "$landing" >/dev/null || die LANDING_REMOVAL_REQUIRED
  [[ "$browser_ok" == 0 && "$api_ok" == 0 && "$api_oom" == false && "$pg_oom" == false && "$browser_exit" == 0 && "$browser_running" == false && "$browser_oom" == false &&
     ! -e "$state/fixtures/$phase/fixtures.json" && ! -L "$state/fixtures/$phase/fixtures.json" &&
     ! -e "$state/fixtures/$phase/browser-phase.json" && ! -L "$state/fixtures/$phase/browser-phase.json" ]] || die EXACT_BROWSER_AND_AUTHORITATIVE_FACTS_REQUIRED
  verify_source || die BROWSER_ALTERED_FRONTEND_SOURCE
  bounded 120s python3 -I -B "$recipe/verify-source.py" copy "$ops" "$frontend" "$phase_root" || die BROWSER_ALTERED_LOCALE_SOURCE
  [[ -z $(git -C "$backend" status --porcelain=v1 --untracked-files=all) ]] || die BROWSER_ALTERED_BACKEND_SOURCE
done
printf 'CUSTOMER_WORKFLOWS_HOSTED_RESULT operations=%s frontend=%s backend=%s phases=2 privacy_compatible_api=true publication_candidate=true frontend_tests=633 frontend_files=72 frontend_contracts=current_actual633 standalone_strict=current_actual0 dashboard=current landing=current native_assignment=retained53 current_contact12=model_created107 native21=retained_old_signup_only actual_external_provider_calls=0 run=%s attempt=1\n' \
  "$GITHUB_SHA" "$frontend_commit" "$backend_commit" "$GITHUB_RUN_ID"
verify_host || die FINAL_EXACT_SOURCES_REQUIRED
