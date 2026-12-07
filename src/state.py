"""通知済み状態（data/notified.json）の読み書き。

Phase 2 で DB へ移すときは、このモジュールの State と同じ形の操作
（get / put / is_initialized / mark_initialized / save）を持つクラスに差し替える。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from .scraper import JST

SCHEMA_VERSION = 1


def now_jst() -> str:
    return datetime.now(JST).isoformat(timespec="seconds")


class State:
    """
    構造:
    {
      "schema_version": 1,
      "initialized": ["notice", "event", "update", "knownissues"],  # 初回の既読登録が済んだカテゴリ
      "articles": {
        "notice:3586353": {"title", "tag", "date", "url", "version", "first_seen", "last_changed"}
      },
      "known_issues": {
        "<key>": {"tag", "report", "status", "updated", "state_hash", "version", "first_seen", "last_changed"}
      }
    }
    """

    def __init__(self, path: Path, data: dict | None = None) -> None:
        self.path = path
        data = data or {}
        self.initialized: set[str] = set(data.get("initialized", []))
        self.articles: dict[str, dict] = data.get("articles", {})
        self.known_issues: dict[str, dict] = data.get("known_issues", {})

    @classmethod
    def load(cls, path: Path) -> "State":
        if not path.exists():
            return cls(path)
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        if data.get("schema_version") != SCHEMA_VERSION:
            raise RuntimeError(f"{path}: 未対応の schema_version {data.get('schema_version')}")
        return cls(path, data)

    @staticmethod
    def article_key(category: str, article_id: str) -> str:
        return f"{category}:{article_id}"

    def is_initialized(self, category: str) -> bool:
        return category in self.initialized

    def mark_initialized(self, category: str) -> None:
        self.initialized.add(category)

    def save(self) -> None:
        data = {
            "schema_version": SCHEMA_VERSION,
            "initialized": sorted(self.initialized),
            "articles": dict(sorted(self.articles.items())),
            "known_issues": dict(sorted(self.known_issues.items())),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 途中で落ちても壊れたJSONが残らないよう、一時ファイルに書いてから置き換える
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
