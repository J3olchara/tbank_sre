"""Exercise the five rollout strategies with real requests through Envoy."""

import argparse
from collections import Counter
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4


PROFILE = os.getenv("GATEWAY_PROFILE", "tbank-sre-gateway")
NAMESPACE = "taskboard-lab"
MANIFESTS = Path("deploy/k8s/gateway")
TASKS = "/api/tasks"
COLUMNS = ("time_utc", "phase", "method", "path", "experiment", "status", "version", "pod", "request_id")


def kubectl(*args, capture=False, show=False):
    command = ["kubectl", "--context", PROFILE, "-n", NAMESPACE, *map(str, args)]
    if show:
        print("$ " + shlex.join(command))
    result = subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE if capture else None, timeout=150)
    return result.stdout


def wait_for(check, description, timeout=30, interval=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(interval)
    raise RuntimeError(f"Timed out: {description}")


def apply_route(name):
    start = time.monotonic()
    kubectl("apply", "-f", MANIFESTS / "routes" / f"{name}.yaml", show=True)

    def accepted_generation():
        route = json.loads(kubectl("get", "httproute/taskboard", "-o", "json", capture=True))
        generation = route["metadata"]["generation"]
        for parent in route.get("status", {}).get("parents", []):
            if parent["parentRef"]["name"] != "taskboard":
                continue
            ready = {c["type"] for c in parent["conditions"]
                     if c["status"] == "True" and c.get("observedGeneration") == generation}
            if {"Accepted", "ResolvedRefs"} <= ready:
                return generation
        return None

    generation = wait_for(accepted_generation, f"HTTPRoute {name} Accepted and ResolvedRefs")
    print(f"HTTPRoute generation={generation} Accepted=True ResolvedRefs=True")
    return start


class Traffic:
    def __init__(self, base_url, stream):
        self.base_url = base_url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}))
        self.log = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator="\n")
        self.log.writeheader()
        self.stream = stream

    def request(self, phase, method="GET", path=TASKS, experiment="", payload=None):
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        if experiment:
            headers["X-Experiment"] = experiment
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        row = dict(time_utc=now, phase=phase, method=method, path=path, experiment=experiment,
                   status=0, version="", pod="", request_id="")
        body = b""
        try:
            try:
                response = self.opener.open(request, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                row.update(status=response.status, version=response.headers.get("X-App-Version", ""),
                           pod=response.headers.get("X-App-Pod", ""),
                           request_id=response.headers.get("X-Request-ID", ""))
                body = response.read()
        finally:
            self.log.writerow(row)
            self.stream.flush()
        return row, body

    def wait_version(self, version, pod_prefix="taskboard-"):
        def healthy():
            row, _ = self.request("route-ready", path="/readyz")
            return row["status"] == 200 and row["version"] == version and row["pod"].startswith(pod_prefix)

        wait_for(healthy, f"Envoy forwards to {pod_prefix} ({version})")

    def sample(self, phase, count, **kwargs):
        rows = [self.request(phase, **kwargs)[0] for _ in range(count)]
        summarize(phase, rows)
        return rows


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def summarize(phase, rows):
    counts = Counter(row["version"] for row in rows if row["status"] == 200 and row["pod"] and row["request_id"])
    errors = len(rows) - counts["v1"] - counts["v2"]
    pods = len({row["pod"] for row in rows if row["pod"]})
    print(f"{phase}: n={len(rows)} v1={counts['v1']} v2={counts['v2']} errors={errors} pods={pods}")
    require(errors == 0, f"{phase}: HTTP errors or missing release headers")
    return counts


def only(rows, version):
    require(all(row["version"] == version for row in rows), f"Expected only {version}")


@contextmanager
def test_task(traffic, phase):
    title = f"SRE gateway {uuid4().hex[:8]}"
    row, body = traffic.request(phase + "-create", method="POST",
                                payload={"title": title, "status": "todo", "description": ""})
    require(row["status"] == 201 and row["version"] == "v1", "Creating test task through v1 failed")
    task = json.loads(body)
    path = f"{TASKS}/{task['id']}"
    print(f"POST {TASKS} -> {row['status']} {row['version']} ({path})")
    try:
        yield path, title
    finally:
        row, _ = traffic.request(phase + "-cleanup", method="DELETE", path=path)
        require(row["status"] == 204, f"Could not delete test task {path}")


def rolling(traffic, output):
    print("\n=== 1. Rolling update ===")
    kubectl("apply", "-k", MANIFESTS / "rolling", show=True)
    kubectl("rollout", "status", "deployment/taskboard-rolling", "--timeout=120s", show=True)
    apply_route("rolling")
    traffic.wait_version("v1", "taskboard-rolling-")
    print("replicas=3, maxSurge=1, maxUnavailable=0, minReadySeconds=8")
    only(traffic.sample("rolling-before", 12), "v1")
    start = time.monotonic()
    kubectl("set", "image", "deployment/taskboard-rolling", "taskboard=tbank-sre-taskboard:v2", show=True)
    rows = []
    previous = None
    next_snapshot = start
    with (output / "rolling-replicasets.log").open("w") as log:
        while time.monotonic() - start < 120:
            rows.append(traffic.request("rolling-during")[0])
            if time.monotonic() >= next_snapshot:
                sets = json.loads(kubectl("get", "rs", "-l", "app.kubernetes.io/instance=rolling",
                                          "-o", "json", capture=True))["items"]
                state = {}
                for replica_set in sets:
                    status = replica_set["status"]
                    version = replica_set["spec"]["template"]["spec"]["containers"][0]["image"].rsplit(":", 1)[1]
                    state[version] = (status.get("replicas", 0), status.get("readyReplicas", 0),
                                      status.get("availableReplicas", 0))
                if state != previous:
                    progress = Counter(row["version"] or "error" for row in rows)
                    summary = " ".join(f"{v}={n}/{r}/{a}" for v, (n, r, a) in sorted(state.items()))
                    line = f"+{time.monotonic() - start:5.1f}s pods/ready/available {summary} | HTTP v1={progress['v1']} v2={progress['v2']}"
                    print(line)
                    print(line, file=log, flush=True)
                    previous = state
                if state.get("v2") == (3, 3, 3) and state.get("v1", (0, 0, 0))[0] == 0:
                    break
                next_snapshot = time.monotonic() + 1
            time.sleep(0.18)
        else:
            raise RuntimeError("Rolling update did not finish in 120 seconds")
    counts = summarize("rolling-during", rows)
    require(counts["v1"] > 0 and counts["v2"] > 0, "Traffic did not observe both versions during rollout")
    only(traffic.sample("rolling-after", 12), "v2")


def blue_green(traffic):
    print("\n=== 2. Blue/Green switch and rollback ===")
    apply_route("v1")
    traffic.wait_version("v1", "taskboard-v1-")
    with test_task(traffic, "blue-green") as (path, title):
        only(traffic.sample("blue-before", 12, path=path), "v1")
        for route, phase in [("v2", "green-after-switch"), ("v1", "blue-after-rollback")]:
            start = apply_route(route)
            traffic.wait_version(route, f"taskboard-{route}-")
            print(f"First confirmed {route} after applying route: {time.monotonic() - start:.2f}s")
            only(traffic.sample(phase, 12, path=path), route)
            row, body = traffic.request(phase + "-data", path=path)
            require(row["status"] == 200 and row["version"] == route and json.loads(body)["title"] == title,
                    f"{route} could not read the data created on v1")
            print(f"GET {path} -> {row['status']} {route}, same PostgreSQL row")


def canary(traffic):
    print("\n=== 3. Canary ramp 90/10 -> 50/50 -> 0/100 ===")
    for route, percent in [("canary-90-10", 10), ("canary-50-50", 50), ("v2", 100)]:
        apply_route(route)
        if percent == 100:
            traffic.wait_version("v2", "taskboard-v2-")
        else:
            time.sleep(1)
        count = 40 if percent == 100 else 120
        label = f"canary-{100 - percent}-{percent}"
        counts = summarize(label, [traffic.request(label)[0] for _ in range(count)])
        fraction = percent / 100
        expected = count * fraction
        tolerance = 4 * math.sqrt(expected * (1 - fraction))
        require(abs(counts["v2"] - expected) <= tolerance and (percent == 100 or 0 < counts["v2"] < count),
                f"Unexpected split for {label}")


def ab(traffic):
    print("\n=== 4. A/B routing on X-Experiment: beta ===")
    apply_route("ab")
    time.sleep(1)
    only(traffic.sample("ab-no-header", 12), "v1")
    only(traffic.sample("ab-control", 12, experiment="control"), "v1")
    only(traffic.sample("ab-beta", 12, experiment="beta"), "v2")


def shadow(traffic, output):
    print("\n=== 5. Shadow: mirror GET /api/tasks to v2 ===")
    apply_route("shadow")
    time.sleep(1)
    with test_task(traffic, "shadow") as (path, _):
        rows = traffic.sample("shadow-client", 8, path=path)
        only(rows, "v1")
        ids = {row["request_id"] for row in rows}

        def events(version):
            stdout = kubectl("logs", "-l", f"app.kubernetes.io/instance={version}", "-c", "taskboard",
                             "--tail=100", capture=True)
            entries = [json.loads(line) for line in stdout.splitlines()]
            matching = [e for e in entries if e.get("message") == "http_request" and e.get("method") == "GET"
                        and e.get("path") == path and e.get("service.version") == version]
            return matching if len(matching) >= len(rows) else None

        for version in ("v1", "v2"):
            logs = wait_for(lambda: events(version), f"{version} stdout contains {len(rows)} GET {path}", interval=0.5)
            require(len(logs) == len(rows) and all(e["status"] == 200 for e in logs), f"Unexpected {version} logs")
            logged_ids = {e["request.id"] for e in logs}
            expected_ids = ids == logged_ids if version == "v1" else ids.isdisjoint(logged_ids)
            require(expected_ids, f"Unexpected request IDs in {version} logs")
            with (output / f"shadow-{version}.jsonl").open("w") as stream:
                stream.writelines(json.dumps(entry) + "\n" for entry in logs)
            print(f"kubectl logs {version}: {len(logs)} x GET {path} -> 200, example request.id={logs[0]['request.id']}")
        print("All 8 client request IDs match v1 stdout. v2 processed 8 mirrored requests.")
    apply_route("v1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/hw08"))
    parser.add_argument("--pause", type=float, default=0, help="Seconds to display each result before the next strategy")
    args = parser.parse_args()
    if not math.isfinite(args.pause) or args.pause < 0:
        parser.error("--pause must be a nonnegative finite duration")
    args.output.mkdir(parents=True, exist_ok=True)
    base_url = f"http://127.0.0.1:{os.getenv('GATEWAY_PORT', '18090')}"
    print(f"minikube profile={PROFILE} | Envoy Gateway {base_url}")
    kubectl("get", "gateway/taskboard", "deployment/taskboard-v1", "deployment/taskboard-v2",
            "service/taskboard-v1", "service/taskboard-v2", show=True)
    with (args.output / "requests.csv").open("w", newline="") as stream:
        traffic = Traffic(base_url, stream)
        rolling(traffic, args.output)
        for check in (blue_green, canary, ab):
            time.sleep(args.pause)
            check(traffic)
        time.sleep(args.pause)
        shadow(traffic, args.output)
    print("\nPASS: Rolling, Blue/Green, Canary, A/B, Shadow")


if __name__ == "__main__":
    main()
