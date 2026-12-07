"""全体のオーケストレーション。

    python -m src.main             # 検知 → 通知 → 版保存・状態保存
    python -m src.main --dry-run   # 検知して表示するだけ（data/ には何も書かない）
    python -m src.main --data-dir tmp/data   # 別の data ディレクトリで試す

初回（data/notified.json が無い、または未初期化のカテゴリがある）は全ページを読み、
通知せずに既読登録と初版の保存だけを行う。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .archive import Archive
from .scraper import SiteClient
from .state import State
from .tracker import KNOWN_ISSUES, ARTICLE_CATEGORIES, Change, apply_change, collect

log = logging.getLogger("main")

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class ConsoleNotifier:
    """Step 3 で DiscordNotifier に差し替えるまでの仮の通知先（標準出力）。"""

    def send(self, change: Change) -> None:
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


def run(data_dir: Path, dry_run: bool) -> int:
    state = State.load(data_dir / "notified.json")
    archive = Archive(data_dir / "archive")
    notifier = ConsoleNotifier()

    with SiteClient() as client:
        result = collect(client, state, archive)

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
            notifier.send(ch)
        except Exception:
            log.exception("通知に失敗: %s", ch.state_key)
            notify_errors += 1
            continue  # 状態に反映しない → 次回もう一度通知する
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
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # リクエスト毎のログは抑える
    return run(args.data_dir, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
