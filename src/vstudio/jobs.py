"""Single-worker serialized async job queue for heavy CPU media tasks.

Guarantees ONNX voice conversion, Whisper transcription, and HyperFrames rendering
never run concurrently (preventing RAM/swap OOM on laptops) and never block MCP
stdio tool calls past client timeouts.
"""

from __future__ import annotations

import json
import threading
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


class JobManager:
    def __init__(self, jobs_dir: Path) -> None:
        self._jobs_dir = jobs_dir
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self._worker_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def _job_file(self, job_id: str) -> Path:
        return self._jobs_dir / f"{job_id}.json"

    def _persist(self, record: dict[str, Any]) -> None:
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self._job_file(record["job_id"]).write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )

    def submit(self, kind: str, target: str, fn: Callable[[Callable[[str], None]], dict[str, Any]]) -> dict[str, Any]:
        job_id = f"{kind}-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "job_id": job_id,
            "kind": kind,
            "target": target,
            "status": "queued",
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "logs": [],
            "result": None,
            "error": None,
        }
        with self._state_lock:
            self._jobs[job_id] = record
            self._persist(record)

        def log_fn(msg: str) -> None:
            with self._state_lock:
                record["logs"].append(msg)
                if len(record["logs"]) > 80:
                    record["logs"] = record["logs"][-80:]
                self._persist(record)

        def runner() -> None:
            with self._worker_lock:
                with self._state_lock:
                    record["status"] = "running"
                    record["started_at"] = datetime.now(timezone.utc).isoformat()
                    self._persist(record)
                try:
                    res = fn(log_fn)
                    with self._state_lock:
                        record["status"] = "completed"
                        record["result"] = res
                        record["finished_at"] = datetime.now(timezone.utc).isoformat()
                        self._persist(record)
                except Exception as exc:
                    with self._state_lock:
                        record["status"] = "failed"
                        record["error"] = str(exc)
                        record["logs"].append(traceback.format_exc()[-1000:])
                        record["finished_at"] = datetime.now(timezone.utc).isoformat()
                        self._persist(record)

        t = threading.Thread(target=runner, name=f"job-{job_id}", daemon=True)
        t.start()
        return {
            "job_id": job_id,
            "kind": kind,
            "status": "queued",
            "message": f"Started background job {job_id}; poll with get_job_status.",
        }

    def get(self, job_id: str) -> dict[str, Any]:
        with self._state_lock:
            if job_id in self._jobs:
                return dict(self._jobs[job_id])
        p = self._job_file(job_id)
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        raise FileNotFoundError(f"Unknown job_id: {job_id}")

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        files = sorted(self._jobs_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]
        out = []
        for f in files:
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                out.append(
                    {
                        "job_id": rec.get("job_id"),
                        "kind": rec.get("kind"),
                        "target": rec.get("target"),
                        "status": rec.get("status"),
                        "created_at": rec.get("created_at"),
                        "finished_at": rec.get("finished_at"),
                        "error": rec.get("error"),
                    }
                )
            except Exception:
                continue
        return out
