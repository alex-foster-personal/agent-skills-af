"""ci_kpis.py against a fake `gh`: no network, no token."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "ci_kpis.py"
_spec = importlib.util.spec_from_file_location("ci_kpis", SCRIPT)
assert _spec and _spec.loader
ci_kpis = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_kpis)


def _job(job_id: int, conclusion: str, step: str) -> dict:
    return {
        "id": job_id,
        "name": f"job-{job_id}",
        "conclusion": conclusion,
        "labels": ["ubuntu-latest"],
        "created_at": "2030-01-01T00:00:00Z",
        "started_at": "2030-01-01T00:00:10Z",
        "completed_at": "2030-01-01T00:01:00Z",
        "steps": [{"name": step, "conclusion": conclusion}],
    }


def _fake_gh(total_count: int, log: str):
    def run(cmd, **_kwargs):
        path = cmd[-1]
        if path.endswith("/logs"):
            body = log
        elif "/workflows/" in path:
            runs = [
                {
                    "id": 1,
                    "status": "completed",
                    "conclusion": "success",
                    "event": "push",
                    "run_started_at": "2030-01-01T00:00:00Z",
                    "updated_at": "2030-01-01T00:02:00Z",
                }
            ]
            body = json.dumps([{"total_count": total_count, "workflow_runs": runs}])
        elif "/jobs" in path:
            jobs = [_job(1, "success", "Test"), _job(2, "failure", "Run tests")]
            body = json.dumps([{"jobs": jobs}])
        else:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 403")
        return subprocess.CompletedProcess(cmd, 0, body, "")

    return run


ARGS = ["--repo", "example/example", "--workflow", "ci.yml"]


def test_report(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", _fake_gh(1, "t error: no space left on device\n"))
    assert ci_kpis.main(ARGS) == 0
    out = capsys.readouterr().out
    assert "push-to-verdict median=120s" in out
    assert "queue [ubuntu-latest] median=10s" in out
    assert "failures: infra=1 suite=0 unknown=0 of 2" in out
    assert "runners UNKNOWN" in out


def test_ordinary_test_failure_is_not_infra(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", _fake_gh(1, "t assert 1 == 2\n"))
    ci_kpis.main(ARGS)
    assert "failures: infra=0 suite=1" in capsys.readouterr().out


def test_skip_reason_does_not_hide_a_later_infra_line(monkeypatch, capsys):
    log = "t skipped [1] no space left on device\nt error: no space left on device\n"
    monkeypatch.setattr(subprocess, "run", _fake_gh(1, log))
    ci_kpis.main(ARGS)
    assert "failures: infra=1 suite=0" in capsys.readouterr().out


def test_truncated_window_fails_loudly(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_gh(5, ""))
    with pytest.raises(SystemExit, match="total_count=5"):
        ci_kpis.main(ARGS)


def test_p90_is_nearest_rank():
    assert ci_kpis.p90([1, 2, 3, 4, 5]) == "5s"
    assert ci_kpis.p90(list(range(1, 11))) == "9s"
    assert ci_kpis.p90([7]) == "7s"
