#!/usr/bin/env bash
set -euo pipefail
umask 077
die() { printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_REFUSED %s\n' "$1" >&2; exit 1; }
bounded() { timeout --kill-after=8s "$@"; }
[[ $# == 4 && ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == ilovedrrealty/realty-api &&
   ${GITHUB_REF:-} == refs/heads/codex-ci-internal-assistant-actions-native-20261207 && ${GITHUB_RUN_ATTEMPT:-} == 1 &&
   ${GITHUB_SHA:-} =~ ^[a-f0-9]{40}$ && ${GITHUB_RUN_ID:-} =~ ^[1-9][0-9]{0,19}$ &&
   ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 ]] || die EXACT_HOSTED_EVENT_REQUIRED
ops="$1"; application="$2"; dependencies="$3"; recipe="$4"
[[ "$ops" == "$GITHUB_WORKSPACE/assistant-ops" && "$application" == "$GITHUB_WORKSPACE/assistant-app" &&
   "$dependencies" == "$GITHUB_WORKSPACE/assistant-dependencies" && "$recipe" == "$GITHUB_WORKSPACE/assistant-recipe" ]] || die EXACT_PATHS_REQUIRED
for path in "$ops" "$application" "$dependencies" "$recipe"; do
  [[ $(realpath "$path") == "$path" && ! -e "$path/.env" && ! -L "$path/.env" ]] || die EXACT_CLEAN_PATH_REQUIRED
done
python3 -I -S -B - "$ops" "$application" "$dependencies" "$recipe" <<'PY_SOURCE'
import ast,hashlib,json,os,subprocess,sys
from pathlib import Path
ops,application,dependencies,recipe=map(Path,sys.argv[1:])
plan=json.loads((ops/'ci/internal-assistant-actions-native-20261207/PLAN.json').read_bytes())
def git(root,*args):return subprocess.check_output(['git','-C',str(root),*args],timeout=20).decode().strip()
def tree(root,ref):return {p.decode():m.decode() for x in subprocess.check_output(['git','-C',str(root),'ls-tree','-rz',ref],timeout=20).split(b'\0') if x for m,p in [x.split(b'\t',1)]}
for root in (ops,application,dependencies,recipe):assert not git(root,'status','--porcelain=v1','--untracked-files=all')
added={f'ci/internal-assistant-actions-native-20261207/{name}' for name in ('PLAN.json','run-hosted.sh','verify.py','check-result.py','source-manifest.json')}|{'.github/workflows/internal-assistant-actions-native-20261207.yml'}
assert git(ops,'rev-parse','HEAD')==os.environ['GITHUB_SHA']
assert git(ops,'show','-s','--format=%P','HEAD')==plan['operations_parent']=='823cbb45d598bc601d1fe5165292fa2640cc79d7'
assert git(ops,'rev-parse','HEAD^^{tree}')==plan['operations_parent_tree']=='19ffde0c874187305eb7cee1e42d723c34aa746d'
old,current=tree(ops,'HEAD^'),tree(ops,'HEAD')
assert len(old)==plan['inherited_paths']==482 and len(current)==plan['total_paths']==488
assert current.keys()-old.keys()==added and not old.keys()-current.keys() and all(current[p]==v for p,v in old.items())
assert set(git(ops,'diff','--name-only','HEAD^','HEAD').splitlines())==added
assert set(git(ops,'diff','--diff-filter=A','--name-only','HEAD^','HEAD').splitlines())==added
pin=plan['application'];raw=(ops/'ci/internal-assistant-actions-native-20261207/source-manifest.json').read_bytes()
assert hashlib.sha256(raw).hexdigest()==plan['manifest_sha256'];manifest=json.loads(raw)
assert git(application,'rev-parse','HEAD')==pin['commit']==manifest['commit']=='19e3a63a4392bc53558bf7a7067218b1291e0cd1'
assert git(application,'rev-parse','HEAD^{tree}')==pin['tree']==manifest['tree']=='faa51c250d43bcd83672d7830b3899af5c4b1c99'
assert git(application,'show','-s','--format=%P','HEAD')==pin['parent']==manifest['parent']=='3bf466ea1ddea11914f01f669d53b36c2261ba18'
assert git(application,'rev-parse','HEAD^^{tree}')==pin['parent_tree']=='33d36030b76ce87c178709e548ab6d721b8c63e7'
assert git(application,'diff','--name-only','HEAD^','HEAD')=='tests/test_internal_assistant_action_controls.py'
assert git(application,'rev-parse','HEAD~2')==pin['base']==manifest['base']=='5f0a6e27c6282ffb2180968b1b6d504a497f1a14'
assert git(application,'rev-parse',pin['base']+'^{tree}')==pin['base_tree']=='98b9deb4c77288984761421daff1362f59ae4860'
oldapp,currentapp=tree(application,pin['base']),tree(application,'HEAD')
assert currentapp==manifest['paths'] and len(oldapp)==pin['old_paths']==408 and len(currentapp)==pin['paths']==416
assert not oldapp.keys()-currentapp.keys()
changed={p:v for p,v in currentapp.items() if oldapp.get(p)!=v}
assert set(changed)==set(pin['files']) and len(changed)==13 and len(currentapp.keys()-oldapp.keys())==8
for path,value in pin['files'].items():
 raw=(application/path).read_bytes();assert currentapp[path]==value['tuple'] and len(raw)==value['bytes'] and hashlib.sha256(raw).hexdigest()==value['sha256']
assert list(plan['suites'])==['actions','controls'] and plan['total_cases']==33 and plan['modes']==['actions33','migration109']
for label,expected in (('actions',24),('controls',9)):
 spec=plan['suites'][label];raw=(application/spec['file']).read_bytes();assert hashlib.sha256(raw).hexdigest()==spec['sha256']
 classes={n.name:[f.name for f in n.body if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef)) and f.name.startswith('test_')]for n in ast.parse(raw).body if isinstance(n,ast.ClassDef)}
 classes={k:v for k,v in classes.items() if v};methods=[k+'.'+m for k,names in classes.items() for m in names]
 assert classes==spec['classes'] and methods==spec['methods'] and len(methods)==len(set(methods))==spec['count']==expected
model_tables=[n.value.value for path in (application/'models').glob('*.py') for n in ast.walk(ast.parse(path.read_bytes())) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='__tablename__' for t in n.targets) and isinstance(n.value,ast.Constant)]
assert len(model_tables)==len(set(model_tables))==pin['expected_models']==108
for path,digest in plan['helper_pins'].items():assert hashlib.sha256((ops/path).read_bytes()).hexdigest()==digest
old_worker=ast.parse((ops/'ci/public-assistant-http-native/verify.py').read_bytes());new_worker=ast.parse((ops/'ci/internal-assistant-actions-native-20261207/verify.py').read_bytes())
for name in ('connection_guards','public_objects'):
 a=next(n for n in old_worker.body if isinstance(n,ast.FunctionDef) and n.name==name);b=next(n for n in new_worker.body if isinstance(n,ast.FunctionDef) and n.name==name);assert ast.dump(a)==ast.dump(b)
runtime=plan['runtime']
for directory,key in ((dependencies,'dependency'),(recipe,'recipe')):
 assert git(directory,'rev-parse','HEAD')==runtime[key+'_commit'] and git(directory,'rev-parse','HEAD^{tree}')==runtime[key+'_tree']
assert (application/'requirements.txt').read_bytes()==(dependencies/'requirements.txt').read_bytes()+b'openpyxl==3.1.5\ndefusedxml==0.7.1\net-xmlfile==2.0.0\n'
assert hashlib.sha256((recipe/'ci/migration/services163.Dockerfile').read_bytes()).hexdigest()==runtime['dockerfile_sha256']
print('INTERNAL_ASSISTANT_ACTIONS_NATIVE_SOURCE exact=true parent_paths=482 source_paths=416 actions=24 controls=9 cases=33 modes=2 model_created_prior=108 actual_migration_target=109 genuine_historical_chain=false frontend_build=false')
PY_SOURCE
[[ -d ${RUNNER_TEMP:-} && $(realpath "$RUNNER_TEMP") == "$RUNNER_TEMP" ]] || die OWNED_SCRATCH_REQUIRED
nonce=$(python3 -I -S -B -c 'from uuid import uuid4;print(uuid4().hex)')
[[ "$nonce" =~ ^[a-f0-9]{32}$ ]] || die EXACT_NONCE_REQUIRED
state=$(mktemp -d "$RUNNER_TEMP/ildr-internal-assistant-actions-native.XXXXXXXX")
label=org.ilovedrrealty.internal-assistant-actions-native-20261207
run_key="$GITHUB_RUN_ID-$nonce"
image="ildr-internal-assistant-actions-native:$run_key"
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
  if [[ "$state" == "$RUNNER_TEMP"/ildr-internal-assistant-actions-native.* && -d "$state" && ! -L "$state" && -O "$state" && $(realpath "$state") == "$state" ]]; then
    bounded 40s rm --recursive --force --one-file-system -- "$state" || clean=0
  else clean=0; fi
  [[ "$clean" == 1 && ! -e "$state" ]] || die OWNED_CLEANUP_UNVERIFIED
  printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_OWNED_CLEANUP operations=%s run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
  exit "$code"
}
trap cleanup EXIT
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
for mode in actions33 migration109; do
  marker="ildr-internal-actions-ci:$mode:$nonce"
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die FRESH_MODE_DATABASE_ABSENCE_REQUIRED
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE $unit_db TEMPLATE template0" -c "COMMENT ON DATABASE $unit_db IS '$marker'" >/dev/null || die OWNED_MODE_DATABASE_CREATE_REQUIRED
  native=$(bounded 25s docker create --label "$label=$run_key" --network "container:$pg" \
    --user "$(id -u):$(id -g)" --read-only --init --cap-drop ALL --security-opt no-new-privileges:true \
    --pids-limit 192 --cpus 2 --memory 1536m --memory-swap 1536m --tmpfs /tmp:rw,exec,size=128m \
    --mount "type=bind,src=$application,dst=/application,readonly" --mount "type=bind,src=$ops/ci,dst=/ci-tools,readonly" \
    "$image" env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
    GITHUB_ACTIONS=true GITHUB_REPOSITORY=ilovedrrealty/realty-api ILDR_BROWSER_CI_NONCE="$nonce" \
    python -I -B /ci-tools/internal-assistant-actions-native-20261207/verify.py "$mode") || die NATIVE_CONTAINER_CREATE_FAILED
  owned "$native" || die OWNED_NATIVE_CONTAINER_REQUIRED
  client_exit=0
  bounded 180s docker start --attach "$native" >"$state/$mode.log" 2>&1 || client_exit=$?
  read -r native_exit running oom <<<"$(bounded 15s docker inspect --format '{{.State.ExitCode}} {{.State.Running}} {{.State.OOMKilled}}' "$native")"
  [[ "$client_exit" =~ ^[0-9]{1,3}$ && "$native_exit" =~ ^[0-9]{1,3}$ && "$running" =~ ^(true|false)$ && "$oom" =~ ^(true|false)$ ]] || die TYPED_PROCESS_FACTS_REQUIRED
  printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_PROCESS mode=%s client=%s native=%s running=%s oom=%s\n' "$mode" "$client_exit" "$native_exit" "$running" "$oom"
  python3 -I -S -B "$ops/ci/internal-assistant-actions-native-20261207/check-result.py" "$mode" "$state/$mode.log" \
    "$client_exit" "$native_exit" "$running" "$oom" || overall=1
  if [[ "$running" == true ]]; then bounded 20s docker stop --time 10 "$native" >/dev/null || die NATIVE_STOP_REQUIRED; fi
  [[ $(bounded 10s docker inspect --format '{{.State.Running}}' "$native") == false ]] || die NATIVE_STOPPED_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$unit_db'") == "$marker" ]] || die OWNED_MODE_DROP_GUARD_REQUIRED
  bounded 10s docker exec "$pg" psql -X -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE $unit_db" >/dev/null || die OWNED_MODE_DATABASE_DROP_REQUIRED
  [[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 \
    -c "SELECT count(*) FROM pg_database WHERE datname='$unit_db'") == 0 ]] || die OWNED_MODE_DATABASE_ABSENCE_REQUIRED
  bounded 15s docker rm -v "$native" >/dev/null || die NATIVE_CONTAINER_REMOVAL_REQUIRED
  printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_DATABASE_REMOVED mode=%s absent=true stopped_client=true\n' "$mode"
done
read -r pg_running pg_oom <<<"$(bounded 15s docker inspect --format '{{.State.Running}} {{.State.OOMKilled}}' "$pg")"
[[ "$pg_running" =~ ^(true|false)$ && "$pg_oom" =~ ^(true|false)$ ]] || die TYPED_POSTGRES_FACTS_REQUIRED
same_start=false
[[ $(bounded 6s docker exec "$pg" psql -XAt -h 127.0.0.1 -p 55449 -U postgres -d postgres -v ON_ERROR_STOP=1 -c 'SELECT pg_postmaster_start_time()::text') != "$server_start" ]] || same_start=true
printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_POSTGRES running=%s oom=%s same_start=%s\n' "$pg_running" "$pg_oom" "$same_start"
[[ "$overall" == 0 && "$pg_running" == true && "$pg_oom" == false && "$same_start" == true ]] || die EXACT_FOCUSED_ACCEPTANCE_REQUIRED
[[ -z $(git -C "$application" status --porcelain=v1 --untracked-files=all) && -z $(git -C "$ops" status --porcelain=v1 --untracked-files=all) ]] || die SOURCE_ALTERED_BY_NATIVE
printf 'INTERNAL_ASSISTANT_ACTIONS_NATIVE_HOSTED_RESULT operations=%s source=19e3a63a4392bc53558bf7a7067218b1291e0cd1 cases=33 actions=24 controls=9 modes=2 models=108 migration_target=109 prior_model_created=true providers=0 genuine_historical_chain=false real_http_server=false inprocess_router_asgi=true main_startup=false real_model=false browser=false delivery=false frontend_build=false run=%s attempt=1\n' "$GITHUB_SHA" "$GITHUB_RUN_ID"
