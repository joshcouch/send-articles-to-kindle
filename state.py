"""Persistent state and library tracking for seen and delivered Documents."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DEFAULT_STATE_PATH = Path("state.json")


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class StateStore:
    """Manages processed document IDs per source and a structured library log in state.json."""

    def __init__(self, path: Path | str = DEFAULT_STATE_PATH) -> None:
        self.path = Path(path)
        self._seen: dict[str, list[str]] = {}
        self._library: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self._seen = {}
            self._library = {}
            return
        with self.path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError(f"Expected JSON object in {self.path}, got {type(raw).__name__}")

        # Support both structured format {"seen": {...}, "library": {...}}
        # and legacy flat format {"paul_graham": [...], "works_in_progress": [...]}
        if "seen" in raw and isinstance(raw["seen"], dict):
            self._seen = {
                str(source): [str(item) for item in items]
                for source, items in raw["seen"].items()
                if isinstance(items, list)
            }
            raw_lib = raw.get("library", {})
            self._library = {
                str(doc_id): dict(entry)
                for doc_id, entry in raw_lib.items()
                if isinstance(entry, dict)
            } if isinstance(raw_lib, dict) else {}
        else:
            self._seen = {
                str(source): [str(item) for item in items]
                for source, items in raw.items()
                if isinstance(items, list)
            }
            self._library = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seen": self._seen,
            "library": self._library,
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
                fh.write("\n")
            os.replace(tmp_name, self.path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def get_seen(self, source: str) -> set[str]:
        return set(self._seen.get(source, []))

    def get_library_entry(self, doc_id: str) -> dict[str, Any] | None:
        entry = self._library.get(doc_id)
        return dict(entry) if entry is not None else None

    def mark_seen(self, source: str, doc_id: str) -> bool:
        """Record a single document ID as seen and persist immediately."""
        items = self._seen.setdefault(source, [])
        if doc_id in items:
            return False
        items.append(doc_id)
        self.save()
        return True

    def mark_many_seen(self, source: str, doc_ids: Iterable[str]) -> int:
        """Record multiple document IDs as seen and persist once."""
        items = self._seen.setdefault(source, [])
        existing = set(items)
        added = 0
        for doc_id in doc_ids:
            if doc_id not in existing:
                items.append(doc_id)
                existing.add(doc_id)
                added += 1
        self.save()
        return added

    def record_library_item(
        self,
        *,
        source: str,
        doc_id: str,
        title: str,
        date: str,
        epub_path: Path | str,
        sent_to_kindle: bool,
        status: str,
        mark_as_seen: bool = True,
    ) -> None:
        """Record a saved/sent EPUB in the library index and optionally mark it seen."""
        now = _utc_now_iso()
        existing = self._library.get(doc_id, {})
        entry: dict[str, Any] = {
            "source": source,
            "title": title,
            "date": date,
            "epub_path": str(epub_path),
            "saved_at": existing.get("saved_at", now),
            "updated_at": now,
            "sent_to_kindle": bool(sent_to_kindle or existing.get("sent_to_kindle", False)),
            "sent_at": now if sent_to_kindle else existing.get("sent_at"),
            "status": status,
        }
        self._library[doc_id] = entry

        if mark_as_seen and source:
            items = self._seen.setdefault(source, [])
            if doc_id not in items:
                items.append(doc_id)

        self.save()
