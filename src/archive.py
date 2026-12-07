"""記事の版（スナップショット）保存と差分作成。

保存先（data/archive/ 以下、Git 管理対象）:
    {category}/{article_id}/v001_20261207-0915.md    … 読みやすい本文（メタ情報＋整形済みテキスト）
    {category}/{article_id}/v001_20261207-0915.html  … 元の本文HTML（LLMの再解析や表示崩れの確認用）
    {category}/{article_id}/v002_20261208-1030.md / .html
    {category}/{article_id}/v002_20261208-1030.diff  … v001 → v002 の差分（unified diff）
    {category}/{article_id}/v002_20261208-1030.analysis.json … LLM の抽出結果（通知した版のみ）
    knownissues/{key}/v001_....md                    … 不具合対応状況も同じ形（HTML無し）

使い方は二段階: prepare_*() で版番号と差分を計算し（ファイルは書かない）、
通知に成功してから commit() で書き込む。通知に失敗した回は何も残らないので、
次回の実行で同じ差分をもう一度作って再通知できる。
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .scraper import ArticleDetail, KnownIssue

_FETCHED_LINE = re.compile(r"^- 取得日時: .*$", re.MULTILINE)
_VERSION_FILE = re.compile(r"^v(\d{3,})_.*\.md$")


@dataclass
class Snapshot:
    directory: Path
    version: int
    stem: str  # v002_20261208-1030
    markdown: str
    html: str | None
    diff: str | None  # 前の版との差分。初版、または内容が同じなら None
    unchanged: bool = False  # 最新版と内容が同じ（新しい版を作らない）
    analysis: dict | None = None  # LLM の抽出結果（保存時に .analysis.json として書く）


class Archive:
    def __init__(self, root: Path) -> None:
        self.root = root

    # ---- 作成 -------------------------------------------------------------
    def prepare_article(self, detail: ArticleDetail, fetched_at: str) -> Snapshot:
        md = _render_article(detail, fetched_at)
        return self._prepare(self.root / detail.category / detail.article_id, md, detail.body_html, fetched_at)

    def prepare_known_issue(self, issue: KnownIssue, fetched_at: str) -> Snapshot:
        md = _render_known_issue(issue, fetched_at)
        return self._prepare(self.root / "knownissues" / issue.key, md, None, fetched_at)

    def commit(self, snap: Snapshot) -> None:
        if snap.unchanged:
            return
        snap.directory.mkdir(parents=True, exist_ok=True)
        _write(snap.directory / f"{snap.stem}.md", snap.markdown)
        if snap.html is not None:
            _write(snap.directory / f"{snap.stem}.html", snap.html)
        if snap.diff:
            _write(snap.directory / f"{snap.stem}.diff", snap.diff)
        if snap.analysis is not None:
            _write(
                snap.directory / f"{snap.stem}.analysis.json",
                json.dumps(snap.analysis, ensure_ascii=False, indent=2),
            )

    # ---- 読み出し -----------------------------------------------------------
    def article_dir(self, category: str, item_id: str) -> Path:
        return self.root / category / item_id

    def latest_markdown(self, category: str, item_id: str) -> Path | None:
        """最新の版の .md。"""
        latest = _latest_version_file(self.article_dir(category, item_id))
        return latest[1] if latest else None

    def latest_analysis(self, category: str, item_id: str) -> dict | None:
        """抽出結果がある版のうち最新のもの（無ければ None）。"""
        directory = self.article_dir(category, item_id)
        if not directory.is_dir():
            return None
        files = sorted(directory.glob("v*_*.analysis.json"))
        if not files:
            return None
        return json.loads(files[-1].read_text(encoding="utf-8"))

    def save_analysis(self, md_path: Path, analysis: dict) -> None:
        """既存の版に抽出結果を後から付ける（既存記事の一括抽出用）。"""
        _write(md_path.with_name(md_path.stem + ".analysis.json"), json.dumps(analysis, ensure_ascii=False, indent=2))

    # ---- 内部 -------------------------------------------------------------
    def _prepare(self, directory: Path, md: str, html: str | None, fetched_at: str) -> Snapshot:
        latest = _latest_version_file(directory)
        if latest is None:
            stem = f"v001_{_stamp(fetched_at)}"
            return Snapshot(directory, 1, stem, md, html, diff=None)

        latest_version, latest_path = latest
        prev_md = latest_path.read_text(encoding="utf-8")
        before, after = _comparable(prev_md), _comparable(md)
        if before == after:
            return Snapshot(directory, latest_version, latest_path.stem, md, html, diff=None, unchanged=True)

        version = latest_version + 1
        stem = f"v{version:03d}_{_stamp(fetched_at)}"
        diff = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=latest_path.name,
                tofile=f"{stem}.md",
                n=2,
            )
        )
        return Snapshot(directory, version, stem, md, html, diff=diff)


def _latest_version_file(directory: Path) -> tuple[int, Path] | None:
    if not directory.is_dir():
        return None
    found = [
        (int(m[1]), p) for p in directory.iterdir() if (m := _VERSION_FILE.match(p.name))
    ]
    return max(found) if found else None


def _comparable(md: str) -> str:
    """差分比較用: 取得日時の行を除く（取得のたびに変わるため）。"""
    text = _FETCHED_LINE.sub("", md)
    return text if text.endswith("\n") else text + "\n"


def _stamp(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%Y%m%d-%H%M")


def _write(path: Path, text: str) -> None:
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")


def _render_article(d: ArticleDetail, fetched_at: str) -> str:
    lines = [
        f"# {d.title}",
        "",
        f"- カテゴリ: {d.category} / {d.tag}",
        f"- URL: {d.url}",
        f"- 公開日時: {d.published_at or '不明'}",
        f"- 取得日時: {fetched_at}",
        "- 画像:",
        *[f"  - {u}" for u in d.image_urls],
        "",
        "---",
        "",
        d.body_text,
    ]
    return "\n".join(lines) + "\n"


def _render_known_issue(i: KnownIssue, fetched_at: str) -> str:
    lines = [
        f"# {i.report}",
        "",
        f"- カテゴリ: {i.tag}",
        f"- ステータス: {i.status}",
        f"- 最終更新: {i.updated}",
        f"- URL: {i.url}",
        f"- 取得日時: {fetched_at}",
        "",
        "---",
        "",
        i.answer,
    ]
    return "\n".join(lines) + "\n"
