"""运行 CreatorOS 生产证据基准并输出可追溯 JSON。"""

import argparse
import json
import platform
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = BACKEND_ROOT.parent
DEFAULT_SUITES = (
    "tests/fault_injection/test_production_faults.py",
    "tests/evals/test_context_retrieval_eval.py",
    "tests/integration/test_delegated_content_pipeline.py",
)


def run_benchmark(iterations: int) -> dict[str, Any]:
    """重复执行关键证据套件并汇总通过率和延迟分位数。"""

    if iterations <= 0:
        raise ValueError("iterations 必须大于 0")
    suites = [_run_suite(suite, iterations) for suite in DEFAULT_SUITES]
    return {
        "benchmark_version": "creatoros-production-evidence-v1",
        "observed_at": datetime.now(UTC).isoformat(),
        "git_commit": _git_value("rev-parse", "HEAD"),
        "git_dirty": bool(_git_value("status", "--porcelain")),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "iterations": iterations,
        "all_passed": all(suite["pass_rate"] == 1.0 for suite in suites),
        "suites": suites,
    }


def _run_suite(node_id: str, iterations: int) -> dict[str, Any]:
    """执行单个 pytest 套件并保留每次耗时与末行摘要。"""

    runs: list[dict[str, Any]] = []
    for iteration in range(1, iterations + 1):
        started = time.perf_counter()
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", node_id, "-q"],
            cwd=BACKEND_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        duration_seconds = time.perf_counter() - started
        output_lines = [
            line.strip()
            for line in f"{completed.stdout}\n{completed.stderr}".splitlines()
            if line.strip()
        ]
        runs.append(
            {
                "iteration": iteration,
                "passed": completed.returncode == 0,
                "exit_code": completed.returncode,
                "duration_seconds": round(duration_seconds, 6),
                "summary": output_lines[-1] if output_lines else "no output",
            }
        )
    durations = [float(run["duration_seconds"]) for run in runs]
    passed_count = sum(bool(run["passed"]) for run in runs)
    return {
        "node_id": node_id,
        "command": f"{Path(sys.executable).name} -m pytest {node_id} -q",
        "pass_rate": passed_count / iterations,
        "passed_runs": passed_count,
        "failed_runs": iterations - passed_count,
        "duration_seconds": {
            "min": min(durations),
            "median": statistics.median(durations),
            "p95": _percentile(durations, 0.95),
            "max": max(durations),
        },
        "runs": runs,
    }


def _percentile(values: list[float], percentile: float) -> float:
    """用线性插值计算小样本延迟分位数。"""

    if not values:
        raise ValueError("values 不能为空")
    if not 0 <= percentile <= 1:
        raise ValueError("percentile 必须位于 [0, 1]")
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _git_value(*arguments: str) -> str:
    """读取基准对应的 Git 版本或工作区状态。"""

    completed = subprocess.run(
        ["git", *arguments],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else "unknown"


def main() -> int:
    """解析命令行、写入 JSON，并用退出码暴露基准失败。"""

    parser = argparse.ArgumentParser(description="运行 CreatorOS 生产证据 benchmark")
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    report = run_benchmark(arguments.iterations)
    output_path = arguments.output.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
