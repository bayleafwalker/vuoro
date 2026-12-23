"""ER-045: a redacted view that reconstructs an exchange, and an isolated replay."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys

from conftest import ROOT, digest, load
import exchange
import pytest
from vuoro_contracts import ContractError

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
PRIVATE = "PRIVATE-MARKER"


@pytest.fixture
def private_request(vectors):
    value = json.loads(vectors.cases("request", "valid")["base"])
    value.update(note=PRIVATE, labels={PRIVATE + "-key": PRIVATE}, target={"kind": "text", "text": PRIVATE})
    return value


def make(edge, request, response, **changes):
    options = {"integrity_sha256": digest(edge), "trace_id": TRACE, "operation": "put", "parameters": {},
               "request": json.dumps(request).encode(), "response": response,
               "evidence": [{"kind": "owner-receipt", "sha256": "ab" * 32}], **changes}
    return exchange.record_exchange(load(edge), **options)


def receipt(request, **changes):
    return json.dumps({"state": "recorded", "recorded": request, "effectiveLimit": 31337,
                       PRIVATE + "-extra": PRIVATE, **changes}).encode()


def command(edge, *arguments):
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "packages/vuoro-contracts/src")}
    return subprocess.run([sys.executable, str(ROOT / "scripts/contracts/exchange.py"), arguments[0],
                           "--bundle", str(edge), "--integrity-sha256", digest(edge), *map(str, arguments[1:])],
                          env=environment, capture_output=True, text=True, timeout=120)


def save(path, record):
    path.write_text(json.dumps(record))
    return path


def test_view_reconstructs_the_exchange_without_private_values(tmp_path, edge, private_request):
    path = save(tmp_path / "one.json", make(edge, private_request, (200, receipt(private_request))))
    other = save(tmp_path / "two.json", make(edge, private_request, None, trace_id="1" * 32))
    result = command(edge, "show", "--trace-id", TRACE, path, other)
    assert result.returncode == 0, result.stderr
    view = result.stdout
    for text in (f"trace {TRACE}", 'contract "edge/v1" 1.0.0', "operation put: POST /edge", "request: valid",
                 "response 200: valid", 'kind: "text"', 'priority: "high"', 'state: "recorded"',
                 "limit: (absent)", "note: <redacted string>", "effectiveLimit: <redacted number>",
                 "(1 undeclared or free-form fields)", "evidence owner-receipt: sha256 " + "ab" * 32):
        assert text in view, (text, view)
    for private in (PRIVATE, "9007199254740995", "12.50", "31337", "1" * 32):
        assert private not in view + result.stderr
    assert "the effect is unknown" in command(edge, "show", other).stdout


def test_refused_exchange_shows_only_a_safe_code(tmp_path, edge, private_request):
    bad = {**private_request, PRIVATE: PRIVATE}
    path = save(tmp_path / "bad.json", make(edge, bad, (200, receipt(private_request, state=PRIVATE)),
                                            parameters={PRIVATE: PRIVATE}))
    view = command(edge, "show", path)
    assert "request: refused schema_value" in view.stdout
    assert "response 200: refused schema_value" in view.stdout
    assert "undeclared parameters: refused parameter" in view.stdout
    assert PRIVATE not in view.stdout + view.stderr


@pytest.mark.parametrize("change", [{"trace_id": "0" * 32}, {"trace_id": PRIVATE},
                                    {"evidence": [{"kind": "x", "sha256": "0" * 64, "note": PRIVATE}]}])
def test_record_refuses_untraceable_or_free_form_metadata(edge, private_request, change):
    with pytest.raises(ContractError):
        make(edge, private_request, None, **change)


def test_record_belongs_to_one_exact_bundle(tmp_path, edge, private_request):
    record = make(edge, private_request, None)
    record["integritySha256"] = "0" * 64
    result = command(edge, "show", save(tmp_path / "other.json", record))
    assert result.returncode == 1 and result.stdout == "" and result.stderr == "refused integrity\n"


@pytest.mark.parametrize("kind,outcome", [
    ("valid", "reproduced"), ("bad-response", "refused schema_value"), ("bad-status", "refused status"),
    ("bad-request", "refused schema_value"), ("lost", "no response recorded; the effect is unknown")])
def test_replay_reproduces_the_recorded_outcome(tmp_path, edge, private_request, kind, outcome):
    response = (200, receipt(private_request))
    request = private_request
    if kind == "bad-response":
        response = (200, receipt(private_request, state="archived"))
    if kind == "bad-status":
        response = (500, b"{}")
    if kind == "bad-request":
        request = {**private_request, "small": "x"}
    if kind == "lost":
        response = None
    result = command(edge, "replay", save(tmp_path / "record.json", make(edge, request, response)))
    assert result.returncode == 0, result.stderr
    reached = kind != "bad-request"
    assert json.loads(result.stdout) == {
        "traceId": TRACE, "operation": "put", "outcome": outcome, "status": 200 if kind == "valid" else None,
        "requestReachedRecording": reached, "requestMatches": reached}
    assert PRIVATE not in result.stdout + result.stderr


@pytest.mark.parametrize("effect", [
    "import socket; socket.create_connection(('127.0.0.1', PORT), 2)",
    "import socket; socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', PORT))",
    "import socket; socket.getaddrinfo('localhost', 80)",
    "import httpx; httpx.get('http://127.0.0.1:PORT/')",
    "import subprocess; subprocess.run(['true'])",
    "import os; os.system('true')",
    "import os; os.fork()",
    "open('TARGET', 'w')",
    "import os; os.open('TARGET', os.O_CREAT | os.O_WRONLY)",
    "import sqlite3; sqlite3.connect('TARGET')",
    "import os; os.chmod('.', 0o700)",
])
def test_replay_guard_stops_accidental_effects(tmp_path, effect):
    import socket
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(0.2)
        code = effect.replace("PORT", str(server.getsockname()[1])).replace("TARGET", str(tmp_path / "written"))
        program = ("import sys; sys.path.insert(0, sys.argv[1]); import exchange, httpx\n"
                   "exchange._guard()\n"
                   "try:\n    exec(sys.argv[2])\nexcept RuntimeError as error:\n    print(error)\n")
        result = subprocess.run([sys.executable, "-c", program, str(ROOT / "scripts/contracts"), code],
                                capture_output=True, text=True, timeout=60)
        assert "replay guard" in result.stdout, result.stdout + result.stderr
        with pytest.raises(TimeoutError):
            server.accept()
    assert not (tmp_path / "written").exists()


def test_guard_limits_are_real_and_documented(tmp_path):
    """The page must keep saying what the guard does not stop."""
    target = tmp_path / "pipe"
    program = ("import os, sys; sys.path.insert(0, sys.argv[1]); import exchange\n"
               "exchange._guard(); os.kill(os.getpid(), 0); os.mkfifo(sys.argv[2])\n")
    subprocess.run([sys.executable, "-c", program, str(ROOT / "scripts/contracts"), str(target)],
                   check=True, timeout=60)
    assert target.is_fifo()
    usage = (ROOT / "tools/contracts/USAGE.md").read_text()
    for text in ("It is not a sandbox", "`os.kill`", "`os.mkfifo`", "native code"):
        assert text in usage and text.strip("`") in " ".join(exchange._guard.__doc__.split()).replace("This is", "It is")


def test_replay_has_no_endpoint_option(edge):
    usage = command(edge, "replay", "--help").stdout
    assert "url" not in usage.lower() and "endpoint" not in usage.lower()


def test_original_bytes_stay_in_the_private_record(edge, private_request):
    record = make(edge, private_request, None)
    assert base64.b64decode(record["requestBase64"]) == json.dumps(private_request).encode()
