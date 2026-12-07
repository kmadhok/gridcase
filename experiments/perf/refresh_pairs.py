"""Interleave immutable origin/main and working-tree refreshes on ONE synthetic store.

The ordinary refresh_bench.py remains the single-command golden checker. This runner adds
isolated persistent interpreters, pairing and a time budget for a heavily loaded host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import select
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "8cc932b808913d0e06e37afedf744f9ee9944c09"


def worker(source: Path, store: Path) -> None:
    os.environ["REFRESH_BENCH_SOURCE"] = str(source)
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    import refresh_bench as bench

    golden = json.loads(bench.GOLDEN.read_bytes())
    conn = bench.connect(store, read_only=True)
    print(
        json.dumps({"ready": True, "app": sys.modules["gridcase.server.app"].__file__}), flush=True
    )
    clock = SimpleNamespace(perf_counter=lambda: 0.0)
    try:
        with patch("gridcase.tools.base.time", clock), patch("gridcase.market_alarm.time", clock):
            for line in sys.stdin:
                command = json.loads(line)
                if command.get("reset"):
                    bench.clear_cache()
                    bench.clear_value_cache()
                at = datetime.fromisoformat(command["as_of"])
                output, stages = bench.refresh(conn, at)
                actual = bench.canonical_json(output)
                expected = bench.canonical_json(golden[command["as_of"]][command["state"]])
                response: dict[str, Any] = {
                    "identical": actual == expected,
                    "stages": stages,
                    "sha256": hashlib.sha256(actual.encode()).hexdigest(),
                }
                if actual != expected:
                    response["difference"] = bench.first_difference(
                        golden[command["as_of"]][command["state"]], output
                    )
                print(json.dumps(response), flush=True)
    finally:
        conn.close()


class Worker:
    def __init__(self, source: Path, store: Path, deadline: float, log: Path) -> None:
        self.deadline = deadline
        self.log = log.open("w")
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker",
                "--source",
                str(source),
                "--store",
                str(store),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
            env={**os.environ, "PYTHON_DOTENV_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.ready = self.receive()
        if Path(self.ready["app"]).resolve() != source / "gridcase/server/app.py":
            raise RuntimeError("worker imported the wrong product source")

    def receive(self) -> dict[str, Any]:
        assert self.process.stdout is not None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
            raise TimeoutError("paired benchmark time budget reached")
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("benchmark worker stopped; inspect its stderr log")
        result: dict[str, Any] = json.loads(line)
        return result

    def run(self, at: datetime, *, cold: bool = False) -> dict[str, Any]:
        assert self.process.stdin is not None
        self.process.stdin.write(
            json.dumps(
                {"as_of": at.isoformat(), "reset": cold, "state": "cold" if cold else "warm"}
            )
            + "\n"
        )
        self.process.stdin.flush()
        result = self.receive()
        if not result["identical"]:
            raise AssertionError(f"GOLDEN MISMATCH: {result['difference']}")
        return result

    def close(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.process.stdout:
            self.process.stdout.close()
        self.log.close()


def spread(values: list[float]) -> dict[str, float]:
    median = statistics.median(values)
    return {
        "median": median,
        "min": min(values),
        "max": max(values),
        "mad": statistics.median(abs(v - median) for v in values),
    }


def summarize(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    if not pairs:
        return summary
    for stage in pairs[0]["baseline"]["stages"]:
        summary[stage] = {}
        for unit in ("cpu_s", "wall_ms"):
            before = [p["baseline"]["stages"][stage][unit] for p in pairs]
            after = [p["candidate"]["stages"][stage][unit] for p in pairs]
            summary[stage][unit] = {
                "baseline": spread(before),
                "candidate": spread(after),
                "paired_improvement_pct": spread(
                    [100 * (b - a) / b for b, a in zip(before, after, strict=True)]
                ),
                "candidate_faster_pairs": sum(a < b for b, a in zip(before, after, strict=True)),
            }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--store", type=Path)
    parser.add_argument("--baseline", type=Path, default=ROOT / ".perf-tmp/baseline-8cc932b")
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--max-seconds", type=int, default=1800)
    parser.add_argument(
        "--report", type=Path, default=ROOT / "experiments/perf/refresh_round1_paired.json"
    )
    args = parser.parse_args()
    if args.worker:
        if args.source is None or args.store is None:
            parser.error("worker needs --source and --store")
        worker(args.source.resolve(), args.store.resolve())
        return
    if args.pairs < 1 or args.max_seconds < 1 or not args.baseline.is_dir():
        parser.error("need positive pairs/time budget and an exported baseline directory")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    import refresh_bench as bench

    scratch = ROOT / ".perf-tmp"
    scratch.mkdir(exist_ok=True)
    report: dict[str, Any] = {
        "baseline_commit": COMMIT,
        "pairs_per_cutoff": args.pairs,
        "golden_sha256": hashlib.sha256(bench.GOLDEN.read_bytes()).hexdigest(),
        "load_at_start": os.getloadavg(),
        "pairs": [],
        "cold": [],
        "complete": False,
    }
    start = time.monotonic()
    deadline = start + args.max_seconds
    workers: dict[str, Worker] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="paired-", dir=scratch) as directory:
            store = Path(directory) / "synthetic.duckdb"
            bench.build_store(store, 3_000_000)
            report["store_bytes"] = store.stat().st_size
            for name, source in (("baseline", args.baseline.resolve()), ("candidate", ROOT)):
                workers[name] = Worker(source, store, deadline, scratch / f"{name}-worker.err")
            report["workers"] = {name: w.ready for name, w in workers.items()}
            try:
                for at in bench.TIMES:
                    cold = {name: w.run(at, cold=True) for name, w in workers.items()}
                    report["cold"].append({"as_of": at.isoformat(), **cold})
                    for index in range(args.pairs):
                        pair = {
                            "as_of": at.isoformat(),
                            "repeat": index + 1,
                            "baseline": workers["baseline"].run(at),
                            "candidate": workers["candidate"].run(at),
                            "load": os.getloadavg(),
                        }
                        report["pairs"].append(pair)
                        report["summary"] = summarize(report["pairs"])
                        args.report.write_text(json.dumps(report, indent=2) + "\n")
                        print(
                            json.dumps(
                                {
                                    "as_of": at.isoformat(),
                                    "repeat": index + 1,
                                    **report["summary"]["total"],
                                }
                            ),
                            flush=True,
                        )
                report["complete"] = True
            finally:
                for w in workers.values():
                    w.close()
                workers.clear()
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        for w in workers.values():
            w.close()
        report["elapsed_wall_s"] = time.monotonic() - start
        args.report.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
