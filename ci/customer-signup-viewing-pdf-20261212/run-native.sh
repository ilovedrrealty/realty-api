#!/usr/bin/env bash
set -euo pipefail
umask 077
die() { printf 'CUSTOMER_NATIVE_HOST_REFUSED %s\n' "$1" >&2; exit 1; }
bounded() { timeout --kill-after=8s "$@"; }
[[ $# == 5 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == ilovedrrealty/realty-api &&
   ${GITHUB_REF:-} == refs/heads/codex-ci-customer-signup-viewing-pdf-v2-20261212 && ${GITHUB_RUN_ATTEMPT:-} == 1 &&
   ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && ${GITHUB_RUN_ID:-} =~ ^[1-9][0-9]{0,19}$ &&
   ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 ]] || die EXACT_HOSTED_EVENT_REQUIRED
ops="$1"; application="$2"; dependencies="$3"; recipe="$4"; prior="$5"
[[ "$ops" == "$GITHUB_WORKSPACE/assistant-ops" && "$application" == "$GITHUB_WORKSPACE/assistant-app" &&
   "$dependencies" == "$GITHUB_WORKSPACE/assistant-dependencies" && "$recipe" == "$GITHUB_WORKSPACE/assistant-recipe" && "$prior" == "$GITHUB_WORKSPACE/prior-backend" ]] || die EXACT_PATHS_REQUIRED
for path in "$ops" "$application" "$dependencies" "$recipe" "$prior"; do
  [[ $(realpath "$path") == "$path" && ! -e "$path/.env" && ! -L "$path/.env" ]] || die EXACT_CLEAN_PATH_REQUIRED
done
bounded 120s python3 -I -S -B "$ops/ci/customer-signup-viewing-pdf-20261212/verify-source.py" native "$ops" "$application" "$prior" || die EXACT_SOURCE_REQUIRED
python3 -I -S -B - "$ops" "$application" "$dependencies" "$recipe" <<'PY_DEPENDENCIES'
import hashlib,json,subprocess,sys
from pathlib import Path
ops,application,dependencies,recipe=map(Path,sys.argv[1:])
plan=json.loads((ops/'ci/customer-signup-viewing-pdf-20261212/PLAN.json').read_bytes())
for root,key in ((dependencies,'dependency'),(recipe,'recipe')):
 assert not subprocess.check_output(['git','-C',str(root),'status','--porcelain=v1','--untracked-files=all']).strip()
 assert subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD']).decode().strip()==plan['runtime'][key+'_commit']
 assert subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD^{tree}']).decode().strip()==plan['runtime'][key+'_tree']
assert (application/'requirements.txt').read_bytes()==(dependencies/'requirements.txt').read_bytes()+b'openpyxl==3.1.5\ndefusedxml==0.7.1\net-xmlfile==2.0.0\n'
assert hashlib.sha256((recipe/'ci/migration/services163.Dockerfile').read_bytes()).hexdigest()==plan['runtime']['dockerfile_sha256']
PY_DEPENDENCIES
[[ -d ${RUNNER_TEMP:-} && $(realpath "$RUNNER_TEMP") == "$RUNNER_TEMP" ]] || die OWNED_SCRATCH_REQUIRED
nonce=$(python3 -I -S -B -c 'from uuid import uuid4;print(uuid4().hex)')
[[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || die EXACT_NONCE_REQUIRED
state=$(mktemp -d "$RUNNER_TEMP/ildr-customer-native.XXXXXXXX")
label=org.ilovedrrealty.customer.native.20261212
run_key="$GITHUB_RUN_ID-$nonce"
image="ildr-customer-native:$run_key"
pg=''
owned() { [[ "$1" =~ ^[a-f0-9]{64}$ && $(bounded 15s docker inspect --type container --format "{{index .Config.Labels \"$label\"}}" "$1") == "$run_key" ]]; }
cleanup() {
  local code=$? clean=1 ids id images tagged
  trap - EXIT
  set +e
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  for id in $ids; do
    if owned "$id"; then bounded 20s docker rm -f -v "$id" >/dev/null 2>&1 || clean=0; else clean=0; fi
  done
  images=$(bounded 15s docker image ls -q --no-trunc --filter "label=$label=$run_key" | sort -u) || clean=0
  if [[ -n "$images" ]]; then
    tagged=$(bounded 15s docker image inspect --format '{{.Id}}' "$image") || clean=0
    if [[ "$images" =~ ^sha256:[a-f0-9]{64}$ && "$images" == "$tagged" ]]; then
      bounded 15s docker image rm "$image" >/dev/null 2>&1 || clean=0
    else clean=0; fi
  fi
  ids=$(bounded 15s docker ps -aq --no-trunc --filter "label=$label=$run_key") || clean=0
  images=$(bounded 15s docker image ls -q --no-trunc --filter "label=$label=$run_key") || clean=0
  [[ -z "$ids" && -z "$images" ]] || clean=0
  if [[ "$state" == "$RUNNER_TEMP"/ildr-customer-native.* && -d "$state" && ! -L "$state" && -O "$state" && $(realpath "$state") == "$state" ]]; then
    if python3 -I -S -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_OWNER'
import json,os,stat,sys
from pathlib import Path
marker=Path(sys.argv[1])/'OWNERSHIP.json';info=marker.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and info.st_size<256
assert json.loads(marker.read_bytes())=={'run':sys.argv[2],'ops':sys.argv[3]}
PY_OWNER
    then bounded 40s rm --recursive --force --one-file-system -- "$state" || clean=0; else clean=0; fi
  else clean=0; fi
  [[ "$clean" == 1 && ! -e "$state" ]] || die OWNED_CLEANUP_UNVERIFIED
  printf 'CUSTOMER_NATIVE_HOST_OWNED_CLEANUP operations=%s run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
  exit "$code"
}
trap cleanup EXIT
python3 -I -S -B - "$state" "$run_key" "$GITHUB_SHA" <<'PY_MARK'
import json,os,stat,sys
from pathlib import Path
root=Path(sys.argv[1]);assert root.resolve(strict=True)==root and root.stat().st_uid==os.getuid() and stat.S_IMODE(root.stat().st_mode)==0o700
with (root/'OWNERSHIP.json').open('x') as stream:json.dump({'run':sys.argv[2],'ops':sys.argv[3]},stream,separators=(',',':'))
os.chmod(root/'OWNERSHIP.json',0o600)
PY_MARK
mkdir "$state/build"
cp "$dependencies/requirements.txt" "$state/build/requirements.txt"
cp "$recipe/ci/migration/services163.Dockerfile" "$state/build/Dockerfile"
cat >>"$state/build/Dockerfile" <<'DOCKER_READERS'
RUN mkdir -p /opt/assignment-native && /usr/local/bin/python -I -B -c "import importlib.metadata as m,json,re;from pathlib import Path;Path('/opt/assignment-native/baseline-inventory.json').write_text(json.dumps({re.sub(r'[-_.]+','-',d.metadata['Name'].lower()):d.version for d in m.distributions()},sort_keys=True))"
COPY readers.txt /opt/assignment-native/readers.txt
RUN /usr/local/bin/python -I -B -m pip install --retries 0 --timeout 30 --no-cache-dir --no-compile --no-deps --only-binary=:all: --require-hashes --requirement /opt/assignment-native/readers.txt \
    && /usr/local/bin/python -I -B -m pip check
DOCKER_READERS
cat >"$state/build/readers.txt" <<'READER_WHEELS'
openpyxl==3.1.5 --hash=sha256:5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2
defusedxml==0.7.1 --hash=sha256:a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61
et-xmlfile==2.0.0 --hash=sha256:7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa
READER_WHEELS
python_digest=sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60
postgres='docker.io/library/postgres:17.6@sha256:b86568d3e0fe1dfaeff52714f9da36f206a30e4c49131b82bf96982d78627409'
for base in "docker.io/library/python:3.11-slim@$python_digest" "$postgres"; do
  bounded 180s docker pull --platform linux/amd64 "$base" >/dev/null || die PINNED_IMAGE_PULL_FAILED
  [[ $(bounded 15s docker image inspect --format '{{.Os}}/{{.Architecture}}' "$base") == linux/amd64 ]] || die EXACT_IMAGE_PLATFORM_REQUIRED
done
bounded 600s docker build --platform linux/amd64 --pull=false --quiet --label "$label=$run_key" \
  --build-arg "PYTHON_DIGEST=$python_digest" --file "$state/build/Dockerfile" --tag "$image" "$state/build" \
  >"$state/build.log" 2>&1 || die DEPENDENCY_IMAGE_BUILD_FAILED
pg=$(bounded 25s docker create --label "$label=$run_key" --network none --security-opt no-new-privileges:true \
  --memory 768m --memory-swap 768m --pids-limit 96 --cpus 1 --tmpfs /var/lib/postgresql/data:rw,size=384m \
  --env POSTGRES_HOST_AUTH_METHOD=trust --env POSTGRES_DB=postgres "$postgres" postgres -p 55449 -h 127.0.0.1) || die POSTGRES_CREATE_FAILED
owned "$pg" && [[ $(bounded 15s docker inspect --format '{{.HostConfig.NetworkMode}}' "$pg") == none ]] || die OWNED_ISOLATED_POSTGRES_REQUIRED
bounded 25s docker start "$pg" >/dev/null || die POSTGRES_START_FAILED
ready=0
for ((attempt=0; attempt<60; attempt++)); do
  if bounded 3s docker exec "$pg" pg_isready -h 127.0.0.1 -p 55449 -U postgres -d postgres >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ "$ready" == 1 && $(bounded 5s docker exec "$pg" ls /sys/class/net) == lo ]] || die LOOPBACK_POSTGRES_REQUIRED
bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -c 'CREATE ROLE anon NOLOGIN NOINHERIT; CREATE ROLE authenticated NOLOGIN NOINHERIT; CREATE ROLE service_role NOLOGIN NOINHERIT' >/dev/null || die ISOLATED_ROLES_REQUIRED
server_start=$(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'SELECT pg_postmaster_start_time()::text')
[[ -n "$server_start" ]] || die POSTMASTER_START_REQUIRED
overall=0
unit_db=ildr_platform_test_20261025
for mode in unit14 migration7; do
  marker="ildr-signup-viewing-ci:$mode:$nonce"
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die FRESH_MODE_DATABASE_ABSENCE_REQUIRED
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE $unit_db TEMPLATE template0" -c "COMMENT ON DATABASE $unit_db IS '$marker'" >/dev/null || die OWNED_MODE_DATABASE_CREATE_REQUIRED
  worker=(python -I -B /ci-tools/customer-signup-viewing-pdf-20261212/backend-worker.py)
  if [[ "$mode" == migration7 ]]; then worker=(python -I -B /ci-tools/customer-signup-viewing-pdf-20261212/migration-worker.py --parent-root /prior-application --migration-file /application/alembic/versions/fb12c7d8e111_signup_interests_and_viewing_requests.py); fi
  native=$(bounded 25s docker create --label "$label=$run_key" --network "container:$pg" \
    --user "$(id -u):$(id -g)" --read-only --init --cap-drop ALL --security-opt no-new-privileges:true \
    --pids-limit 192 --cpus 2 --memory 1536m --memory-swap 1536m --tmpfs /tmp:rw,exec,size=128m \
    --mount "type=bind,src=$application,dst=/application,readonly" --mount "type=bind,src=$prior,dst=/prior-application,readonly" --mount "type=bind,src=$ops/ci,dst=/ci-tools,readonly" \
    "$image" env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
    GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api RUNNER_ENVIRONMENT=github-hosted ILDR_BROWSER_CI_NONCE="$nonce" ILDR_SIGNUP_VIEWING_CI_NONCE="$nonce" \
    SEARCH_FILTER_TEST_DATABASE_URL=postgresql+psycopg2://postgres@127.0.0.1:55449/ildr_platform_test_20261025 "${worker[@]}") || die NATIVE_CONTAINER_CREATE_FAILED
  owned "$native" || die OWNED_NATIVE_CONTAINER_REQUIRED
  client_exit=0
  bounded 180s docker start --attach "$native" >"$state/$mode.log" 2>&1 || client_exit=$?
  read -r native_exit running oom <<<"$(bounded 15s docker inspect --format '{{.State.ExitCode}} {{.State.Running}} {{.State.OOMKilled}}' "$native")"
  [[ "$client_exit" =~ ^[0-9]{1,3}$ && "$native_exit" =~ ^[0-9]{1,3}$ && "$running" =~ ^(true|false)$ && "$oom" =~ ^(true|false)$ ]] || die TYPED_PROCESS_FACTS_REQUIRED
  printf 'CUSTOMER_NATIVE_HOST_PROCESS mode=%s client=%s native=%s running=%s oom=%s\n' "$mode" "$client_exit" "$native_exit" "$running" "$oom"
  bounded 10s docker inspect --format '{"state":{{json .State}},"memory":{{.HostConfig.Memory}},"swap":{{.HostConfig.MemorySwap}},"pids":{{.HostConfig.PidsLimit}},"nano_cpus":{{.HostConfig.NanoCpus}},"read_only":{{.HostConfig.ReadonlyRootfs}},"cap_drop":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},"network":{{json .HostConfig.NetworkMode}},"user":{{json .Config.User}}}' "$native" >"$state/$mode-state.json" || die NATIVE_STATE_REQUIRED
  bounded 25s python3 -I -S -B "$ops/ci/customer-signup-viewing-pdf-20261212/result.py" "$mode" "$state/$mode.log" "$state/$mode-state.json" "$client_exit" "$(id -u):$(id -g)" "container:$pg" || overall=1
  if [[ "$running" == true ]]; then bounded 20s docker stop --time 10 "$native" >/dev/null || die NATIVE_STOP_REQUIRED; fi
  [[ $(bounded 10s docker inspect --format '{{.State.Running}}' "$native") == false ]] || die NATIVE_STOPPED_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$unit_db'") == "$marker" ]] || die OWNED_MODE_DROP_GUARD_REQUIRED
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE $unit_db" >/dev/null || die OWNED_MODE_DATABASE_DROP_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die OWNED_MODE_DATABASE_ABSENCE_REQUIRED
  bounded 15s docker rm -v "$native" >/dev/null || die NATIVE_CONTAINER_REMOVAL_REQUIRED
  printf 'CUSTOMER_NATIVE_HOST_DATABASE_REMOVED mode=%s absent=true stopped_client=true\n' "$mode"
done
read -r pg_running pg_oom <<<"$(bounded 15s docker inspect --format '{{.State.Running}} {{.State.OOMKilled}}' "$pg")"
[[ "$pg_running" =~ ^(true|false)$ && "$pg_oom" =~ ^(true|false)$ ]] || die TYPED_POSTGRES_FACTS_REQUIRED
same_start=false
[[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'SELECT pg_postmaster_start_time()::text') != "$server_start" ]] || same_start=true
printf 'CUSTOMER_NATIVE_HOST_POSTGRES running=%s oom=%s same_start=%s\n' "$pg_running" "$pg_oom" "$same_start"
[[ "$overall" == 0 && "$pg_running" == true && "$pg_oom" == false && "$same_start" == true ]] || die EXACT_FOCUSED_ACCEPTANCE_REQUIRED
[[ -z $(git -C "$application" status --porcelain=v1 --untracked-files=all) && -z $(git -C "$ops" status --porcelain=v1 --untracked-files=all) ]] || die SOURCE_ALTERED_BY_NATIVE
bounded 120s python3 -I -S -B "$ops/ci/customer-signup-viewing-pdf-20261212/verify-source.py" native "$ops" "$application" "$prior" || die FINAL_EXACT_SOURCE_REQUIRED
printf 'CUSTOMER_NATIVE_HOSTED_RESULT operations=%s cases=14 migration_cases=7 models=108 total_tables=109 prior_model_created=true historical_chain=false actual_migration=true providers=0 inprocess_router_asgi=true main_startup=false real_model=false delivery=false run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
