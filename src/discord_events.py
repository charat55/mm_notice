"""「現在有効なイベント一覧」を Discord のサーバーイベント（Scheduled Events）へ反映する。

サーバーごとに、どの記事をどのサーバーイベントにしたかを data/discord_events.json に記録し、
巡回のたびに一覧と突き合わせて 作成 / 更新 / 終了・削除 を行う。

- 種類は「外部イベント」（entity_type=3）。場所は「エリン」で統一し、説明の「詳細」に公式サイトの記事
  へのリンクを入れる。開始・終了日時、説明（要点）、カバー画像を設定する。
- Bot に「イベントの作成」または「イベントの管理」権限が無いサーバーでは、エラーにせずスキップする。
- モデレーターが Discord 上で削除・終了・中止したイベントは、内容が変わらない限り作り直さない。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from .events import ActiveEvent
from .notifier import DiscordError, DiscordNotifier
from .scraper import USER_AGENT as SITE_USER_AGENT

log = logging.getLogger(__name__)

NAME_MAX = 100
DESCRIPTION_MAX = 1000
LOCATION = "エリン"  # 場所の欄はゲーム内の世界名で統一する（リンクは説明欄の「詳細」に入れる）
# 開始日時は未来でないと作成できないため、開催中のものは「今から少し後」で作る
START_MARGIN = timedelta(minutes=3)

STATUS_SCHEDULED, STATUS_ACTIVE, STATUS_COMPLETED, STATUS_CANCELED = 1, 2, 3, 4
CATEGORY_LABELS = {"event": "イベント", "notice": "お知らせ", "update": "ショップ/アップデート"}


@dataclass
class SyncResult:
    created: int = 0
    updated: int = 0
    started: int = 0
    ended: int = 0
    skipped_reason: str | None = None
    errors: list[str] = field(default_factory=list)


class EventStore:
    """data/discord_events.json: {guild_id: {記事キー: {"id", "hash", "removed"?}}}"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, dict]] = (
            json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        )

    def guild(self, guild_id: str) -> dict[str, dict]:
        return self.data.setdefault(guild_id, {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {g: dict(sorted(v.items())) for g, v in sorted(self.data.items())}
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def sync_scheduled_events(
    notifier: DiscordNotifier,
    events: list[ActiveEvent],
    store: EventStore,
    now: datetime,
) -> SyncResult:
    result = SyncResult()
    guild_id = notifier.guild_id
    try:
        existing = {e["id"]: e for e in notifier.request("GET", f"/guilds/{guild_id}/scheduled-events")}
    except DiscordError as e:
        result.skipped_reason = f"サーバーイベントを取得できません: {e}"
        return result

    records = store.guild(guild_id)
    active_keys = {e.key for e in events}

    for ev in events:
        rec = records.get(ev.key)
        payload = _payload(ev)
        content_hash = _hash(payload, ev.image_url)
        try:
            if rec and rec.get("removed"):
                if rec.get("hash") == content_hash:
                    continue  # 管理者が消した・終了させたもの。内容が変わらない限り作り直さない
                rec = None
            if rec and (rec["id"] not in existing or existing[rec["id"]]["status"] in (STATUS_COMPLETED, STATUS_CANCELED)):
                # Discord 上で削除・終了・中止された（モデレーターの操作。Bot が終了させるのは一覧から消えた後だけ）
                records[ev.key] = {"id": rec["id"], "hash": rec["hash"], "removed": True}
                continue
            if rec is None:
                created = _create(notifier, guild_id, ev, payload, now)
                records[ev.key] = {"id": created["id"], "hash": content_hash}
                result.created += 1
                existing[created["id"]] = created
                if datetime.fromisoformat(ev.start) <= now:
                    # 既に始まっているものは、すぐ「開催中」にする（開始日時の前でも切り替えられる）
                    notifier.request(
                        "PATCH", f"/guilds/{guild_id}/scheduled-events/{created['id']}", json={"status": STATUS_ACTIVE}
                    )
                    result.started += 1
                continue

            current = existing[rec["id"]]
            if rec["hash"] != content_hash:
                body = dict(payload)
                if current["status"] == STATUS_ACTIVE:
                    body.pop("scheduled_start_time", None)  # 開催中は開始日時を変えられない
                elif datetime.fromisoformat(ev.start) <= _now() + START_MARGIN:
                    body["scheduled_start_time"] = (_now() + START_MARGIN).isoformat()
                image = _image_data_uri(ev.image_url)
                if image:
                    body["image"] = image
                current = notifier.request("PATCH", f"/guilds/{guild_id}/scheduled-events/{rec['id']}", json=body)
                rec["hash"] = content_hash
                result.updated += 1

            # 本来の開始日時を過ぎていて、まだ「予定」のものは「開催中」にする
            if current["status"] == STATUS_SCHEDULED and datetime.fromisoformat(ev.start) <= now:
                notifier.request(
                    "PATCH", f"/guilds/{guild_id}/scheduled-events/{rec['id']}", json={"status": STATUS_ACTIVE}
                )
                result.started += 1
        except DiscordError as e:
            if e.status == 403:
                result.skipped_reason = "Bot に「イベントの作成」または「イベントの管理」権限がありません"
                return result
            log.warning("サーバーイベントの反映に失敗: %s: %s", ev.key, e)
            result.errors.append(f"{ev.key}: {e}")

    # 一覧から消えた（終了した）もの
    for key in [k for k in records if k not in active_keys]:
        rec = records.pop(key)
        if rec.get("removed") or rec["id"] not in existing:
            continue
        status = existing[rec["id"]]["status"]
        try:
            if status == STATUS_ACTIVE:
                notifier.request(
                    "PATCH", f"/guilds/{guild_id}/scheduled-events/{rec['id']}", json={"status": STATUS_COMPLETED}
                )
            elif status == STATUS_SCHEDULED:
                notifier.request("DELETE", f"/guilds/{guild_id}/scheduled-events/{rec['id']}")
            else:
                continue  # 既に終了・中止されている
            result.ended += 1
        except DiscordError as e:
            log.warning("サーバーイベントの終了に失敗: %s: %s", key, e)

    return result


# --------------------------------------------------------------------------
def _payload(ev: ActiveEvent) -> dict:
    label = CATEGORY_LABELS.get(ev.category, ev.category)
    head, tail = f"【{label}】\n", f"\n\n詳細: {ev.url}"
    # 上限を超えるときは要点の方を切り詰め、末尾のリンクは必ず残す
    body = _fit_lines(ev.summary or ev.title, DESCRIPTION_MAX - len(head) - len(tail))
    description = head + body + tail
    return {
        "name": _truncate(ev.title, NAME_MAX),
        "privacy_level": 2,  # GUILD_ONLY
        "entity_type": 3,  # EXTERNAL
        "entity_metadata": {"location": LOCATION},
        "scheduled_start_time": ev.start,
        "scheduled_end_time": ev.end,
        "description": description,
    }


def _create(notifier: DiscordNotifier, guild_id: str, ev: ActiveEvent, payload: dict, now: datetime) -> dict:
    body = dict(payload)
    image = _image_data_uri(ev.image_url)
    if image:
        body["image"] = image
    # レート制限で待たされることがあるので、送る直前の時刻で「今から少し後」を決める
    if datetime.fromisoformat(ev.start) <= _now() + START_MARGIN:
        body["scheduled_start_time"] = (_now() + START_MARGIN).isoformat()
    return notifier.request("POST", f"/guilds/{guild_id}/scheduled-events", json=body, throttle=True)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(payload: dict, image_url: str | None) -> str:
    # 開始日時は「今から少し後」に置き換えることがあるので、元の値で比べる
    raw = json.dumps({**payload, "image_url": image_url}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _image_data_uri(url: str | None) -> str | None:
    """カバー画像を取得して data URI にする（失敗したら画像なしで続ける）。"""
    if not url:
        return None
    try:
        res = httpx.get(url, headers={"User-Agent": SITE_USER_AGENT}, timeout=20, follow_redirects=True)
        res.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("カバー画像を取得できません: %s (%s)", url, e)
        return None
    mime = res.headers.get("content-type", "image/png").split(";")[0]
    if not mime.startswith("image/"):
        return None
    return f"data:{mime};base64,{base64.b64encode(res.content).decode('ascii')}"


def _fit_lines(s: str, limit: int) -> str:
    """limit 字に収まるよう、行の区切りで切って「…」を付ける（1行目から長すぎるときは途中で切る）。"""
    if len(s) <= limit:
        return s
    cut = s[: limit - 2].rstrip()
    nl = cut.rfind("\n")
    return (cut[:nl].rstrip() if nl > 0 else cut) + "\n…"


def _truncate(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[: limit - 1] + "…"
