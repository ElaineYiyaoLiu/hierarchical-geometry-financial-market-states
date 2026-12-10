import json
import subprocess
from types import SimpleNamespace

from branch_b.tools import benchmark_exact_tie_dp_modes as benchmark


def test_checkpoints_reuse_results_and_run_missing_or_corrupt_cases(tmp_path, monkeypatch):
    args = SimpleNamespace(
        seconds=10.0, tracemalloc=False, checkpoint_dir=tmp_path, retries=1
    )
    calls = []

    def run(command, **kwargs):
        vertices = int(command[command.index("--vertices") + 1])
        calls.append(vertices)
        record = {"case": {"vertices": vertices, "status": "COMPLETED"}}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(record))

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    source = {"python": "3.14", "source_sha256": {"engine": "same"}}
    result = benchmark.run_case(3, args=args, source=source)
    assert benchmark.run_case(3, args=args, source=source) == result
    assert benchmark.run_case(4, args=args, source=source)["case"]["vertices"] == 4

    checkpoint = next(tmp_path.glob("3-*.json"))
    envelope = json.loads(checkpoint.read_text())
    envelope["record"]["case"]["status"] = "TIMEOUT"
    checkpoint.write_text(json.dumps(envelope))
    assert benchmark.run_case(3, args=args, source=source) == result
    assert calls == [3, 4, 3]


def test_worker_watchdog_retries_but_measured_timeout_is_preserved(tmp_path, monkeypatch):
    args = SimpleNamespace(
        seconds=2.0, tracemalloc=False, checkpoint_dir=tmp_path, retries=2
    )
    calls = []

    def run(command, *, timeout, **kwargs):
        calls.append(timeout)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 1, stdout='{"case":{"status":"TIMEOUT"}}')

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    monkeypatch.setattr(benchmark, "sleep", lambda _: None)
    source = {"python": "3.14"}
    record = benchmark.run_case(6, args=args, source=source)
    assert record["case"]["status"] == "TIMEOUT"
    assert record["worker_interruptions"] == [{"status": "WORKER_WATCHDOG"}]
    assert benchmark.run_case(6, args=args, source=source) == record
    assert calls == [32.0, 32.0]
