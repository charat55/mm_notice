"""「現在有効なイベント一覧」を作る（Bot 側で1つだけ持つ一覧）。

期間は、マビモバ ツール集の Worker（mabimoba-deadlines）が LLM で抜き出したものを、合言葉付きで受け取る
（2026-12-08〜。LLM の出力を公開リポジトリに残さないため、Bot では LLM を使わない）。
受け取った期間のうち、Bot が記録している記事で、終了がまだ来ていないものを集める。
巡回のたびに作り直して data/events.json に書き出し、各サーバーへの反映（discord_events.py）の元データにする。
複数サーバーに導入されても、この一覧は1回だけ作る。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import httpx

from .analyzer import load_markdown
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


def fetch_periods(url: str, token: str, timeout: float = 30.0) -> tuple[list[dict], set[str]]:
    """Worker から記事ごとの期間を受け取る。([{key, start, end, ...}], 抽出を終えた記事のキー)。失敗したら例外。"""
    res = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    res.raise_for_status()
    data = res.json()
    events, analyzed = data.get("events"), data.get("analyzed")
    if not isinstance(events, list) or not isinstance(analyzed, list):
        raise RuntimeError("期間の一覧の形式が想定と違います")
    return events, set(analyzed)


def carry_over(events: list[ActiveEvent], previous_path: Path, analyzed: set[str], now: datetime) -> list[ActiveEvent]:
    """Worker がまだ抽出していない記事は、前回の一覧の期間のまま残す（取り込みの途中でサーバーイベントを消さないため）。"""
    if not previous_path.exists():
        return events
    have = {e.key for e in events}
    kept = list(events)
    for d in json.loads(previous_path.read_text(encoding="utf-8")):
        if d["key"] in have or d["key"] in analyzed:
            continue
        end = datetime.fromisoformat(d["end"])
        if end > now:
            kept.append(ActiveEvent(**{**d, "summary": None}))  # 昔の LLM の要約は書き戻さない
    kept.sort(key=lambda e: (e.end, e.start, e.key))
    return kept


def build_active_events(state: State, archive: Archive, now: datetime, periods: list[dict]) -> list[ActiveEvent]:
    events: list[ActiveEvent] = []
    for p in periods:
        key = p.get("key", "")
        category, _, article_id = key.partition(":")
        rec = state.articles.get(key)
        if category not in EVENT_CATEGORIES or rec is None:
            continue  # Bot がまだ記録していない記事は、次の回に回す
        end = parse_period(p.get("end"), is_end=True)
        if end is None or end <= now:
            continue
        start = parse_period(p.get("start"), is_end=False)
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
                summary=None,  # 要約は載せない（詳細は公式記事へのリンク）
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
