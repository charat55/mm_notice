"""「現在有効なイベント一覧」を作る（Bot 側で1つだけ持つ一覧）。

各記事の最新の抽出結果（.analysis.json）から、期間の終了がまだ来ていないものを集める。
巡回のたびに作り直して data/events.json に書き出し、各サーバーへの反映（discord_events.py）の元データにする。
複数サーバーに導入されても、この一覧は1回だけ作る。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .analyzer import format_extraction, load_markdown
from .archive import Archive
from .scraper import BASE_URL, JST
from .state import State

# サーバーイベントにする記事のカテゴリ（knownissues は期間を持たないので対象外）
EVENT_CATEGORIES = ("event", "notice", "update")

_DATETIME = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?")


@dataclass
class ActiveEvent:
    key: str  # "event:3595859"（state の記事キーと同じ）
    category: str
    article_id: str
    title: str
    url: str  # 公式サイトの記事
    start: str  # ISO8601（JST）
    end: str  # ISO8601（JST）
    summary: str | None  # Discord 向けに整形した要点
    image_url: str | None  # カバー画像（event 一覧のバナー、無ければ本文の1枚目）


def parse_period(value: str | None, *, is_end: bool) -> datetime | None:
    """「2026-12-07 06:00」「2026-11-25 メンテナンス後」などを日時にする。
    時刻が無ければ、開始はその日の 00:00、終了はその日の 23:59 とみなす。"""
    if not value:
        return None
    m = _DATETIME.search(value)
    if not m:
        return None
    y, mo, d = int(m[1]), int(m[2]), int(m[3])
    if m[4] is not None:
        hh, mm = int(m[4]), int(m[5])
    else:
        hh, mm = (23, 59) if is_end else (0, 0)
    try:
        return datetime(y, mo, d, hh, mm, tzinfo=JST)
    except ValueError:
        return None


def build_active_events(state: State, archive: Archive, now: datetime) -> list[ActiveEvent]:
    events: list[ActiveEvent] = []
    for key, rec in state.articles.items():
        category, _, article_id = key.partition(":")
        if category not in EVENT_CATEGORIES:
            continue
        analysis = archive.latest_analysis(category, article_id)
        if not analysis or analysis.get("skipped_reason"):
            continue
        result = analysis.get("result") or {}
        if not result.get("actionable"):
            continue
        end = parse_period(result.get("period_end"), is_end=True)
        if end is None or end <= now:
            continue  # 終了日時が無い・終わったものは載せない
        start = parse_period(result.get("period_start"), is_end=False)
        if start is None or start > end:
            start = _published_at(archive, category, article_id) or now
        events.append(
            ActiveEvent(
                key=key,
                category=category,
                article_id=article_id,
                title=rec.get("title", ""),
                url=rec.get("url") or f"{BASE_URL}/news/{category}/{article_id}",
                start=start.isoformat(),
                end=end.isoformat(),
                summary=format_extraction(result),
                image_url=rec.get("thumbnail") or _first_image(archive, category, article_id),
            )
        )
    events.sort(key=lambda e: (e.end, e.start, e.key))
    return events


def write_events_json(path: Path, events: list[ActiveEvent]) -> None:
    """一覧を書き出す。中身が変わらなければ同じ内容になるよう、生成時刻などは入れない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps([asdict(e) for e in events], ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def _published_at(archive: Archive, category: str, article_id: str) -> datetime | None:
    md = archive.latest_markdown(category, article_id)
    if md is None:
        return None
    meta, _ = load_markdown(md)
    try:
        return datetime.fromisoformat(meta.get("published_at", ""))
    except ValueError:
        return None


def _first_image(archive: Archive, category: str, article_id: str) -> str | None:
    md = archive.latest_markdown(category, article_id)
    if md is None:
        return None
    m = re.search(r"^  - (https?://\S+)$", md.read_text(encoding="utf-8"), re.MULTILINE)
    return m[1] if m else None
