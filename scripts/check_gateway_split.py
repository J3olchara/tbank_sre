"""Measure the 90/10 Gateway API traffic split using 100–200 HTTP requests."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import time

from check_rollouts import MANIFESTS, PROFILE, TASKS, Traffic, apply_route, kubectl


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--output", type=Path, default=Path("artifacts/hw09"))
    args = parser.parse_args()
    if not 100 <= args.requests <= 200:
        parser.error("--requests must be between 100 and 200")
    args.output.mkdir(parents=True, exist_ok=True)

    workloads = args.output / "workloads.yaml"
    with workloads.open("w") as stream:
        subprocess.run(["kubectl", "kustomize", str(MANIFESTS / "versions")], stdout=stream, check=True, timeout=30)
    kubectl("apply", "-f", workloads, show=True)
    for version in ("v1", "v2"):
        kubectl("rollout", "status", f"deployment/taskboard-{version}", "--timeout=120s", show=True)
    kubectl("apply", "-f", MANIFESTS / "gateway.yaml", show=True)
    kubectl("wait", "--for=condition=Programmed", "gateway/taskboard", "--timeout=90s", show=True)
    apply_route("canary-90-10")
    kubectl("get", "deployment/taskboard-v1", "deployment/taskboard-v2", "service/taskboard-v1",
            "service/taskboard-v2", "gateway/taskboard", show=True)
    for version in ("v1", "v2"):
        kubectl("get", "endpointslices", "-l", f"kubernetes.io/service-name=taskboard-{version}", show=True)
    route = json.loads(kubectl("get", "httproute/taskboard", "-o", "json", capture=True))
    weights = {ref["name"]: ref["weight"] for ref in route["spec"]["rules"][0]["backendRefs"]}
    print(f"HTTPRoute backend weights: {weights}")
    if weights != {"taskboard-v1": 90, "taskboard-v2": 10}:
        raise RuntimeError("Expected HTTPRoute weights 90/10")
    time.sleep(1)

    base = f"http://127.0.0.1:{os.getenv('GATEWAY_PORT', '18090')}"
    print(f"minikube profile={PROFILE} | {args.requests} x GET {base}{TASKS}")
    with (args.output / "requests.csv").open("w", newline="") as stream:
        rows = Traffic(base, stream).sample("split-90-10", args.requests)
    counts = Counter(row["version"] for row in rows)
    result = {
        "requests": args.requests,
        "weights": weights,
        "responses": {version: counts[version] for version in ("v1", "v2")},
        "percent": {version: 100 * counts[version] / args.requests for version in ("v1", "v2")},
        "http_errors": 0,
    }
    (args.output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    if not counts["v1"] or not counts["v2"]:
        raise RuntimeError("Both HTTPRoute backends must receive requests")


if __name__ == "__main__":
    main()
