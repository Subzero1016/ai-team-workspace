#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
mkdir -p .runtime .data
chmod 700 .data
export PYTHONPATH="$root/backend"
export UV_CACHE_DIR="$root/.runtime/uv-cache"
export UV_PYTHON_INSTALL_DIR="$root/.runtime/python"
export NEXT_TELEMETRY_DISABLED=1
export CREWAI_STORAGE_DIR="${CREWAI_STORAGE_DIR:-${DATA_DIR:-$root/.data}/crewai}"
[[ ! -d "$root/.runtime/node/bin" ]] || export PATH="$root/.runtime/node/bin:$PATH"
python="$root/.venv/bin/python"
pg="$root/.runtime/pg/native/bin/pg_ctl"
api_port="${API_PORT:-8000}"
web_port="${WEB_PORT:-3000}"

npm_command() {
  if [[ -f "$root/.runtime/npm/bin/npm-cli.js" ]]; then
    node "$root/.runtime/npm/bin/npm-cli.js" --cache "$root/.runtime/npm-cache" "$@"
  else
    npm --cache "$root/.runtime/npm-cache" "$@"
  fi
}

start_process() {
  "$python" "$root/scripts/process.py" start "$@"
}

case "${1:-start}" in
  install)
    if [[ -x .runtime/bin/uv ]]; then uv="$root/.runtime/bin/uv"; else uv="$(command -v uv)"; fi
    "$uv" python install 3.12
    "$uv" venv --allow-existing --python 3.12 "$root/.venv"
    "$uv" sync --frozen --python "$python"
    (cd web && npm_command ci)
    ;;
  start)
    if [[ ! -x "$python" ]]; then echo "请先运行 scripts/workspace.sh install" >&2; exit 1; fi
    if [[ -x "$pg" && -f .data/postgres/PG_VERSION ]] && ! "$pg" -D "$root/.data/postgres" status >/dev/null; then
      "$pg" -D "$root/.data/postgres" -l "$root/.data/postgres.log" -o '-h 127.0.0.1 -p 55432 -k ""' start
    fi
    if [[ -x "$root/.runtime/redis/bin/valkey-server" ]] && "$python" -c 'from platform_app.db import os; raise SystemExit(bool(os.getenv("REDIS_URL")))'; then
      redis_port="${LOCAL_REDIS_PORT:-56379}"
      mkdir -p "$root/.data/redis"
      DYLD_LIBRARY_PATH="$root/.runtime/openssl/lib" start_process redis "$root"         "$root/.runtime/redis/bin/valkey-server" --bind 127.0.0.1 --port "$redis_port"         --dir "$root/.data/redis" --save "" --appendonly no
      export REDIS_URL="redis://127.0.0.1:$redis_port/0"
      "$python" -c 'import os,time,redis; r=redis.Redis.from_url(os.environ["REDIS_URL"]); time.sleep(0.3); assert r.ping()'
    fi
    if [[ -f .runtime/weights/qwen2.5-modelscope.gguf && -d .runtime/local-model/node_modules/node-llama-cpp && "${WORKSPACE_NO_LOCAL_MODEL:-}" != 1 ]]; then
      if ! curl -fsS "http://127.0.0.1:${LOCAL_MODEL_PORT:-8088}/health" >/dev/null 2>&1; then
        start_process model "$root" "$(command -v node)" "$root/scripts/local-model.mjs"
        "$python" "$root/scripts/process.py" health "http://127.0.0.1:${LOCAL_MODEL_PORT:-8088}/health"
      fi
    fi
    "$python" -m alembic -c backend/alembic.ini upgrade head
    "$python" -c 'from platform_app.access import cipher, organization; organization(); cipher()'
    start_process api "$root" "$python" -m uvicorn platform_app.api:app --host 127.0.0.1 --port "$api_port"
    if "$python" -c 'from platform_app.db import os; raise SystemExit(not bool(os.getenv("REDIS_URL")))' ; then
      start_process worker "$root" "$root/.venv/bin/celery" -A platform_app.queue worker -B --loglevel=INFO --concurrency=4 --schedule="$root/.data/celerybeat"
    else
      start_process worker "$root" "$python" -m platform_app.worker
    fi
    export API_ORIGIN="http://127.0.0.1:$api_port"
    if [[ -f web/.next/standalone/server.js && "$api_port" == 8000 && "${WORKSPACE_DEV:-}" != 1 ]]; then
      mkdir -p web/.next/standalone/.next
      cp -R web/.next/static web/.next/standalone/.next/
      HOSTNAME=127.0.0.1 PORT="$web_port" start_process web "$root/web/.next/standalone" "$(command -v node)" server.js
    else
      start_process web "$root/web" "$(command -v node)" node_modules/next/dist/bin/next dev --webpack --hostname 127.0.0.1 --port "$web_port"
    fi
    "$python" "$root/scripts/process.py" health "http://127.0.0.1:$api_port/health" "http://127.0.0.1:$web_port"
    printf '网页：http://127.0.0.1:%s\n' "$web_port"
    ;;
  stop)
    for service in web worker api model redis; do "$python" "$root/scripts/process.py" stop "$service"; done
    if [[ -x "$pg" && -f .data/postgres/PG_VERSION ]] && "$pg" -D "$root/.data/postgres" status >/dev/null; then
      "$pg" -D "$root/.data/postgres" stop -m fast
    fi
    ;;
  check)
    "$python" -m ruff check backend scripts tests
    "$python" -m pytest -q
    (cd web && npm_command exec -- tsc --noEmit && npm_command run lint && npm_command test)
    ;;
  *)
    echo "用法：$0 install|start|stop|check" >&2
    exit 2
    ;;
esac
