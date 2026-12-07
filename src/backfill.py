"""既存記事への一括抽出（一度だけ実行する保守用コマンド）。

初回登録した記事は LLM の抽出を通していないので、最新の版に抽出結果（.analysis.json）を付ける。
あわせて、event 一覧のバナー画像の URL を state に記録する（サーバーイベントのカバー画像用）。
抽出結果が既にある版は飛ばすので、途中で止まっても再実行すれば続きから進む。

    python -m src.backfill            # 実行（Actions と data/ がぶつからないよう、先に git pull すること）
    python -m src.backfill --dry-run  # 対象の件数だけ表示
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import analyzer as analyzer_mod
from .archive import Archive
from .scraper import SiteClient, fetch_list
from .state import State

log = logging.getLogger("backfill")
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="既存記事への一括抽出")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2", "openai"):
        logging.getLogger(name).setLevel(logging.WARNING)
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    state = State.load(args.data_dir / "notified.json")
    archive = Archive(args.data_dir / "archive")

    # 1) event 一覧のバナー画像
    with SiteClient() as client:
        items = fetch_list(client, "event", max_pages=None)
    thumbs = 0
    for item in items:
        rec = state.articles.get(State.article_key("event", item.article_id))
        if rec is not None and item.thumbnail_url and rec.get("thumbnail") != item.thumbnail_url:
            rec["thumbnail"] = item.thumbnail_url
            thumbs += 1
    log.info("バナー画像の URL を記録: %d 件", thumbs)

    # 2) 抽出結果が無い記事
    targets: list[tuple[str, Path]] = []
    for key in sorted(state.articles):
        category, _, article_id = key.partition(":")
        md = archive.latest_markdown(category, article_id)
        if md is not None and not md.with_name(md.stem + ".analysis.json").exists():
            targets.append((key, md))
    log.info("抽出の対象: %d 件", len(targets))

    if args.dry_run:
        return 0

    analyzer = analyzer_mod.from_env()
    if analyzer is None:
        raise SystemExit("OPENAI_API_KEY が未設定です")

    failed = 0
    for n, (key, md) in enumerate(targets, 1):
        meta, body = analyzer_mod.load_markdown(md)
        word = analyzer_mod.excluded_keyword(meta["title"], body)
        try:
            if word:
                analysis = analyzer_mod.skipped_result(f"keyword:{word}")
            else:
                analysis = analyzer.analyze(
                    meta["title"], meta.get("category", ""), meta.get("tag", ""), meta.get("published_at"), body
                )
        except Exception as e:
            log.warning("[%d/%d] %s の抽出に失敗: %s", n, len(targets), key, e)
            failed += 1
            continue
        archive.save_analysis(md, analysis)
        r = analysis["result"]
        mark = "除外" if word else ("○" if r.get("actionable") else "－")
        log.info("[%d/%d] %s %s 期間: %s 〜 %s  %s", n, len(targets), mark, key,
                 r.get("period_start"), r.get("period_end"), meta["title"][:40])

    state.save()
    log.info("完了: 抽出 %d 件 / 失敗 %d 件", len(targets) - failed, failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
