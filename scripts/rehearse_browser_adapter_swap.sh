#!/usr/bin/env bash
# Run the CV Studio consumer spec on the Playwright WebKit executor instead of
# the WebKitGTK adapter. Usage: rehearse_browser_adapter_swap.sh WORKBENCH CV_STUDIO OUTPUT
set -euo pipefail
workbench=$(realpath "$1") cv=$(realpath "$2") out=$(realpath -m "$3")
image=mcr.microsoft.com/playwright:v1.62.1-noble
mkdir -p "$out/oracle" "$out/content"
[[ -z $(ls -A "$out/content") ]] || { echo "content folder is not empty: $out/content" >&2; exit 1; }
cp "$workbench"/oracle/playwright/{package.json,package-lock.json,runner.mjs} "$out/oracle/"
port=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
(cd "$cv" && CV_STUDIO_CONTENT="$out/content" exec python3 server.py --port "$port" >/dev/null) &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
base="http://127.0.0.1:$port/"
for _ in $(seq 100); do curl -fsS "${base}health" >/dev/null 2>&1 && break; sleep 0.2; done

# Two specs: the consumer's, and the one that requires an unsupported capability.
python3 - "$workbench/examples/consumer-cv-studio.json" "$out" "$base" <<'PY'
import json, sys
source, out, base = sys.argv[1:]
spec = json.loads(open(source).read().replace("${APP_BASE_URL}", base))
spec["backend"] = {"kind": "playwright", "variant": "webkit-oracle"}
json.dump(spec, open(f"{out}/oracle/spec.json", "w"), indent=2)
spec["required_capabilities"].append("page.observe.accessibility")
json.dump(spec, open(f"{out}/oracle/refusal.json", "w"), indent=2)
PY
run() {
  docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$out:/out" -w /out/oracle "$image" \
    bash -c "[[ -d node_modules ]] || npm ci --no-audit --no-fund >/dev/null; node runner.mjs $1.json $2"
}
mkdir -p "$out/oracle/run" "$out/oracle/refused"
run spec run || true
cp "$out/content/cv.local.json" "$out/saved.json"
run refusal refused || true
python3 - "$out" <<'PY'
import json, pathlib, sys
out = pathlib.Path(sys.argv[1])
def load(path): return json.loads((out / path).read_text())
result, refused = load("oracle/run/result.json"), load("oracle/refused/result.json")
print(json.dumps({
    "status": result["status"],
    "steps": {s["step_id"]: s["status"] for s in result["steps"]},
    "saved_outside_the_browser": load("saved.json")["person"]["name"],
    "unsupported_capability_run": {"status": refused["status"], "terminal_reason": refused["terminal_reason"]["code"]},
    "oracle": result["oracle"],
    "files": sorted(p.name for p in (out / "oracle/run").iterdir()),
}, indent=2))
PY
