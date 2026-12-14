"""Lightweight multi-node smoke tests for validating PR #26030 cleanup & archiving."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

NODE_INDEX = int(os.environ.get("LWS_WORKER_INDEX", "0"))
LOG_PREFIX = Path(os.environ.get("LOG_PREFIX", "/tmp/ci-cleanup-smoke-logs"))
BENCHMARK_JOB_NAME = os.environ.get("BENCHMARK_JOB_NAME", "")


def _write_plog(tag: str) -> None:
    plog_dir = Path("/root/ascend/log/debug/plog")
    plog_dir.mkdir(parents=True, exist_ok=True)
    marker = plog_dir / f"smoke_node{NODE_INDEX}_{tag}.log"
    marker.write_text(f"ascend-plog-marker node={NODE_INDEX} tag={tag}\n", encoding="utf-8")


def _write_compressible_dir(base_dir: Path, size_mb: int, *, include_secrets: bool = False) -> None:
    if base_dir.exists():
        shutil.rmtree(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    chunk = (f"node{NODE_INDEX} log line 0123456789abcdef repeating payload for gzip level-1 test\n" * 16384).encode(
        "utf-8"
    )
    target_bytes = size_mb * 1024 * 1024
    written = 0
    with (base_dir / f"node{NODE_INDEX}_sample.log").open("wb") as fh:
        while written < target_bytes:
            fh.write(chunk)
            written += len(chunk)
    sub = base_dir / "nested"
    sub.mkdir(exist_ok=True)
    (sub / f"node{NODE_INDEX}_info.txt").write_text(f"ok node={NODE_INDEX} size_mb={size_mb}\n", encoding="utf-8")
    if include_secrets:
        (base_dir / ".env").write_text("SECRET_TOKEN=must_not_be_archived\n", encoding="utf-8")
        (base_dir / "private.key").write_text("KEY_DATA=must_not_be_archived\n", encoding="utf-8")
        (base_dir / "cert.pem").write_text("PEM_DATA=must_not_be_archived\n", encoding="utf-8")
        link_path = base_dir / "symlink_skip.log"
        link_path.symlink_to(sub / f"node{NODE_INDEX}_info.txt")


def _barrier(name: str, expected_nodes: int = 2, timeout_s: int = 120) -> None:
    barrier_dir = LOG_PREFIX / f"smoke_barrier_{name}"
    barrier_dir.mkdir(parents=True, exist_ok=True)
    (barrier_dir / f"node{NODE_INDEX}.ready").write_text("ready\n", encoding="utf-8")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ready = sum(1 for i in range(expected_nodes) if (barrier_dir / f"node{i}.ready").exists())
        if ready >= expected_nodes:
            print(f"[smoke] barrier '{name}' reached by {ready}/{expected_nodes} nodes", flush=True)
            return
        time.sleep(1)
    raise TimeoutError(f"Barrier '{name}' timed out waiting for {expected_nodes} nodes")


def test_smoke_pass() -> None:
    """T3: Normal pass without --log-path; verify Post process + PVC benchmark + Ascend log upload."""
    _write_plog("t3_pass")
    if NODE_INDEX == 0:
        if BENCHMARK_JOB_NAME:
            bench_dir = Path("/root/.cache/benchmark_results") / BENCHMARK_JOB_NAME
            bench_dir.mkdir(parents=True, exist_ok=True)
            (bench_dir / "smoke_benchmark.json").write_text('{"status": "ok", "case": "t3"}\n', encoding="utf-8")
        outputs_dir = Path("outputs")
        outputs_dir.mkdir(exist_ok=True)
        (outputs_dir / "smoke_aisbench.txt").write_text("aisbench-smoke-ok\n", encoding="utf-8")
    _barrier("t3_pass")


def test_smoke_download() -> None:
    """T4: Multi-node --log-path parallel archive + compresslevel=1 + secret filtering."""
    _write_plog("t4_download")
    _write_compressible_dir(Path("/tmp/ci-dl-test"), size_mb=400, include_secrets=True)
    _barrier("t4_download")
    if NODE_INDEX != 0:
        # Keep worker running briefly so CI Archive exercises live kubectl exec on node1
        # while node0 exercises run.sh EXIT-trap archiving.
        time.sleep(25)


def test_smoke_fail_race() -> None:
    """T5: FAIL_TAG failure + concurrent EXIT trap vs CI kubectl exec flock race + Ascend plog."""
    _write_plog("t5_fail_race")
    _write_compressible_dir(Path("/tmp/ci-dl-race"), size_mb=400)
    _barrier("t5_fail_race")
    if NODE_INDEX == 0:
        assert False, "Intentional failure for T5 FAIL_TAG + flock race verification"
    time.sleep(45)


def test_smoke_cancel() -> None:
    """T2/T6: Long-running pods with large --log-path ready for manual Cancel verification."""
    _write_plog("t6_cancel")
    _write_compressible_dir(Path("/tmp/ci-dl-cancel"), size_mb=1500)
    _barrier("t6_cancel")
    print("READY_FOR_CANCEL_TEST", flush=True)
    time.sleep(600)


def test_smoke_missing_path() -> None:
    """T7: node0 has requested path, node1 does not; verify continue-on-error & partial upload."""
    _write_plog("t7_missing")
    target = Path("/tmp/ci-dl-partial")
    if NODE_INDEX == 0:
        _write_compressible_dir(target, size_mb=10)
    elif target.exists():
        shutil.rmtree(target)
    _barrier("t7_missing")
    if NODE_INDEX != 0:
        time.sleep(15)
