"""SQLite-backed, user-scoped persistent task queue with real execution.

Recurring tasks persist their own next occurrence. Claiming is atomic and
user-scoped; crashed RUNNING tasks are reclaimed on startup. Execution is always
bounded by max_tasks, and handlers come from the MCP toolkit (never empty).
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from ..storage.models import AutomationState, Task

TASK_TYPES = {
    "DISCOVER_JOBS", "MATCH_JOBS", "PREPARE_APPLICATIONS", "PROCESS_SEND_QUEUE",
    "SYNC_EMAIL", "CHECK_EVENTS", "DAILY_REPORT",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TaskQueue:
    def __init__(self, sessions: sessionmaker, *, user_id: str = "default") -> None:
        self.sessions = sessions
        self.user_id = user_id

    def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any] | None = None,
        *,
        scheduled_at: datetime | None = None,
        idempotency_key: str | None = None,
        interval_minutes: int = 0,
        schedule_key: str | None = None,
    ) -> dict[str, Any]:
        if task_type not in TASK_TYPES:
            return {"ok": False, "error": "unknown_task_type"}
        task_id = f"{task_type}:{secrets.token_hex(8)}"
        run_at = scheduled_at or _now()
        key = idempotency_key or (
            f"{self.user_id}:{schedule_key}:{run_at.isoformat()}" if schedule_key
            else f"{self.user_id}:{task_type}:{json.dumps(payload or {}, sort_keys=True, ensure_ascii=False)}"
        )
        with self.sessions() as session:
            existing = session.execute(
                select(Task).where(
                    Task.user_id == self.user_id, Task.idempotency_key == key
                )
            ).scalar_one_or_none()
            if existing:
                return {"ok": True, "task_id": existing.task_id, "created": False}
            session.add(Task(
                user_id=self.user_id, task_id=task_id, task_type=task_type,
                payload=json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                status="PENDING", scheduled_at=run_at, idempotency_key=key,
                schedule_key=schedule_key, interval_minutes=interval_minutes or None,
                created_at_task=_now(), created_at=_now(), updated_at=_now(),
            ))
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.execute(
                    select(Task).where(
                        Task.user_id == self.user_id, Task.idempotency_key == key
                    )
                ).scalar_one_or_none()
                if existing:
                    return {"ok": True, "task_id": existing.task_id, "created": False}
                raise
        return {"ok": True, "task_id": task_id, "created": True}

    def recover(self) -> dict[str, Any]:
        """Reclaim tasks orphaned by a crash. Idempotent; safe to call at startup."""
        stale = _now() - timedelta(minutes=5)
        with self.sessions() as session:
            orphaned = session.execute(
                select(Task).where(
                    Task.user_id == self.user_id,
                    Task.status == "RUNNING",
                    Task.started_at < stale,
                )
            ).scalars().all()
            for task in orphaned:
                if task.retry_count < 3:
                    task.status = "PENDING"
                    task.retry_count += 1
                    task.last_error = "reclaimed after worker loss"
                else:
                    task.status = "FAILED"
                    task.last_error = "reclaim limit exceeded"
                task.updated_at = _now()
            session.commit()
        return {"ok": True, "recovered": len(orphaned)}

    def is_paused(self) -> bool:
        with self.sessions() as session:
            state = session.execute(
                select(AutomationState).where(AutomationState.user_id == self.user_id)
            ).scalar_one_or_none()
            return True if state is None else bool(state.paused)

    def claim(self, task_type: str | None = None) -> Task | None:
        """Atomically claim one due task for the current user only."""
        if self.is_paused():
            return None
        with self.sessions() as session:
            stmt = select(Task).where(
                Task.user_id == self.user_id,
                Task.status == "PENDING",
                Task.scheduled_at <= _now(),
            )
            if task_type:
                stmt = stmt.where(Task.task_type == task_type)
            task = session.execute(stmt.order_by(Task.scheduled_at).limit(1)).scalar_one_or_none()
            if task is None:
                return None
            result = session.execute(
                update(Task)
                .where(
                    Task.id == task.id,
                    Task.user_id == self.user_id,
                    Task.status == "PENDING",
                )
                .values(status="RUNNING", started_at=_now(), updated_at=_now())
            )
            session.commit()
            if result.rowcount != 1:
                return None
            task.status = "RUNNING"
            return task

    def complete(self, task_id: str, *, error: str | None = None) -> dict[str, Any]:
        with self.sessions() as session:
            task = session.execute(
                select(Task).where(
                    Task.user_id == self.user_id, Task.task_id == task_id
                )
            ).scalar_one_or_none()
            if task is None:
                return {"ok": False, "error": "task_not_found"}
            task.status = "FAILED" if error else "DONE"
            task.finished_at = _now()
            if error:
                task.last_error = error[:1000]
                if task.retry_count < 3:
                    task.status = "PENDING"
                    task.scheduled_at = _now() + timedelta(minutes=2 ** task.retry_count)
                    task.retry_count += 1
            interval = task.interval_minutes
            schedule_key = task.schedule_key
            payload = task.payload or "{}"
            task_type = task.task_type
            task.updated_at = _now()
            session.commit()
            if not error and interval and schedule_key:
                next_run = _now() + timedelta(minutes=max(1, interval))
                session.add(Task(
                    user_id=self.user_id,
                    task_id=f"{task_type}:{secrets.token_hex(8)}",
                    task_type=task_type, payload=payload, status="PENDING",
                    scheduled_at=next_run,
                    idempotency_key=f"{self.user_id}:{schedule_key}:{next_run.isoformat()}",
                    schedule_key=schedule_key, interval_minutes=interval,
                    created_at_task=_now(), created_at=_now(), updated_at=_now(),
                ))
                session.commit()
        return {"ok": True, "task_id": task_id, "status": task.status}

    def run_due(
        self,
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]],
        *,
        max_tasks: int = 10,
    ) -> dict[str, Any]:
        """Run at most max_tasks due tasks. Never loops without bound (C5)."""
        executed = 0
        results: list[dict[str, Any]] = []
        for _ in range(max(0, min(max_tasks, 50))):
            task = self.claim()
            if task is None:
                break
            handler = handlers.get(task.task_type)
            if handler is None:
                error = f"no handler for {task.task_type}"
                self.complete(task.task_id, error=error)
                results.append({"task_id": task.task_id, "type": task.task_type, "result": {"ok": False, "error": error}})
                executed += 1
                continue
            try:
                payload = json.loads(task.payload or "{}")
                result = handler(payload)
                ok = bool(result.get("ok", True)) if isinstance(result, dict) else False
                self.complete(task.task_id, error=None if ok else f"handler returned ok=false: {result}")
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                self.complete(task.task_id, error=result["error"])
            results.append({"task_id": task.task_id, "type": task.task_type, "result": result})
            executed += 1
        return {"ok": True, "executed": executed, "paused": self.is_paused(), "results": results}

    def list_tasks(self, *, limit: int = 50) -> dict[str, Any]:
        with self.sessions() as session:
            rows = session.execute(
                select(Task).where(Task.user_id == self.user_id)
                .order_by(Task.id.desc()).limit(max(1, min(limit, 200)))
            ).scalars().all()
            return {
                "ok": True,
                "tasks": [
                    {
                        "task_id": t.task_id, "type": t.task_type, "status": t.status,
                        "scheduled_at": t.scheduled_at.isoformat() if t.scheduled_at else None,
                        "retry_count": t.retry_count, "last_error": t.last_error,
                        "schedule_key": t.schedule_key, "interval_minutes": t.interval_minutes,
                    }
                    for t in rows
                ],
            }
