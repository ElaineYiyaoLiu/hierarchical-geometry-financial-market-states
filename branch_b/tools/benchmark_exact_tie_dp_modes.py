"""Development-only D04 benchmark with explicit allocation-tracing modes.

Uses constant synthetic weights, not experimental-bank inputs.  The --seconds
argument controls only this development run, never the scientific fitter timeout.
Every case runs in an independent Python 3.14 process.
Use --jobs to run independent cases concurrently and --checkpoint-dir to
retain verified case results across invocations on persistent storage.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import errno
from functools import partial
import hashlib
from importlib import metadata
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
import tracemalloc


def require_python314():
    if tuple(sys.version_info[:2]) != (3, 14):
        raise RuntimeError("D04 benchmarks require actual Python 3.14")


def peak_process_memory():
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            record = Counters()
            record.cb = ctypes.sizeof(record)
            if not psapi.GetProcessMemoryInfo(
                kernel.GetCurrentProcess(), ctypes.byref(record), record.cb
            ):
                raise OSError("GetProcessMemoryInfo failed")
            return {"bytes": record.PeakWorkingSetSize,
                    "metric": "Windows PeakWorkingSetSize", "error_type": None}
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            import resource
            value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            scale = 1 if sys.platform == "darwin" else 1024
            return {"bytes": int(value * scale),
                    "metric": "ru_maxrss", "error_type": None}
        return {"bytes": None, "metric": "unavailable", "error_type": None}
    except Exception as exc:
        return {"bytes": None, "metric": "unavailable",
                "error_type": type(exc).__name__}


def provenance():
    root = Path(__file__).resolve().parents[2]
    files = [
        "branch_b/fitters/exact_tie_dp.py",
        "branch_b/tools/benchmark_exact_tie_dp_modes.py",
    ]

    def git(*args):
        try:
            return subprocess.check_output(
                ["git", "-C", str(root), *args],
                text=True, stderr=subprocess.DEVNULL
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    versions = {}
    for package in ("numpy", "pytest"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    return {
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_build": platform.python_build(),
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "dependency_versions": versions,
        "git_head": git("rev-parse", "HEAD"),
        "git_branch": git("branch", "--show-current"),
        "engine_head_blob": git("rev-parse", "HEAD:branch_b/fitters/exact_tie_dp.py"),
        "engine_worktree_blob": git(
            "hash-object", "--path=branch_b/fitters/exact_tie_dp.py",
            "branch_b/fitters/exact_tie_dp.py"
        ),
        "source_sha256": {
            item: (hashlib.sha256((root / item).read_bytes()).hexdigest()
                   if (root / item).is_file() else None)
            for item in files
        },
        "seed": None,
        "randomness": "none; deterministic constant synthetic weights",
    }


def measure(n, seconds, *, tracing):
    require_python314()
    from branch_b.fitters.exact_tie_dp import (
        ExactD04DeadlineExpired, exact_average_minmax_jacobian
    )

    weights = (0.5,) * (n * (n - 1) // 2)
    result = None
    status = None
    error = None
    maximum_states = None
    processed_levels = None
    if tracemalloc.is_tracing():
        raise RuntimeError("benchmark requires ownership of allocation tracing")
    if tracing:
        tracemalloc.start()

    started = monotonic()
    deadline = started + seconds
    try:
        result = exact_average_minmax_jacobian(
            n, weights, deadline_monotonic=deadline
        )
        ended = monotonic()
        status = "TIMEOUT" if ended >= deadline else "COMPLETED"
    except ExactD04DeadlineExpired as exc:
        ended = monotonic()
        status = "TIMEOUT" if ended >= deadline else "EARLY_DEADLINE_ERROR"
        error = type(exc).__name__
        maximum_states = exc.maximum_stage_states
        processed_levels = exc.processed_weight_levels
    except Exception as exc:
        ended = monotonic()
        status = "MEMORY_ERROR" if isinstance(exc, MemoryError) else "ERROR"
        error = type(exc).__name__
    finally:
        if tracing:
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        else:
            current, peak = None, None

    digest = None
    if result is not None:
        maximum_states = result.maximum_stage_states
        processed_levels = result.processed_weight_levels
        rational = [
            [[x.numerator, x.denominator] for x in row]
            for row in result.jacobian
        ]
        digest = hashlib.sha256(
            json.dumps(rational, separators=(",", ":")).encode("ascii")
        ).hexdigest()
    return {
        "vertices": n,
        "edges": len(weights),
        "weight": 0.5,
        "budget_seconds": seconds,
        "tracemalloc_enabled": tracing,
        "status": status,
        "engine_returned": result is not None,
        "hierarchy_count": result.hierarchy_count if result is not None else None,
        "strict_order_count": result.strict_order_count if result is not None else None,
        "maximum_stage_states": maximum_states,
        "processed_weight_levels": processed_levels,
        "jacobian_sha256": digest,
        "exception_type": error,
        "elapsed_seconds": ended - started,
        "deadline_elapsed": ended >= deadline,
        "deadline_overshoot_seconds": max(0.0, ended - deadline),
        "python_traced_current_bytes": current,
        "python_traced_peak_bytes": peak,
        "process_peak_memory": peak_process_memory(),
    }


def record_digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def load_checkpoint(path, identity):
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        record = envelope["record"]
        if envelope["identity"] == identity and envelope["sha256"] == record_digest(record):
            return record
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        return None
    return None


def save_checkpoint(path, identity, record):
    envelope = {"identity": identity, "sha256": record_digest(record), "record": record}
    handle = NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temporary_path = Path(handle.name)
    try:
        with handle:
            json.dump(envelope, handle, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def run_case(n, *, args, source):
    identity = {
        "provenance": source,
        "case": {"vertices": n, "budget_seconds": args.seconds,
                 "tracemalloc_enabled": args.tracemalloc},
    }
    # Python build is a tuple in memory and a list in JSON.
    identity = json.loads(json.dumps(identity))
    checkpoint = None
    if args.checkpoint_dir is not None:
        checkpoint = args.checkpoint_dir / f"{n}-{record_digest(identity)}.json"
        saved = load_checkpoint(checkpoint, identity)
        if saved is not None:
            return saved

    command = [
        sys.executable, "-B", "-m",
        "branch_b.tools.benchmark_exact_tie_dp_modes",
        "--worker", "--vertices", str(n), "--seconds", str(args.seconds),
    ]
    if args.tracemalloc:
        command.append("--tracemalloc")

    interruptions = []
    for attempt in range(args.retries + 1):
        try:
            child = subprocess.run(
                command, text=True, capture_output=True, timeout=args.seconds + 30
            )
        except subprocess.TimeoutExpired:
            interruptions.append({"status": "WORKER_WATCHDOG"})
        except OSError as exc:
            interruptions.append({"status": "WORKER_START_ERROR", "errno": exc.errno})
            if exc.errno not in {errno.EAGAIN, errno.EINTR}:
                break
        else:
            try:
                record = json.loads(child.stdout)
                status = record["case"]["status"]
                valid_statuses = {"COMPLETED", "TIMEOUT", "EARLY_DEADLINE_ERROR",
                                  "MEMORY_ERROR", "ERROR"}
                if status not in valid_statuses or child.returncode != int(status != "COMPLETED"):
                    raise ValueError("unexpected worker status")
            except (ValueError, KeyError, TypeError):
                interruptions.append({"status": "WORKER_ERROR", "returncode": child.returncode})
                # A positive exit with no valid result is a process or configuration
                # error. SIGKILL can indicate memory exhaustion. Keep its exit code.
                break
            if interruptions:
                record["worker_interruptions"] = interruptions
            if checkpoint is not None:
                save_checkpoint(checkpoint, identity, record)
            return record
        if attempt < args.retries:
            sleep(min(2 ** attempt, 8))

    return {
        "schema_version": 2,
        "scope": "development-only synthetic D04 benchmark",
        "provenance": source,
        "case": {**identity["case"], **interruptions[-1]},
        "worker_interruptions": interruptions,
    }


def main(argv=None):
    require_python314()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vertices", nargs="+", type=int, default=[3, 4, 5])
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--tracemalloc", action="store_true",
                        help="enable Python allocation tracing (off by default)")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--checkpoint-dir", type=Path)
    parser.add_argument("--retries", type=int, default=1,
                        help="additional attempts after a transient worker interruption")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if any(n < 2 for n in args.vertices):
        parser.error("vertices must be >= 2")
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("seconds must be finite and positive")
    if args.worker and len(args.vertices) != 1:
        parser.error("worker accepts exactly one vertex count")
    if args.jobs < 1 or args.retries < 0:
        parser.error("jobs must be positive and retries must be nonnegative")
    if args.checkpoint_dir is not None and len(set(args.vertices)) != len(args.vertices):
        parser.error("checkpointed vertex counts must be unique")

    if args.worker:
        record = {
            "schema_version": 2,
            "scope": "development-only synthetic D04 benchmark",
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "provenance": provenance(),
            "timing_scope": ("engine call with Python allocation tracing"
                             if args.tracemalloc else
                             "engine call without Python allocation tracing"),
            "state_scope": "completed-stage frontier; partial stage excluded",
            "case": measure(args.vertices[0], args.seconds,
                            tracing=args.tracemalloc),
        }
        print(json.dumps(record, allow_nan=False))
        return 0 if record["case"]["status"] == "COMPLETED" else 1

    if args.checkpoint_dir is not None:
        args.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    run = partial(run_case, args=args, source=provenance())
    failed = False
    if args.jobs == 1:
        for record in map(run, args.vertices):
            failed |= record["case"]["status"] != "COMPLETED"
            print(json.dumps(record, allow_nan=False), flush=True)
    else:
        with ThreadPoolExecutor(max_workers=args.jobs) as executor:
            futures = [executor.submit(run, n) for n in args.vertices]
            for future in as_completed(futures):
                record = future.result()
                failed |= record["case"]["status"] != "COMPLETED"
                print(json.dumps(record, allow_nan=False), flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
