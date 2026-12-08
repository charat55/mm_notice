"""マビノギモバイル公式サイトのニュース取得。

サイトはサーバー側で描画済みの静的HTMLなので httpx + BeautifulSoup で取得する。
このモジュールは「取得と整形」だけを担当し、既読判定・LLM解析・Discord送信は行わない。

単体実行:
    python -m src.scraper                 # 一覧4種を取得して表示
    python -m src.scraper --details 2     # 各カテゴリ先頭2件の詳細も取得
    python -m src.scraper --out tmp/scrape.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

BASE_URL = "https://mabinogimobile.nexon.co.jp"
JST = timezone(timedelta(hours=9))

# 記事IDを持つ一覧カテゴリ（knownissues は別扱い）
ARTICLE_CATEGORIES = ("notice", "event", "update")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
REQUEST_INTERVAL_SEC = 1.5  # 連続アクセス時のウェイト
TIMEOUT_SEC = 20
MAX_RETRIES = 3

# 全記事共通の装飾画像（本文画像から除外する）
BOILERPLATE_IMAGE_NAMES = {"header.png", "footer.png"}


# --------------------------------------------------------------------------
# データ構造
# --------------------------------------------------------------------------
@dataclass
class ListItem:
    """一覧ページ上の1記事。"""

    category: str  # notice / event / update
    article_id: str
    title: str
    tag: str  # お知らせ / キャンペーン / 実施中 / アップデート など
    date: str  # YYYY-MM-DD
    url: str
    thumbnail_url: str | None = None  # event のみ


@dataclass
class ArticleDetail:
    """記事詳細ページ。"""

    category: str
    article_id: str
    url: str
    title: str
    tag: str
    published_at: str | None  # ISO8601 (JST)
    body_text: str  # Discord 向けに整形したテキスト（Markdown 風）
    body_html: str  # LLM 解析・再整形用に元HTMLも保持
    image_urls: list[str] = field(default_factory=list)


@dataclass
class KnownIssue:
    """不具合対応状況の1件（記事IDが無いのでハッシュでキーを作る）。"""

    key: str  # カテゴリ + 不具合内容のハッシュ（同一不具合の識別）
    state_hash: str  # ステータス + 最終更新日 + 回答のハッシュ（更新検知用）
    tag: str
    report: str
    answer: str
    status: str  # 対応中 / 完了
    updated: str  # YYYY-MM-DD
    url: str = f"{BASE_URL}/news/knownissues"


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
class SiteUnavailable(RuntimeError):
    """公式サイトが 503 を返した（メンテナンス中は全ページが告知ページになり 503 が返る）。"""


class SiteClient:
    """ウェイト・リトライ付きの簡易クライアント。"""

    def __init__(self, interval: float = REQUEST_INTERVAL_SEC) -> None:
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ja"},
            timeout=TIMEOUT_SEC,
            follow_redirects=True,
        )
        self._interval = interval
        self._last_request = 0.0

    def get_html(self, path: str) -> str:
        url = urljoin(BASE_URL, path)
        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            wait = self._interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                self._last_request = time.monotonic()
                res = self._client.get(url)
                if res.status_code >= 500 or res.status_code == 429:
                    raise httpx.HTTPStatusError(
                        f"HTTP {res.status_code}", request=res.request, response=res
                    )
                res.raise_for_status()
                return res.text
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                last_error = e
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status is not None and 400 <= status < 500 and status != 429:
                    break  # 404 などはリトライしない
                time.sleep(2**attempt)
        status = getattr(getattr(last_error, "response", None), "status_code", None)
        if status == 503:
            raise SiteUnavailable(f"公式サイトがメンテナンス中（HTTP 503）: {url}")
        raise RuntimeError(f"取得失敗: {url} ({last_error})")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SiteClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


# --------------------------------------------------------------------------
# 一覧
# --------------------------------------------------------------------------
def _text(el: Tag | None) -> str:
    return el.get_text(" ", strip=True) if el else ""


def _normalize_date(s: str) -> str:
    """'2026.11.24' -> '2026-11-24'（解釈できなければそのまま返す）。"""
    m = re.search(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", s)
    return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}" if m else s.strip()


def _article_id_from_href(href: str, category: str) -> str | None:
    m = re.search(rf"/news/{category}/(\d+)", href)
    return m[1] if m else None


def parse_list(html: str, category: str) -> list[ListItem]:
    soup = BeautifulSoup(html, "lxml")
    items: list[ListItem] = []

    if category == "event":
        # 上部カルーセル（.l-news__card）は一覧と重複するので対象外
        for a in soup.select("a.c-event-list[href]"):
            aid = _article_id_from_href(a["href"], category)
            if not aid:
                continue
            img = a.select_one(".c-event-list__thumb img")
            items.append(
                ListItem(
                    category=category,
                    article_id=aid,
                    title=_text(a.select_one(".c-event-list__head-title")),
                    tag=_text(a.select_one(".c-event-list__head-tag")),
                    date=_normalize_date(_text(a.select_one(".c-event-list__date"))),
                    url=urljoin(BASE_URL, a["href"]),
                    thumbnail_url=img.get("src") if img else None,
                )
            )
    else:
        for row in soup.select(".c-news-list"):
            a = row.select_one("a.c-news-list__head-title[href]")
            aid = _article_id_from_href(a["href"], category) if a else None
            if not aid:
                continue
            items.append(
                ListItem(
                    category=category,
                    article_id=aid,
                    title=_text(a),
                    tag=_text(row.select_one(".c-news-list__head-tag")),
                    date=_normalize_date(_text(row.select_one(".c-news-list__date"))),
                    url=urljoin(BASE_URL, a["href"]),
                )
            )
    return items


MAX_PAGES_HARD_LIMIT = 20  # ページ送りの暴走防止


def _next_page_path(html: str) -> str | None:
    """ページネーションの「進む」リンク。最終ページでは None。"""
    a = BeautifulSoup(html, "lxml").select_one("a.c-pagination__next[href]")
    if a is None or "is-disabled" in (a.get("class") or []):
        return None
    return a["href"]


def _paginate(client: SiteClient, first_path: str, parse, max_pages: int | None) -> list:
    """一覧を max_pages ページ分（None なら最終ページまで）取得して結合する。"""
    limit = min(max_pages or MAX_PAGES_HARD_LIMIT, MAX_PAGES_HARD_LIMIT)
    path: str | None = first_path
    results: list = []
    visited: set[str] = set()
    for _ in range(limit):
        if path is None or path in visited:
            break
        visited.add(path)
        html = client.get_html(path)
        page = parse(html)
        if not page:
            break
        results.extend(page)
        path = _next_page_path(html)
    return results


def fetch_list(client: SiteClient, category: str, max_pages: int | None = 1) -> list[ListItem]:
    """一覧を取得する。max_pages=None で全ページ。"""
    if category not in ARTICLE_CATEGORIES:
        raise ValueError(f"未対応カテゴリ: {category}")
    items = _paginate(client, f"/news/{category}", lambda h: parse_list(h, category), max_pages)
    if not items:
        # 0件はサイト構造変更の可能性が高いので黙って成功扱いにしない
        raise RuntimeError(f"{category}: 一覧から記事を1件も抽出できませんでした（構造変更の可能性）")
    # ページ境界で重複した場合に備えて ID で一意化（先に出た方を残す）
    seen: set[str] = set()
    return [i for i in items if not (i.article_id in seen or seen.add(i.article_id))]


# --------------------------------------------------------------------------
# 詳細
# --------------------------------------------------------------------------
def _is_boilerplate_image(src: str) -> bool:
    return src.rsplit("/", 1)[-1].lower() in BOILERPLATE_IMAGE_NAMES


def _is_hidden(el: Tag) -> bool:
    return "display:none" in (el.get("style") or "").replace(" ", "").lower()


def html_to_discord_text(root: Tag) -> str:
    """本文HTMLを Discord 向けの Markdown 風テキストに変換する。"""

    def walk(node) -> str:
        if isinstance(node, NavigableString):
            return re.sub(r"\s+", " ", str(node).replace("\xa0", " "))
        if not isinstance(node, Tag) or _is_hidden(node):
            return ""
        name = node.name
        if name in ("style", "script", "img"):
            return ""
        inner = "".join(walk(c) for c in node.children)
        if name == "br":
            return "\n"
        if name in ("strong", "b"):
            s = inner.strip()
            return f"**{s}**" if s else ""
        if name in ("h1", "h2", "h3", "h4"):
            s = inner.strip()
            return f"\n\n**■ {s}**\n" if name in ("h1", "h2") else f"\n\n**{s}**\n"
        if name == "a":
            href = node.get("href", "")
            s = inner.strip()
            if href.startswith(("http", "/")) and s:
                return f"[{s}]({urljoin(BASE_URL, href)})"
            return inner
        if name == "li":
            s = inner.strip()
            # 中身が既に記号で始まる（■配布期間 など）なら箇条書き記号を重ねない
            return f"\n{s}" if s[:1] in "・■※●◆▼-" else f"\n・{s}"
        if name == "tr":
            cells = [walk(c).strip() for c in node.find_all(["td", "th"], recursive=False)]
            return "\n" + " | ".join(c for c in cells if c)
        if name in ("p", "div", "ul", "ol", "table", "section"):
            return f"\n{inner}\n"
        return inner

    text = walk(root)
    # 行ごとに前後の空白を除き、3行以上の空行を1つに詰める
    lines = [ln.strip() for ln in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_published_at(s: str) -> str | None:
    m = re.search(r"(\d{4})\.(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})", s)
    if not m:
        return None
    dt = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), tzinfo=JST)
    return dt.isoformat()


def parse_detail(html: str, category: str, article_id: str) -> ArticleDetail:
    soup = BeautifulSoup(html, "lxml")
    body = soup.select_one(".l-detail__contents .notice") or soup.select_one(".l-detail__contents")
    if body is None:
        raise RuntimeError(f"{category}/{article_id}: 本文要素が見つかりません（構造変更の可能性）")

    image_urls: list[str] = []
    for img in body.select("img[src]"):
        src = urljoin(BASE_URL, img["src"])
        if not _is_boilerplate_image(src) and src not in image_urls:
            image_urls.append(src)

    for s in body.select("style, script"):
        s.decompose()

    return ArticleDetail(
        category=category,
        article_id=article_id,
        url=f"{BASE_URL}/news/{category}/{article_id}",
        title=_text(soup.select_one(".l-detail__header-title")),
        tag=_text(soup.select_one(".l-detail__header-category")),
        published_at=_parse_published_at(_text(soup.select_one(".l-detail__header-date"))),
        body_text=html_to_discord_text(body),
        body_html=str(body),
        image_urls=image_urls,
    )


def fetch_detail(client: SiteClient, category: str, article_id: str) -> ArticleDetail:
    html = client.get_html(f"/news/{category}/{article_id}")
    return parse_detail(html, category, article_id)


# --------------------------------------------------------------------------
# 不具合対応状況
# --------------------------------------------------------------------------
def _sha1(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def parse_known_issues(html: str) -> list[KnownIssue]:
    soup = BeautifulSoup(html, "lxml")
    issues: list[KnownIssue] = []
    for row in soup.select("[data-known-issues-list] .p-knownissues__list"):
        tag = _text(row.select_one(".p-knownissues__list-tag"))
        report = _text(row.select_one(".p-knownissues__list-report"))
        answer = _text(row.select_one(".p-knownissues__list-answer-text"))
        status = _text(row.select_one(".p-knownissues__list-status"))
        time_spans = row.select(".p-knownissues__list-time span")
        updated = _normalize_date(_text(time_spans[-1])) if time_spans else ""
        if not report:
            continue
        issues.append(
            KnownIssue(
                key=_sha1(tag, report),
                state_hash=_sha1(status, updated, answer),
                tag=tag,
                report=report,
                answer=answer,
                status=status,
                updated=updated,
            )
        )
    return issues


def fetch_known_issues(client: SiteClient, max_pages: int | None = 1) -> list[KnownIssue]:
    # ?tab=knownIssuesDetails はタブ無しと同じHTMLが返るため取得しない
    issues = _paginate(client, "/news/knownissues", parse_known_issues, max_pages)
    if not issues:
        raise RuntimeError("knownissues: 1件も抽出できませんでした（構造変更の可能性）")
    seen: set[str] = set()
    return [i for i in issues if not (i.key in seen or seen.add(i.key))]


# --------------------------------------------------------------------------
# CLI（動作確認用）
# --------------------------------------------------------------------------
def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公式サイトのニュース取得テスト")
    parser.add_argument("--details", type=int, default=0, help="各カテゴリ先頭N件の詳細も取得")
    parser.add_argument("--out", help="結果をJSONで保存するパス")
    args = parser.parse_args(argv)

    result: dict = {"lists": {}, "details": [], "known_issues": []}
    with SiteClient() as client:
        for cat in ARTICLE_CATEGORIES:
            items = fetch_list(client, cat)
            result["lists"][cat] = [asdict(i) for i in items]
            print(f"\n=== {cat}: {len(items)}件")
            for i in items[:5]:
                print(f"  [{i.date}] ({i.tag}) {i.title}  #{i.article_id}")
            for i in items[: args.details]:
                d = fetch_detail(client, cat, i.article_id)
                result["details"].append(asdict(d))
                print(f"\n  --- 詳細 #{d.article_id} {d.title} / {d.published_at}")
                print(f"  画像 {len(d.image_urls)}枚: {d.image_urls[:2]}")
                print("  " + d.body_text[:400].replace("\n", "\n  "))

        issues = fetch_known_issues(client)
        result["known_issues"] = [asdict(i) for i in issues]
        print(f"\n=== knownissues: {len(issues)}件")
        for i in issues[:5]:
            print(f"  [{i.updated}] {i.status} ({i.tag}) {i.report}")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\n保存: {args.out}")
    return 0


if __name__ == "__main__":
    # Windows コンソール（cp932）でも絵文字等で落ちないようにする
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(_main())
