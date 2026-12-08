"""新着・更新の検知。

取得（scraper）と状態（state）と版保存（archive）をつなぎ、
「通知すべき変化」の一覧を返す。通知そのものは行わない。

検知ルール:
- 記事（notice / event / update）
  - 既読に無い ID → 新着（new）
  - 既読にあるがタイトルが変わった → 更新（updated）
  - 1ページ目（最新20件）は毎回詳細も読み、保存済みの最新版と本文・画像・公開日時を比べる。
    違えば更新（タイトルを変えずに本文だけ直した場合も拾う）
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
    SiteUnavailable,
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
    # 既に投稿済みの Discord スレッド {通知先チャンネルID: スレッドID}（更新時に返信先として使う）
    threads: dict[str, str] = field(default_factory=dict)
    # 通知成功後に state へ書き込む内容
    state_section: Literal["articles", "known_issues"] = "articles"
    state_key: str = ""
    state_record: dict = field(default_factory=dict)


@dataclass
class TrackResult:
    changes: list[Change] = field(default_factory=list)  # 通知対象
    seeded: list[Change] = field(default_factory=list)  # 初回登録（通知しない）
    errors: list[str] = field(default_factory=list)
    # 公式サイトのメンテナンス中で見送ったカテゴリ（エラーにはしない・初期化済みにもしない）
    skipped: list[str] = field(default_factory=list)


def apply_change(state: State, archive: Archive, change: Change) -> None:
    """通知に成功した（または初回登録の）変化を、版保存と状態へ反映する。"""
    archive.commit(change.snapshot)
    getattr(state, change.state_section)[change.state_key] = change.state_record


def collect(client: SiteClient, state: State, archive: Archive) -> TrackResult:
    result = TrackResult()
    fetched_at = now_jst()

    categories = (*ARTICLE_CATEGORIES, KNOWN_ISSUES)
    for i, category in enumerate(categories):
        try:
            if category == KNOWN_ISSUES:
                _collect_known_issues(client, state, archive, fetched_at, result)
            else:
                _collect_articles(client, state, archive, category, fetched_at, result)
        except SiteUnavailable as e:
            # メンテナンス中は全ページが同じ告知ページになるので、残りも読まずに次回へ回す
            log.warning("%s（今回の巡回は見送ります）", e)
            result.skipped.extend(categories[i:])
            break
        except Exception as e:  # 1カテゴリの失敗で全体を止めない
            log.exception("%s の取得に失敗", category)
            result.errors.append(f"{category}: {e}")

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
    # 本文まで比べる対象: 通常時の1ページ目（最新20件）
    body_check_ids = set() if seeding else {i.article_id for i in items}

    if not seeding and all(state.article_key(category, i.article_id) not in state.articles for i in items):
        log.warning("%s: 1ページ目が全件未読のため追加ページも確認します", category)
        items = fetch_list(client, category, max_pages=CATCHUP_MAX_PAGES)

    # 古い順に処理して、通知が時系列に並ぶようにする
    for item in reversed(items):
        key = state.article_key(category, item.article_id)
        rec = state.articles.get(key)
        title_changed = rec is not None and rec["title"] != item.title
        if rec is not None and rec.get("tag") != item.tag:  # 実施中 → 終了 など。通知はしない
            rec["tag"] = item.tag
        if rec is not None and item.thumbnail_url and rec.get("thumbnail") != item.thumbnail_url:
            rec["thumbnail"] = item.thumbnail_url  # サーバーイベントのカバー画像に使う
        if rec is not None and not title_changed and item.article_id not in body_check_ids:
            continue  # 既読・タイトル同じ・本文チェック対象外

        try:
            detail = fetch_detail(client, category, item.article_id)
        except Exception as e:
            # 既読にしないので次回もう一度試す
            log.warning("%s の詳細取得に失敗: %s", key, e)
            result.errors.append(f"{key}: {e}")
            continue

        snap = archive.prepare_article(detail, fetched_at)
        if rec is None:
            kind = "new"
        elif title_changed or (not snap.unchanged and snap.diff):
            kind = "updated"  # タイトル、または本文・画像・公開日時が変わった
        elif not snap.unchanged:
            # 既読だが保存済みの版が無い（版保存の導入前など）→ 通知せず初版だけ保存
            result.seeded.append(_article_change("new", category, item, snap, rec, detail, fetched_at))
            continue
        else:
            continue  # 変化なし

        change = _article_change(kind, category, item, snap, rec, detail, fetched_at)
        (result.seeded if seeding else result.changes).append(change)


def _article_change(
    kind: str,
    category: str,
    item: ListItem,
    snap: Snapshot,
    rec: dict | None,
    detail: ArticleDetail,
    fetched_at: str,
) -> Change:
    return Change(
        kind=kind,  # type: ignore[arg-type]
        category=category,
        item_id=item.article_id,
        title=item.title,
        url=item.url,
        snapshot=snap,
        previous_title=rec["title"] if rec else None,
        detail=detail,
        threads=dict(rec.get("threads", {})) if rec else {},
        state_section="articles",
        state_key=State.article_key(category, item.article_id),
        state_record=_article_record(item, snap.version, rec, fetched_at),
    )


def _article_record(item: ListItem, version: int, prev: dict | None, now: str) -> dict:
    record = {
        "title": item.title,
        "tag": item.tag,
        "date": item.date,
        "url": item.url,
        "version": version,
        "first_seen": prev["first_seen"] if prev else now,
        "last_changed": now,
    }
    thumbnail = item.thumbnail_url or (prev or {}).get("thumbnail")
    if thumbnail:
        record["thumbnail"] = thumbnail  # event 一覧のバナー（770x280）。サーバーイベントのカバー画像に使う
    if prev and prev.get("threads"):
        record["threads"] = dict(prev["threads"])
    return record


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
            threads=dict(rec.get("threads", {})) if rec else {},
            state_section="known_issues",
            state_key=issue.key,
            state_record={
                **({"threads": dict(rec["threads"])} if rec and rec.get("threads") else {}),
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
