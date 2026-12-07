"""全体のオーケストレーション。

    python -m src.main             # 検知 → 通知 → 版保存・状態保存
    python -m src.main --dry-run   # 検知して表示するだけ（data/ には何も書かない）
    python -m src.main --console   # Discord に送らず標準出力に表示（状態は保存する）
    python -m src.main --data-dir tmp/data   # 別の data ディレクトリで試す

初回（data/notified.json が無い、または未初期化のカテゴリがある）は全ページを読み、
通知せずに既読登録と初版の保存だけを行う。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .archive import Archive
from .notifier import DiscordNotifier
from .scraper import SiteClient
from .state import State
from .tracker import KNOWN_ISSUES, ARTICLE_CATEGORIES, Change, apply_change, collect

log = logging.getLogger("main")

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class ConsoleNotifier:
    """標準出力への通知（--console 指定時、または Discord の設定が無いとき）。"""

    channel_id = "console"

    def close(self) -> None:
        pass

    def send(self, change: Change) -> str | None:
        label = "🆕 新着" if change.kind == "new" else "🔄 更新"
        print(f"\n{label} [{change.category}] {change.title}")
        print(f"  {change.url}  (v{change.snapshot.version:03d})")
        if change.previous_title and change.previous_title != change.title:
            print(f"  変更前: {change.previous_title}")
        if change.snapshot.diff:
            diff_lines = change.snapshot.diff.splitlines()
            for line in diff_lines[:30]:
                print(f"  | {line}")
            if len(diff_lines) > 30:
                print(f"  | …（残り {len(diff_lines) - 30} 行）")
        return None


def make_notifier(console: bool, dry_run: bool):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    channel_id = os.environ.get("DISCORD_CHANNEL_ID", "").strip()
    if console or dry_run:
        return ConsoleNotifier()
    if not token or not channel_id:
        raise SystemExit("DISCORD_BOT_TOKEN / DISCORD_CHANNEL_ID が未設定です（表示だけなら --console）")
    return DiscordNotifier(token, channel_id)


def run(data_dir: Path, dry_run: bool, console: bool = False) -> int:
    state = State.load(data_dir / "notified.json")
    archive = Archive(data_dir / "archive")
    # 通知先の設定ミスは巡回前に気付けるよう、先に接続確認する
    notifier = make_notifier(console, dry_run)
    try:
        with SiteClient() as client:
            result = collect(client, state, archive)
        return _deliver(state, archive, notifier, result, dry_run)
    finally:
        notifier.close()


def _deliver(state: State, archive: Archive, notifier, result, dry_run: bool) -> int:

    failed_categories = {e.split(":", 1)[0] for e in result.errors}

    # 初回登録（通知しない）
    if result.seeded:
        log.info("初回登録: %d 件（通知はしません）", len(result.seeded))
    if not dry_run:
        for ch in result.seeded:
            apply_change(state, archive, ch)

    # 通知
    notify_errors = 0
    for ch in result.changes:
        try:
            thread_id = notifier.send(ch)
        except Exception:
            log.exception("通知に失敗: %s", ch.state_key)
            notify_errors += 1
            continue  # 状態に反映しない → 次回もう一度通知する
        if thread_id:
            ch.state_record.setdefault("threads", {})[notifier.channel_id] = thread_id
        if not dry_run:
            apply_change(state, archive, ch)

    if not dry_run:
        # 一覧の取得に成功したカテゴリだけを初期化済みにする
        for category in (*ARTICLE_CATEGORIES, KNOWN_ISSUES):
            if category not in failed_categories:
                state.mark_initialized(category)
        state.save()

    log.info(
        "完了: 通知 %d 件 / 初回登録 %d 件 / エラー %d 件%s",
        len(result.changes) - notify_errors,
        len(result.seeded),
        len(result.errors) + notify_errors,
        "（dry-run: 保存なし）" if dry_run else "",
    )
    for e in result.errors:
        log.error("  %s", e)
    return 1 if (result.errors or notify_errors) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="マビノギモバイル ニュース通知")
    parser.add_argument("--dry-run", action="store_true", help="表示のみで data/ に書き込まない")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--console", action="store_true", help="Discord に送らず標準出力に表示（状態は保存する）")
    args = parser.parse_args(argv)
    load_dotenv()  # ローカルでは .env、GitHub Actions では環境変数（Secrets）から読む

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # リクエスト毎のログは抑える
    return run(args.data_dir, args.dry_run, args.console)


if __name__ == "__main__":
    sys.exit(main())
