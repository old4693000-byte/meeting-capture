from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def safe_path(root: Path, relative: str) -> Path:
    result = (root / relative).resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError("檔案路徑超出會議目錄")
    return result


def timestamp(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"


class Session:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.meta = read_json(path / "meeting.json")
        if not isinstance(self.meta, dict):
            raise ValueError("找不到有效的會議資料")
        self.origin = None

    @classmethod
    def create(cls, base: Path, title: str, config: dict, clock=time.perf_counter):
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:60] or "會議"
        now = datetime.now().astimezone()
        folder = base / f"{now:%Y%m%d_%H%M%S}_{name}_{uuid.uuid4().hex[:6]}"
        folder.mkdir(parents=True)
        (folder / "screenshots").mkdir()
        atomic_json(folder / "meeting.json", {
            "schema": 1, "id": uuid.uuid4().hex, "title": title or "會議",
            "created_at": now.isoformat(), "state": "recording", "duration": 0,
            "config": config, "clock": "monotonic seconds from session start",
        })
        obj = cls(folder)
        obj.origin = clock()
        obj.clock = clock
        obj.event("session_started", 0)
        return obj

    def elapsed(self):
        return max(0.0, self.clock() - self.origin) if self.origin is not None else self.meta.get("duration", 0)

    def event(self, kind: str, at: float | None = None, **fields):
        event = {"kind": kind, "time": round(self.elapsed() if at is None else at, 6), **fields}
        with self.lock:
            with (self.path / "events.jsonl").open("a+b") as f:
                if f.tell():
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
                f.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        return event

    def events(self):
        path = self.path / "events.jsonl"
        if not path.exists():
            return []
        result = []
        with self.lock:
            lines = path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and "kind" in obj:
                    result.append(obj)
            except json.JSONDecodeError:
                continue  # Preserve the journal; recovery tolerates a torn final write.
        return result

    def update(self, **fields):
        with self.lock:
            self.meta.update(fields)
            atomic_json(self.path / "meeting.json", self.meta)

    def finish(self, state="complete"):
        duration = self.elapsed()
        self.event("session_stopped", duration, state=state)
        self.update(state=state, duration=duration, ended_at=datetime.now(timezone.utc).isoformat())


def list_sessions(base: Path):
    result = []
    if base.exists():
        for path in sorted(base.iterdir(), reverse=True):
            if path.is_dir() and (path / "meeting.json").exists():
                try:
                    result.append(Session(path))
                except (OSError, ValueError):
                    pass
    return result
