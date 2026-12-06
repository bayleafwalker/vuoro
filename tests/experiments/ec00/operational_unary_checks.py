"""Predeclared, credential-free EC00 unary workload over the persisted owner oracle.

Only the historical loopback fixture adapters are used; this is not an EC01
production workload, network benchmark, live service test or architecture gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import resource
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from importlib import metadata
from pathlib import Path

from connect_owner_http import DirectConnectServer
from connectrpc.compat import google_protobuf_binary_codec
from ec00_connect import oa_v1_connect as connect_types
from ec00_connect.oa_v1_connect import OwnerOperationsClientSync
from lifecycle_slice_checks import (
    HERE,
    OwnerOracle,
    grpc,
    httpx,
    initialize_fixture,
    v1_pb2,
    v1_pb2_grpc,
)
from versioned_counter_http import VersionedCounterServer

sys.path.insert(0, str(HERE / "generated/typespec-v2/clients/python"))
from ec00_oa_v2_python_client.api.default import read_request, revise, watch
from ec00_oa_v2_python_client.client import Client as HttpClient
from ec00_oa_v2_python_client.models import ReviseRequest
from ec00_oa_v2_python_client.types import UNSET

CONFIG_PATH = HERE / "operational_unary_workload.json"
LOCK = HERE / "candidates/uv.lock"
PYTHON_SHA256 = "f8188f8dec8f4ae9865dc6789323327c50bb275a5a301373d675464fdbbf933f"


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def configuration(smoke):
    config = json.loads(CONFIG_PATH.read_bytes())
    if smoke:
        config.update(
            serialWarmupCycles=1,
            serialMeasuredCycles=2,
            loadWorkers=2,
            loadWarmupCyclesPerWorker=1,
            loadMeasuredCyclesPerWorker=2,
            coldClientReconnectsPerRepetition=1,
            repetitionsPerArm=1,
            armOrderByRepetition=[config["arms"]],
        )
    return config


def verify_runtime():
    require(sys.platform == "linux", "this measured RSS definition requires Linux")
    require(
        sys.version_info[:3] == (3, 13, 16), "restore exact candidate Python 3.13.16"
    )
    binary_hash = sha(Path(sys.executable).resolve().read_bytes())
    require(
        binary_hash == PYTHON_SHA256,
        "restore the pinned unmodified CPython vendor artifact",
    )
    lock = tomllib.loads(LOCK.read_text())
    versions = {row["name"]: row["version"] for row in lock["package"]}
    installed = {}
    for dist in metadata.distributions():
        name = dist.metadata["Name"].lower().replace("_", "-").replace(".", "-")
        require(
            name not in installed and versions.get(name) == dist.version,
            f"unlocked distribution: {name}",
        )
        installed[name] = dist.version
    for name in (
        "grpcio",
        "grpcio-tools",
        "connectrpc",
        "protobuf",
        "httpx",
        "uvicorn",
        "attrs",
        "pyqwest",
    ):
        require(name in installed, f"missing locked runtime: {name}")
    return {
        "python": platform.python_version(),
        "pythonExecutableSha256": binary_hash,
        "lockSha256": sha(LOCK.read_bytes()),
        "installedVersions": dict(sorted(installed.items())),
        "sqlite": sqlite3.sqlite_version,
    }


def verify_fixture_source(config):
    paths = [
        "owner_oracle.py",
        "candidate_owner_http.py",
        "versioned_counter_http.py",
        "connect_owner_http.py",
        "artifact_semantics.py",
        "lifecycle_slice_checks.py",
        "generated/protobuf",
        "generated/typespec",
        "generated/typespec-v2",
        "generated/connect-python",
        "candidates/uv.lock",
    ]
    subprocess.run(
        ["git", "diff", "--quiet", config["fixtureSource"], "--", *paths],
        cwd=HERE,
        check=True,
        timeout=10,
    )


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            table: db.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall()
            for table in ("request", "event", "idem")
        }


def event_rows(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT seq,request_id,action,revision FROM event ORDER BY seq"
        ).fetchall()


def typed_read(value, proto=False):
    if proto:
        return (
            value.request_id,
            value.revision,
            value.material_revision,
            value.body.objective,
            value.state == v1_pb2.REQUEST_STATE_OPEN,
        )
    row = value.to_dict()
    return (
        row["requestId"],
        int(row["revision"]),
        int(row["materialRevision"]),
        row["body"]["objective"],
        row["state"] == "open",
    )


def typed_page(value, proto=False):
    if proto:
        return (
            [(e.seq, e.request_id, e.action, e.revision) for e in value.events],
            value.next_cursor if value.HasField("next_cursor") else None,
            value.more,
        )
    row = value.to_dict()
    return (
        [
            (int(e["seq"]), e["requestId"], e["action"], int(e["revision"]))
            for e in row["events"]
        ],
        row.get("nextCursor"),
        row["more"],
    )


class Calls:
    def __init__(self, arm, client, limit, timeout, request_sizes=None):
        self.arm, self.client, self.limit, self.timeout = arm, client, limit, timeout
        self.request_sizes = request_sizes

    def call(
        self, operation, rid=None, expected=None, body=None, key=None, cursor=None
    ):
        if self.arm == "http-v2-json":
            headers = self.client.get_httpx_client().headers
            if key is not None:
                headers["Idempotency-Key"] = key
            else:
                headers.pop("Idempotency-Key", None)
            self.request_sizes.clear()
            if operation == "revise":
                request = ReviseRequest(
                    request_id=rid, expected_revision=str(expected), objective=body
                )
                call = lambda: revise.sync_detailed(
                    rid, client=self.client, body=request
                )
            elif operation == "read":
                call = lambda: read_request.sync_detailed(rid, client=self.client)
            else:
                call = lambda: watch.sync_detailed(
                    client=self.client,
                    cursor=cursor if cursor is not None else UNSET,
                    limit=self.limit,
                )
            start = time.perf_counter_ns()
            response = call()
            elapsed = (time.perf_counter_ns() - start) / 1e6
            require(
                response.status_code == 200
                and response.parsed is not None
                and len(self.request_sizes) == 1,
                "HTTP generated call must return exactly one success response",
            )
            result = response.parsed
            measured = [elapsed, self.request_sizes[0], len(response.content)]
            if operation == "revise":
                return (result.request_id, int(result.revision)), measured
            return (
                typed_read(result) if operation == "read" else typed_page(result)
            ), measured

        grpc_arm = self.arm == "grpc-protobuf"
        types = v1_pb2 if grpc_arm else connect_types
        if operation == "revise":
            request = types.ReviseRequest(
                request_id=rid, expected_revision=expected, objective=body
            )
            method = self.client.Revise if grpc_arm else self.client.revise
        elif operation == "read":
            request = types.RequestById(request_id=rid)
            method = self.client.ReadRequest if grpc_arm else self.client.read_request
        else:
            fields = {"limit": self.limit}
            if cursor is not None:
                fields["cursor"] = cursor
            request = types.PageRequestV2(**fields)
            method = self.client.WatchV2 if grpc_arm else self.client.watch_v2
        start = time.perf_counter_ns()
        if grpc_arm:
            kwargs = {
                "timeout": self.timeout,
                "metadata": (("idempotency-key", key),) if key else (),
            }
        else:
            kwargs = {
                "timeout_ms": self.timeout * 1000,
                "headers": {"idempotency-key": key} if key else {},
            }
        result = method(request, **kwargs)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        measured = [
            elapsed,
            len(request.SerializeToString()),
            len(result.SerializeToString()),
        ]
        if operation == "revise":
            return (result.request_id, result.revision), measured
        return (
            typed_read(result, True)
            if operation == "read"
            else typed_page(result, True)
        ), measured


@contextmanager
def client_for(arm, server, config):
    limit, timeout = config["readPageLimit"], config["timeoutSecondsPerCall"]
    if arm == "http-v2-json":
        sizes = []

        def capture(request):
            sizes.append(len(request.content))

        with HttpClient(
            base_url=server.base_url,
            timeout=httpx.Timeout(timeout),
            raise_on_unexpected_status=True,
            httpx_args={"trust_env": False, "event_hooks": {"request": [capture]}},
        ) as client:
            yield Calls(arm, client, limit, timeout, sizes)
    elif arm == "grpc-protobuf":
        with grpc.insecure_channel(
            server.grpc_target, options=[("grpc.enable_retries", 0)]
        ) as channel:
            yield Calls(arm, v1_pb2_grpc.OwnerOperationsStub(channel), limit, timeout)
    elif arm == "connect-protobuf":
        with OwnerOperationsClientSync(
            server.base_url,
            codec=google_protobuf_binary_codec(),
            send_compression=None,
            accept_compression=[],
            timeout_ms=timeout * 1000,
        ) as client:
            yield Calls(arm, client, limit, timeout)
    else:
        raise AssertionError("unknown benchmark arm")


def server_for(arm, path):
    return (
        DirectConnectServer(path)
        if arm == "connect-protobuf"
        else VersionedCounterServer(path)
    )


def objective(index, revision, size):
    prefix = f"worker-{index:02d}-revision-{revision:04d}:"
    return prefix + "x" * (size - len(prefix))


def cycle(client, index, rid, rev, config):
    body = objective(index, rev + 1, config["objectiveUtf8Bytes"])
    require(len(body.encode()) == config["objectiveUtf8Bytes"], "fixed objective bytes")
    result, mutate = client.call(
        "revise", rid=rid, expected=rev, body=body, key=f"rev-{index:02d}-{rev:04d}"
    )
    require(result == (rid, rev + 1), "CAS result differed")
    result, read = client.call("read", rid=rid)
    require(result == (rid, rev + 1, rev + 1, body, True), "typed read differed")
    return mutate, read


def resource_start():
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return time.perf_counter(), usage.ru_utime, usage.ru_stime


def resource_finish(start, operations):
    t, u, s = start
    end = resource.getrusage(resource.RUSAGE_SELF)
    wall = time.perf_counter() - t
    return {
        "wallSeconds": wall,
        "userCpuSeconds": end.ru_utime - u,
        "systemCpuSeconds": end.ru_stime - s,
        "peakRssKiB": end.ru_maxrss,
        "operations": operations,
        "operationsPerSecond": operations / wall,
    }


def drain(client, cursor):
    events = []
    while True:
        page, _ = client.call("watch", cursor=cursor)
        rows, nxt, more = page
        events.extend(rows)
        require(not more or (rows and nxt != cursor), "cursor page failed to progress")
        cursor = nxt
        if not more:
            return events, cursor


def verify_owner(path, ids, revisions, config):
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            "SELECT request_id,revision,material_revision,state,body_json FROM request ORDER BY request_id"
        ).fetchall()
        idem = db.execute(
            "SELECT idem_key,operation,body_hash,result_json FROM idem ORDER BY idem_key"
        ).fetchall()
        complete = {
            "request": db.execute(
                "SELECT * FROM request ORDER BY request_id"
            ).fetchall(),
            "event": db.execute(
                "SELECT workspace_id,request_id,action,revision,event_json FROM event ORDER BY request_id,revision"
            ).fetchall(),
            "idem": db.execute(
                "SELECT * FROM idem ORDER BY workspace_id,principal_id,idem_key"
            ).fetchall(),
            "dependent": db.execute(
                "SELECT * FROM dependent ORDER BY request_id,dependent_id"
            ).fetchall(),
        }
        require(
            db.execute("SELECT count(*) FROM signed_artifact").fetchone() == (0,),
            "unexpected signed effect",
        )
    expected = [
        (
            rid,
            rev,
            rev,
            "open",
            json.dumps(
                {"objective": objective(i, rev, config["objectiveUtf8Bytes"])},
                separators=(",", ":"),
            ),
        )
        for i, (rid, rev) in enumerate(zip(ids, revisions))
    ]
    require(rows == expected, "persisted request rows differ")
    events = event_rows(path)
    require(
        [r[0] for r in events] == list(range(1, sum(revisions) + 1)),
        "persisted sequence coverage differs",
    )
    logical_events = sorted((rid, action, rev) for _, rid, action, rev in events)
    expected_events = sorted(
        (rid, "published" if rev == 1 else "revised", rev)
        for rid, end in zip(ids, revisions)
        for rev in range(1, end + 1)
    )
    require(logical_events == expected_events, "persisted logical events differ")
    expected_keys = {f"seed-{i:02d}" for i in range(len(ids))}
    expected_keys.update(
        f"rev-{i:02d}-{rev:04d}"
        for i, end in enumerate(revisions)
        for rev in range(1, end)
    )
    require(
        len(idem) == sum(revisions) and {r[0] for r in idem} == expected_keys,
        "persisted idempotency coverage differs",
    )
    # Global ordering during concurrent work is nondeterministic; it is
    # independently validated against cursor output, not compared across arms.
    return sha(json.dumps(complete, sort_keys=True, separators=(",", ":")).encode())


def run_arm(arm, config):
    warmup, count = config["serialWarmupCycles"], config["serialMeasuredCycles"]
    workers, load_warmup, load_count = (
        config["loadWorkers"],
        config["loadWarmupCyclesPerWorker"],
        config["loadMeasuredCyclesPerWorker"],
    )
    ids = [str(9007199254740993 + i) for i in range(workers + 1)]
    measurements = {
        name: []
        for name in (
            "serialRevise",
            "serialRead",
            "serialWatch",
            "coldReconnect",
            "loadRevise",
            "loadRead",
        )
    }
    resources = {}
    with tempfile.TemporaryDirectory(prefix="ec00-er043-") as directory:
        path = Path(directory) / "owner.sqlite"
        initialize_fixture(path)
        owner = OwnerOracle.connect_as(path, "requester-a")
        try:
            for i, rid in enumerate(ids):
                owner.publish(
                    rid,
                    {"objective": objective(i, 1, config["objectiveUtf8Bytes"])},
                    ["work-a"],
                    f"seed-{i:02d}",
                )
        finally:
            owner.close()
        with server_for(arm, path) as server:
            with client_for(arm, server, config) as client:
                seeded, cursor = drain(client, None)
                require(
                    seeded == event_rows(path), "seed cursor does not cover owner rows"
                )
                for rev in range(1, warmup + count + 1):
                    if rev == warmup + 1:
                        start = resource_start()
                    mutate, read = cycle(client, 0, ids[0], rev, config)
                    previous_cursor = cursor
                    page, watch_sample = client.call("watch", cursor=cursor)
                    events, cursor, more = page
                    require(
                        events == [(len(ids) + rev, ids[0], "revised", rev + 1)]
                        and cursor
                        and not more,
                        "serial cursor missed exact revision",
                    )
                    if rev > warmup:
                        measurements["serialRevise"].append(mutate)
                        measurements["serialRead"].append(read)
                        measurements["serialWatch"].append(watch_sample)
                resources["serial"] = resource_finish(start, count * 3)
                last_page = page
            before = snapshot(path)
            restart_start = time.perf_counter_ns()
        with server_for(arm, path) as server:
            restart_ms = (time.perf_counter_ns() - restart_start) / 1e6
            start_reconnect = resource_start()
            for _ in range(config["coldClientReconnectsPerRepetition"]):
                start = time.perf_counter_ns()
                with client_for(arm, server, config) as client:
                    page, measured = client.call("watch", cursor=previous_cursor)
                require(page == last_page, "restarted server replay differed")
                measurements["coldReconnect"].append(
                    [(time.perf_counter_ns() - start) / 1e6, *measured[1:]]
                )
            resources["coldReconnect"] = resource_finish(
                start_reconnect, config["coldClientReconnectsPerRepetition"]
            )
            require(snapshot(path) == before, "cursor replay changed owner rows")

            # Each worker has its own request and generated client. Warmups
            # finish before the common measured start; no shared CAS race.
            ready = threading.Barrier(workers + 1, timeout=30)
            go = threading.Event()

            def work(i):
                rows = []
                with client_for(arm, server, config) as client:
                    for rev in range(1, load_warmup + 1):
                        cycle(client, i, ids[i], rev, config)
                    ready.wait()
                    require(go.wait(30), "load start barrier expired")
                    for rev in range(load_warmup + 1, load_warmup + load_count + 1):
                        rows.append(cycle(client, i, ids[i], rev, config))
                return rows

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(work, i) for i in range(1, workers + 1)]
                ready.wait()
                start = resource_start()
                go.set()
                for future in futures:
                    for mutate, read in future.result():
                        measurements["loadRevise"].append(mutate)
                        measurements["loadRead"].append(read)
                resources["load"] = resource_finish(start, workers * load_count * 2)
            with client_for(arm, server, config) as client:
                loaded, _ = drain(client, cursor)
            require(
                loaded == event_rows(path)[len(ids) + warmup + count :],
                "load cursor does not match persisted owner order",
            )
        revisions = [1 + warmup + count] + [1 + load_warmup + load_count] * workers
        digest = verify_owner(path, ids, revisions, config)
    expected_samples = (
        count,
        count,
        count,
        config["coldClientReconnectsPerRepetition"],
        workers * load_count,
        workers * load_count,
    )
    require(
        tuple(map(len, measurements.values())) == expected_samples,
        "measurement lost a sample",
    )
    return {
        "arm": arm,
        "samples": measurements,
        "resources": resources,
        "serverInstanceRestartMilliseconds": restart_ms,
        "ownerLogicalSha256": digest,
        "ownerEventCount": sum(revisions),
    }


def stats(rows):
    values = sorted(rows)
    return {
        "n": len(values),
        "p50": statistics.median(values),
        "p95NearestRank": values[math.ceil(0.95 * len(values)) - 1],
        "min": values[0],
        "max": values[-1],
        "mean": statistics.mean(values),
        "sampleStdDev": statistics.stdev(values) if len(values) > 1 else None,
    }


def summarize(results, arms):
    aggregate = {}
    for arm in arms:
        entries = [r for r in results if r["arm"] == arm]
        summary = {}
        for op in entries[0]["samples"]:
            rows = [x for r in entries for x in r["samples"][op]]
            summary[op] = {
                "latencyMilliseconds": stats([r[0] for r in rows]),
                "requestBodyBytes": stats([r[1] for r in rows]),
                "responseBodyBytes": stats([r[2] for r in rows]),
            }
        aggregate[arm] = summary
    return aggregate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="small semantic check; never a performance receipt",
    )
    parser.add_argument(
        "--child",
        choices=json.loads(CONFIG_PATH.read_bytes())["arms"],
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    runtime = verify_runtime()
    config = configuration(args.smoke)
    if args.child:
        print(json.dumps(run_arm(args.child, config), sort_keys=True))
        return
    verify_fixture_source(config)
    results = []
    with tempfile.TemporaryDirectory(prefix="ec00-er043-clean-home-") as home:
        env = {
            "HOME": home,
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_PROXY": "*",
        }
        for repetition, arms in enumerate(config["armOrderByRepetition"], 1):
            for arm in arms:
                command = [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--child",
                    arm,
                ]
                if args.smoke:
                    command.append("--smoke")
                load_before = os.getloadavg()
                child = subprocess.run(
                    command,
                    env=env,
                    cwd=HERE,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=config["timeoutSecondsPerRepetition"],
                )
                require(child.returncode == 0, f"{arm} failed: {child.stderr[-4000:]}")
                report = json.loads(child.stdout)
                report["hostLoadAverageBefore"] = load_before
                report["hostLoadAverageAfter"] = os.getloadavg()
                report["repetition"] = repetition
                results.append(report)
    require(
        len({r["ownerLogicalSha256"] for r in results}) == 1,
        "arms did not produce common logical owner state",
    )
    require(
        len(results) == len(config["arms"]) * config["repetitionsPerArm"],
        "missing repetition",
    )
    print(
        json.dumps(
            {
                "qualification": "smoke-only"
                if args.smoke
                else "bounded-loopback-operational-observation",
                "configurationSha256": sha(CONFIG_PATH.read_bytes()),
                "configuration": config,
                "runtime": runtime,
                "host": {
                    "system": platform.system(),
                    "kernel": platform.release(),
                    "machine": platform.machine(),
                    "logicalCpus": os.cpu_count(),
                },
                "repetitions": results,
                "pooled": summarize(results, config["arms"]),
                "unestablished": [
                    "actual EC01 workload or ingress",
                    "generation/build time comparison",
                    "maintenance effort",
                    "architecture/performance advantage",
                ],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
