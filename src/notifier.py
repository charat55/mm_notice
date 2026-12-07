"""Discord への通知（Bot Token で REST API を直接呼ぶ）。

通知先チャンネルの種類で送り方を変える:
- フォーラム / メディア（type 15 / 16）:
    新着   → 新しい投稿（スレッド）を作り、カテゴリに対応するタグを付ける
    更新   → その記事の投稿に返信する（スレッドが無ければ「【更新】」として新しく投稿）
- テキスト / アナウンス（type 0 / 5）: チャンネルにそのままメッセージを送る

send() は投稿したスレッドID（無ければ None）を返す。main が state に保存し、次回の更新時の返信先にする。
"""

from __future__ import annotations

import logging
import re
import time

import httpx

from .analyzer import format_extraction
from .tracker import Change

log = logging.getLogger(__name__)

API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://github.com/charat55/mm_notice, 0.1)"
SEND_INTERVAL_SEC = 1.0
MAX_RETRIES = 5

FORUM_TYPES = {15, 16}
TEXT_TYPES = {0, 5}

# カテゴリ → フォーラムのタグ名
TAG_NAMES = {
    "notice": "お知らせ",
    "update": "アップデート",
    "event": "イベント",
    "knownissues": "不具合対応状況",
}
COLORS = {
    "notice": 0x4E9BFF,
    "update": 0x2ECC71,
    "event": 0xF5A623,
    "knownissues": 0xE74C3C,
}

# Discord の上限
THREAD_NAME_MAX = 100
EMBED_TITLE_MAX = 256
EMBED_DESC_MAX = 4096
DESC_CHUNK = 3800  # 余裕を持たせて分割
GALLERY_MAX = 4  # 同じ url を持つ埋め込みは最大4枚まで画像ギャラリーになる
EMBEDS_PER_MESSAGE = 10
# ドキュメント上は「埋め込みの合計6000字」だが、実測では UTF-8 のバイト数でも制限がかかり、
# 1メッセージ約10,140バイト（日本語で約3,380字）を超えると 413 になる（2026-12-07 に実測）。
# 文字数とバイト数の両方で予算を管理する。
MESSAGE_BYTES = 9000  # 1メッセージ内の埋め込みの合計バイト数（余裕を持たせた値）
DESC_BYTES = 8000  # 続きのメッセージの本文1チャンクのバイト数
DIFF_EXCERPT_MAX = 3500
DIFF_EXCERPT_BYTES = 4500
SUMMARY_MAX = 1200  # 要点（AI抽出）の最大文字数
SUMMARY_BYTES = 3000
ISSUE_ANSWER_BYTES = 6000


class DiscordError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # HTTP ステータス（403 = 権限不足 など）


class DiscordNotifier:
    def __init__(self, token: str, channel_id: str) -> None:
        self.channel_id = channel_id
        self._client = httpx.Client(
            base_url=API_BASE,
            headers={"Authorization": f"Bot {token}", "User-Agent": USER_AGENT},
            timeout=30,
        )
        self._last_send = 0.0
        self.bot_user_id: str = self._request("GET", "/users/@me")["id"]
        channel = self._request("GET", f"/channels/{channel_id}")
        self.guild_id: str = channel["guild_id"]
        self.channel_type: int = channel["type"]
        if self.channel_type not in FORUM_TYPES | TEXT_TYPES:
            raise DiscordError(
                f"チャンネル {channel_id} は種類 {self.channel_type} のため投稿できません"
                "（フォーラムかテキストチャンネルのIDを指定してください。カテゴリ自体には投稿できません）"
            )
        self._tags = {t["name"]: t["id"] for t in channel.get("available_tags", [])}
        self._require_tag = bool(channel.get("flags", 0) & 16)
        if self.is_forum:
            missing = [n for n in TAG_NAMES.values() if n not in self._tags]
            if missing:
                log.warning("フォーラムに無いタグ: %s", missing)

    @property
    def is_forum(self) -> bool:
        return self.channel_type in FORUM_TYPES

    def close(self) -> None:
        self._client.close()

    # ---- 公開 -------------------------------------------------------------
    def send(self, change: Change) -> str | None:
        """通知して、投稿先スレッドID（フォーラム以外は None）を返す。"""
        if change.kind == "new":
            return self._post_full(change, update_header=False)

        thread_id = change.threads.get(self.channel_id)
        if self.is_forum and thread_id:
            try:
                self._send_message(thread_id, self._update_payload(change))
                self._rename_thread(thread_id, change.title)
                return thread_id
            except DiscordError as e:
                # スレッドが削除・ロックされている等 → 新しい投稿にする
                log.warning("スレッド %s への返信に失敗したので新規投稿します: %s", thread_id, e)
        return self._post_full(change, update_header=True)

    # ---- 投稿の組み立て -----------------------------------------------------
    def _post_full(self, change: Change, update_header: bool) -> str | None:
        """記事全体を投稿する。update_header=True なら更新の旨と差分も付ける。"""
        messages = self._full_messages(change)
        if update_header:
            # 全文側に要点が載るので、差分側には付けない
            messages.insert(0, self._update_payload(change, with_summary=False))

        if not self.is_forum:
            for m in messages:
                self._send_message(self.channel_id, m)
            return None

        prefix = "【更新】" if update_header else ""
        name = _truncate(prefix + change.title, THREAD_NAME_MAX)
        body: dict = {"name": name, "message": messages[0]}
        tag_id = self._tags.get(TAG_NAMES.get(change.category, ""))
        if tag_id:
            body["applied_tags"] = [tag_id]
        elif self._require_tag:
            raise DiscordError(f"タグ「{TAG_NAMES.get(change.category)}」がフォーラムにありません（タグ必須）")
        try:
            thread_id = self._request("POST", f"/channels/{self.channel_id}/threads", json=body, throttle=True)["id"]
        except DiscordError:
            # 失敗と返っても投稿だけ作られていることがある（2026-12-07 に 413 で実際に起きた）。
            # Bot が直前に作った同名の投稿があれば、それを使って続きを送り、重複投稿を防ぐ。
            thread_id = self._find_recent_own_thread(name)
            if thread_id is None:
                raise
            log.warning("投稿の作成は失敗と返りましたが、作成済みの投稿 %s が見つかったので続きを送ります", thread_id)
            if not self._starter_message_exists(thread_id):
                self._send_message(thread_id, messages[0])
        for m in messages[1:]:
            try:
                self._send_message(thread_id, m)
            except DiscordError as e:
                # 投稿自体はできているので失敗扱いにしない（重複投稿を防ぐ）
                log.warning("スレッド %s の続きの送信に失敗: %s", thread_id, e)
        return thread_id

    def _full_messages(self, change: Change) -> list[dict]:
        if change.issue is not None:
            return [self._known_issue_message(change)]

        d = change.detail
        assert d is not None
        color = COLORS.get(change.category)
        summary = self._summary_embed(change)
        images = d.image_urls

        first = {
            "title": _truncate(d.title or change.title, EMBED_TITLE_MAX),
            "url": d.url,
            "description": "",
            "color": color,
            "footer": {"text": f"{TAG_NAMES.get(change.category, change.category)} / {d.tag}"},
        }
        if d.published_at:
            first["timestamp"] = d.published_at
        if images:
            first["image"] = {"url": images[0]}
        # 2〜4枚目は同じ url の埋め込みにしてギャラリー表示にする
        gallery = [{"url": d.url, "image": {"url": u}} for u in images[1:GALLERY_MAX]]
        first_embeds = [*([summary] if summary else []), first, *gallery]

        # 要点・タイトル・画像URLなどと同じメッセージに入るので、その残りを本文の1通目に使う
        first_bytes = MESSAGE_BYTES - _embeds_bytes(first_embeds) - 100
        chunks = _split_text(d.body_text, DESC_CHUNK, DESC_BYTES, first_max_bytes=first_bytes) or [""]
        first["description"] = chunks[0]
        messages = [_payload(embeds=first_embeds)]

        for chunk in chunks[1:]:
            messages.append(_payload(embeds=[{"description": chunk, "color": color}]))

        rest = images[GALLERY_MAX:]
        for i in range(0, len(rest), EMBEDS_PER_MESSAGE):
            messages.append(
                _payload(embeds=[{"image": {"url": u}, "color": color} for u in rest[i : i + EMBEDS_PER_MESSAGE]])
            )
        return messages

    def _known_issue_message(self, change: Change) -> dict:
        i = change.issue
        assert i is not None
        return _payload(
            embeds=[
                {
                    "title": _truncate(i.report, EMBED_TITLE_MAX),
                    "url": i.url,
                    "description": _truncate(i.answer, EMBED_DESC_MAX, ISSUE_ANSWER_BYTES),
                    "color": COLORS["knownissues"],
                    "fields": [
                        {"name": "ステータス", "value": i.status or "-", "inline": True},
                        {"name": "最終更新", "value": i.updated or "-", "inline": True},
                        {"name": "カテゴリ", "value": i.tag or "-", "inline": True},
                    ],
                    "footer": {"text": TAG_NAMES["knownissues"]},
                }
            ]
        )

    def _update_payload(self, change: Change, with_summary: bool = True) -> dict:
        lines = [f"🔄 **内容が更新されました**（v{change.snapshot.version:03d}）"]
        if change.previous_title and change.previous_title != change.title:
            label = "変更前の状態" if change.issue is not None else "変更前のタイトル"
            lines.append(f"{label}: {change.previous_title}")
        excerpt = _diff_excerpt(change.snapshot.diff or "")
        embed = {
            "title": _truncate(change.title, EMBED_TITLE_MAX),
            "url": change.url,
            "description": f"```diff\n{excerpt}\n```" if excerpt else "（差分を取得できませんでした）",
            "color": COLORS.get(change.category),
            "footer": {"text": "＋追加 / −削除（全文はリンク先で確認できます）"},
        }
        if change.issue is not None:
            embed["fields"] = [
                {"name": "ステータス", "value": change.issue.status or "-", "inline": True},
                {"name": "最終更新", "value": change.issue.updated or "-", "inline": True},
            ]
        summary = self._summary_embed(change) if with_summary else None
        return _payload(content="\n".join(lines), embeds=[embed, *([summary] if summary else [])])

    def _summary_embed(self, change: Change) -> dict | None:
        """LLM の抽出結果の埋め込み。抽出が無い・行動できる情報が無いなら None。"""
        analysis = change.snapshot.analysis
        text = format_extraction(analysis["result"]) if analysis else None
        if not text:
            return None
        return {
            "title": "📌 要点（AI抽出）",
            "description": _truncate(text, SUMMARY_MAX, SUMMARY_BYTES),
            "color": COLORS.get(change.category),
            "footer": {"text": "AIによる自動抽出です。正確な内容は本文をご確認ください"},
        }

    # ---- HTTP -------------------------------------------------------------
    def _send_message(self, channel_id: str, payload: dict) -> dict:
        return self._request("POST", f"/channels/{channel_id}/messages", json=payload, throttle=True)

    def _find_recent_own_thread(self, name: str, within_sec: int = 600) -> str | None:
        """このフォーラムで Bot が直近 within_sec 秒以内に作った、同じ名前の投稿を探す。"""
        try:
            active = self._request("GET", f"/guilds/{self.guild_id}/threads/active")
        except DiscordError:
            return None
        now_ms = time.time() * 1000
        for t in active.get("threads", []):
            created_ms = (int(t["id"]) >> 22) + 1420070400000  # Discord の ID には作成時刻が入っている
            if (
                t.get("parent_id") == self.channel_id
                and t.get("owner_id") == self.bot_user_id
                and t.get("name") == name
                and now_ms - created_ms <= within_sec * 1000
            ):
                return t["id"]
        return None

    def _starter_message_exists(self, thread_id: str) -> bool:
        """フォーラム投稿の最初のメッセージ（ID は投稿と同じ）があるか。"""
        try:
            self._request("GET", f"/channels/{thread_id}/messages/{thread_id}")
            return True
        except DiscordError:
            return False

    def _rename_thread(self, thread_id: str, title: str) -> None:
        try:
            self._request("PATCH", f"/channels/{thread_id}", json={"name": _truncate(title, THREAD_NAME_MAX)})
        except DiscordError as e:
            log.info("スレッド名の変更をスキップ: %s", e)

    def request(self, method: str, path: str, *, json: dict | None = None, throttle: bool = False) -> dict:
        """Discord API を呼ぶ（レート制限・再試行つき）。サーバーイベントの同期などからも使う。"""
        return self._request(method, path, json=json, throttle=throttle)

    def _request(self, method: str, path: str, *, json: dict | None = None, throttle: bool = False) -> dict:
        for attempt in range(1, MAX_RETRIES + 1):
            if throttle:
                wait = SEND_INTERVAL_SEC - (time.monotonic() - self._last_send)
                if wait > 0:
                    time.sleep(wait)
                self._last_send = time.monotonic()
            try:
                res = self._client.request(method, path, json=json)
            except httpx.TransportError as e:
                log.warning("Discord への接続に失敗（%d回目）: %s", attempt, e)
                time.sleep(2**attempt)
                continue
            if res.status_code == 429:
                retry_after = float(res.json().get("retry_after", 1.0))
                log.warning("Discord のレート制限: %.1f 秒待ちます", retry_after)
                time.sleep(retry_after + 0.5)
                continue
            if res.status_code >= 500:
                time.sleep(2**attempt)
                continue
            if not res.is_success:
                raise DiscordError(f"{method} {path} → HTTP {res.status_code}: {res.text[:300]}", res.status_code)
            return res.json() if res.content else {}
        raise DiscordError(f"{method} {path}: {MAX_RETRIES} 回試して失敗しました")


# --------------------------------------------------------------------------
def _payload(*, content: str | None = None, embeds: list[dict] | None = None) -> dict:
    p: dict = {"allowed_mentions": {"parse": []}}  # 本文中の @everyone 等で通知を飛ばさない
    if content:
        p["content"] = content
    if embeds:
        p["embeds"] = [{k: v for k, v in e.items() if v is not None} for e in embeds]
    return p


def _bytes(s: str) -> int:
    return len(s.encode("utf-8"))


def _embeds_bytes(embeds: list[dict]) -> int:
    """埋め込み内の文字列（タイトル・本文・フッター・URL など）の合計バイト数（安全側に多めに数える）。"""

    def walk(v) -> int:
        if isinstance(v, str):
            return _bytes(v)
        if isinstance(v, dict):
            return sum(walk(x) for x in v.values())
        if isinstance(v, list):
            return sum(walk(x) for x in v)
        return 0

    return walk(embeds)


def _fits(s: str, max_chars: int, max_bytes: int | None) -> bool:
    return len(s) <= max_chars and (max_bytes is None or _bytes(s) <= max_bytes)


def _truncate(s: str, limit: int, max_bytes: int | None = None) -> str:
    """文字数（とバイト数）の上限に収まるよう末尾を「…」にして切る。"""
    if _fits(s, limit, max_bytes):
        return s
    cut = min(len(s), limit - 1)
    while cut > 0 and not _fits(s[:cut] + "…", limit, max_bytes):
        cut -= max(1, cut // 20)
    return s[:cut] + "…"


def _split_text(text: str, max_chars: int, max_bytes: int, first_max_bytes: int | None = None) -> list[str]:
    """段落（空行）→ 行 → 文字の順で区切り、各チャンクを文字数・バイト数の上限内にする（1つ目だけ first_max_bytes）。"""
    chunks: list[str] = []
    buf = ""

    def fits(s: str) -> bool:
        limit_b = first_max_bytes if (first_max_bytes is not None and not chunks) else max_bytes
        return _fits(s.strip(), max_chars, limit_b)

    def largest_prefix(s: str) -> int:
        """上限に収まる最長の先頭部分の長さ（できれば改行の位置で切る）。"""
        lo, hi = 1, len(s)
        while lo < hi:  # 収まる最大の文字数を二分探索
            mid = (lo + hi + 1) // 2
            if fits(s[:mid]):
                lo = mid
            else:
                hi = mid - 1
        nl = s.rfind("\n", 0, lo)
        return nl if nl > lo // 2 else lo

    for para in re.split(r"(\n\n)", text):
        if fits(buf + para):
            buf += para
            continue
        if buf.strip():
            chunks.append(buf.strip())
        buf = ""
        while not fits(para):  # 1段落が長すぎる場合は行単位、それでもだめなら文字単位で切る
            cut = largest_prefix(para)
            chunks.append(para[:cut].strip())
            para = para[cut:]
        buf = para
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def _diff_excerpt(diff: str) -> str:
    """unified diff から追加・削除行だけを抜き出す（ヘッダ行は除く）。"""
    out: list[str] = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith(("+", "-")) and line[1:].strip():
            out.append(line.replace("```", "'''"))
    text = "\n".join(out)
    if not _fits(text, DIFF_EXCERPT_MAX, DIFF_EXCERPT_BYTES):
        text = _truncate(text, DIFF_EXCERPT_MAX - 20, DIFF_EXCERPT_BYTES - 60).rsplit("\n", 1)[0] + "\n…（以下省略）"
    return text

