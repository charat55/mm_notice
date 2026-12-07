"""新着・更新の検知。

取得（scraper）と状態（state）と版保存（archive）をつなぎ、
「通知すべき変化」の一覧を返す。通知そのものは行わない。

検知ルール:
- 記事（notice / event / update）
  - 既読に無い ID → 新着（new）
  - 既読にあるがタイトルが変わった → 更新（updated）。公式は更新時にタイトルへ
    「[完了]」「(○月○日更新)」を付けるので、一覧のタイトルの変化を合図にする
    （一覧だけで判定でき、毎回すべての詳細ページを読まずに済む）
  - タグだけの変化（event の 実施中 → 終了 など）は通知せず、状態だけ更新する
- 不具合対応状況（knownissues）
  - key（カテゴリ＋内容）が既読に無い → 新着
  - state_hash（ステータス＋最終更新日＋回答）が変わった → 更新
- 初回（カテゴリが未初期化）: 全ページを読み、通知せずに既読登録と初版の保存だけ行う
- 記事は通常1ページ目だけを読む（掲載日の新しい順なので新着は必ず1ページ目に出る）。
  1ページ目が全件未読なら取りこぼし防止で追加ページも読む
- knownissues は並びが日付順ではないため毎回全ページを読む
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Literal

from .archive import Archive, Snapshot
from .scraper import (
    ARTICLE_CATEGORIES,
    ArticleDetail,
    KnownIssue,
    ListItem,
    SiteClient,
    fetch_detail,
    fetch_known_issues,
    fetch_list,
)
from .state import State, now_jst

log = logging.getLogger(__name__)

KNOWN_ISSUES = "knownissues"
CATCHUP_MAX_PAGES = 5  # 1ページ目が全件未読だったときに追加で読む上限


@dataclass
class Change:
    kind: Literal["new", "updated"]
    category: str  # notice / event / update / knownissues
    item_id: str
    title: str
    url: str
    snapshot: Snapshot
    previous_title: str | None = None
    detail: ArticleDetail | None = None  # 記事のとき
    issue: KnownIssue | None = None  # 不具合対応状況のとき
    # 通知成功後に state へ書き込む内容
    state_section: Literal["articles", "known_issues"] = "articles"
    state_key: str = ""
    state_record: dict = field(default_factory=dict)


@dataclass
class TrackResult:
    changes: list[Change] = field(default_factory=list)  # 通知対象
    seeded: list[Change] = field(default_factory=list)  # 初回登録（通知しない）
    errors: list[str] = field(default_factory=list)


def apply_change(state: State, archive: Archive, change: Change) -> None:
    """通知に成功した（または初回登録の）変化を、版保存と状態へ反映する。"""
    archive.commit(change.snapshot)
    getattr(state, change.state_section)[change.state_key] = change.state_record


def collect(client: SiteClient, state: State, archive: Archive) -> TrackResult:
    result = TrackResult()
    fetched_at = now_jst()

    for category in ARTICLE_CATEGORIES:
        try:
            _collect_articles(client, state, archive, category, fetched_at, result)
        except Exception as e:  # 1カテゴリの失敗で全体を止めない
            log.exception("%s の取得に失敗", category)
            result.errors.append(f"{category}: {e}")

    try:
        _collect_known_issues(client, state, archive, fetched_at, result)
    except Exception as e:
        log.exception("knownissues の取得に失敗")
        result.errors.append(f"{KNOWN_ISSUES}: {e}")

    return result


# --------------------------------------------------------------------------
def _collect_articles(
    client: SiteClient,
    state: State,
    archive: Archive,
    category: str,
    fetched_at: str,
    result: TrackResult,
) -> None:
    seeding = not state.is_initialized(category)
    items = fetch_list(client, category, max_pages=None if seeding else 1)

    if not seeding and all(state.article_key(category, i.article_id) not in state.articles for i in items):
        log.warning("%s: 1ページ目が全件未読のため追加ページも確認します", category)
        items = fetch_list(client, category, max_pages=CATCHUP_MAX_PAGES)

    # 古い順に処理して、通知が時系列に並ぶようにする
    for item in reversed(items):
        key = state.article_key(category, item.article_id)
        rec = state.articles.get(key)
        if rec is None:
            kind = "new"
        elif rec["title"] != item.title:
            kind = "updated"
        else:
            if rec.get("tag") != item.tag:  # 実施中 → 終了 など。通知はしない
                rec["tag"] = item.tag
            continue

        try:
            detail = fetch_detail(client, category, item.article_id)
        except Exception as e:
            # 既読にしないので次回もう一度試す
            log.warning("%s の詳細取得に失敗: %s", key, e)
            result.errors.append(f"{key}: {e}")
            continue

        snap = archive.prepare_article(detail, fetched_at)
        change = Change(
            kind=kind,
            category=category,
            item_id=item.article_id,
            title=item.title,
            url=item.url,
            snapshot=snap,
            previous_title=rec["title"] if rec else None,
            detail=detail,
            state_section="articles",
            state_key=key,
            state_record=_article_record(item, snap.version, rec, fetched_at),
        )
        (result.seeded if seeding else result.changes).append(change)


def _article_record(item: ListItem, version: int, prev: dict | None, now: str) -> dict:
    return {
        "title": item.title,
        "tag": item.tag,
        "date": item.date,
        "url": item.url,
        "version": version,
        "first_seen": prev["first_seen"] if prev else now,
        "last_changed": now,
    }


def _collect_known_issues(
    client: SiteClient,
    state: State,
    archive: Archive,
    fetched_at: str,
    result: TrackResult,
) -> None:
    seeding = not state.is_initialized(KNOWN_ISSUES)
    # 並びが日付順ではなく、2ページ目以降の項目が更新されても1ページ目に上がる保証が無い。
    # 全3ページ程度で負荷も小さいため、毎回全ページを読む。
    issues = fetch_known_issues(client, max_pages=None)

    for issue in reversed(issues):
        rec = state.known_issues.get(issue.key)
        if rec is None:
            kind = "new"
        elif rec["state_hash"] != issue.state_hash:
            kind = "updated"
        else:
            continue

        snap = archive.prepare_known_issue(issue, fetched_at)
        change = Change(
            kind=kind,
            category=KNOWN_ISSUES,
            item_id=issue.key,
            title=issue.report,
            url=issue.url,
            snapshot=snap,
            previous_title=f"{rec['status']}（{rec['updated']}）" if rec else None,
            issue=issue,
            state_section="known_issues",
            state_key=issue.key,
            state_record={
                "tag": issue.tag,
                "report": issue.report,
                "status": issue.status,
                "updated": issue.updated,
                "state_hash": issue.state_hash,
                "version": snap.version,
                "first_seen": rec["first_seen"] if rec else fetched_at,
                "last_changed": fetched_at,
            },
        )
        (result.seeded if seeding else result.changes).append(change)
