"""LLM による「期限・やること・報酬」の抽出（有料プラン向け機能の検証）。

記事本文から、プレイヤーが行動すると何かを得られる情報（イベント、キャンペーン、
メンテナンスのお詫び配布、期間限定販売など）を構造化して取り出す。

- 取得・通知とは独立しており、失敗しても通知自体は止めない（main 側で握りつぶす）
- 結果は版ごとに data/archive/.../vNNN_*.analysis.json として保存し、同じ版を再解析しない

単体実行（精度確認用。Discord には送らない）:
    python -m src.analyzer data/archive/event/3595859
    python -m src.analyzer data/archive/event/3595859 data/archive/notice/3586353 --model gpt-5.4-nano
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import unicodedata
from pathlib import Path

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

DEFAULT_MODEL = "gpt-5.4-mini"

# タイトルか本文にこの語句を含む記事は、LLM に送らず要約対象外にする（ルールによる除外）。
# 注意喚起・規約系の記事を確実に外すため。LLM 側の actionable 判定と併用する。
# 「禁止」は 2026-12-07 時点の全67記事のうち、注意喚起の記事1件の本文にしか出てこない。
# ただし、シリアルコード配布などの記事で「譲渡・転売は禁止」と書かれると、その記事の要約も外れる点に注意。
EXCLUDE_KEYWORDS: tuple[str, ...] = ("禁止",)
MAX_INPUT_CHARS = 15000  # これを超える本文は末尾を切る（大型アップデート記事など）
PROMPT_VERSION = 1  # プロンプトを変えたら上げる（保存済みの解析結果を作り直す目安）


# --------------------------------------------------------------------------
# 出力スキーマ
# --------------------------------------------------------------------------
class Action(BaseModel):
    requirement: str = Field(description="プレイヤーがやること・条件（例: ホワイトサキュバスのレイドを10回クリア）")
    reward: str | None = Field(description="もらえるもの。記事に無ければ null")
    deadline: str | None = Field(description="この行動の期限（例: 2026-12-16 05:59）。記事に無ければ null")


class Extraction(BaseModel):
    actionable: bool = Field(
        description="プレイヤーが行動すると何かを得られる、または期限内に行動が必要な情報を含むなら true"
    )
    summary: str = Field(description="記事の要点を1〜2文で（60字程度まで）")
    period_start: str | None = Field(description="開催・販売・配布期間の開始（例: 2026-12-07 06:00）。無ければ null")
    period_end: str | None = Field(description="開催・販売・配布期間の終了（例: 2027-01-13 05:59）。無ければ null")
    actions: list[Action] = Field(description="やること → もらえるもの の一覧（重要なものから最大5件）")
    cautions: list[str] = Field(description="見落とすと損をする注意事項（最大3件、各40字程度まで）")


SYSTEM_PROMPT = """\
あなたはスマートフォンゲーム「マビノギモバイル」の公式お知らせを読み、プレイヤー向けの要点をまとめる編集者です。
記事本文から「いつまでに・何をすると・何がもらえるか」を抜き出してください。

ルール:
- 記事に書かれていることだけを使う。推測で補ったり、一般的なゲーム知識で埋めたりしない。分からない項目は null か空の配列にする。
- 日時は「YYYY-MM-DD HH:MM」に揃える。年が書かれていない場合は記事の公開日時から判断する。「メンテナンス後」のように時刻が無いものは、そのままの表現で書いてよい。
- actions は、プレイヤーが実際に行う行動を具体的に書く（「イベントに参加」ではなく「レイドを〇回クリア」など）。報酬はアイテム名と個数を記事の表記のまま書く。
- 報酬が段階的なときは、主なものをまとめて書く（全段階を列挙しない）。
- cautions には、受け取り忘れ・期限切れ・サーバー/キャラクター単位の制限など、知らないと損をする点だけを書く。定型の「予告なく変更する場合があります」などは入れない。
- 不具合の注意喚起、規約、結果発表など、プレイヤーが行動して何かを得る情報が無い記事は actionable を false にし、summary だけ書く。
- メンテナンスのお詫び・お礼配布で受取期限があるもの、期間限定の販売・割引も actionable として扱う。
- 出力はすべて日本語。
"""


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
class Analyzer:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        from openai import OpenAI  # 解析を使わない実行では読み込まない

        self.model = model
        self._client = OpenAI(api_key=api_key, timeout=90, max_retries=2)

    def analyze(self, title: str, category: str, tag: str, published_at: str | None, body_text: str) -> dict:
        """解析して保存用の dict（結果＋メタ情報）を返す。"""
        body = body_text if len(body_text) <= MAX_INPUT_CHARS else body_text[:MAX_INPUT_CHARS] + "\n…（以下省略）"
        user = (
            f"タイトル: {title}\n"
            f"カテゴリ: {category} / {tag}\n"
            f"公開日時: {published_at or '不明'}\n"
            f"---\n{body}"
        )
        started = time.monotonic()
        resp = self._client.responses.parse(
            model=self.model,
            instructions=SYSTEM_PROMPT,
            input=user,
            text_format=Extraction,
            reasoning={"effort": "low"},
        )
        parsed: Extraction | None = resp.output_parsed
        if parsed is None:
            raise RuntimeError("LLM の出力を解釈できませんでした")
        usage = getattr(resp, "usage", None)
        return {
            "model": self.model,
            "prompt_version": PROMPT_VERSION,
            "elapsed_sec": round(time.monotonic() - started, 1),
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "result": _normalize(parsed.model_dump()),
        }


def _normalize(value):
    """半角カナ等を全角に揃える（LLM が「ﾒﾝﾃﾅﾝｽ」のように出すことがあるため）。"""
    if isinstance(value, str):
        return unicodedata.normalize("NFKC", value)
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    return value


def excluded_keyword(title: str, body_text: str) -> str | None:
    """除外語句を含んでいれば、その語句を返す。"""
    for word in EXCLUDE_KEYWORDS:
        if word in title or word in body_text:
            return word
    return None


def skipped_result(reason: str) -> dict:
    """ルールで除外したときの記録（.analysis.json に残し、表示はしない）。"""
    return {
        "model": None,
        "prompt_version": PROMPT_VERSION,
        "skipped_reason": reason,
        "result": {"actionable": False, "summary": "", "period_start": None, "period_end": None, "actions": [], "cautions": []},
    }


def from_env() -> Analyzer | None:
    """OPENAI_API_KEY があれば Analyzer を作る。無ければ None（解析なしで通知だけ行う）。"""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        return None
    return Analyzer(key, os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_MODEL)


# --------------------------------------------------------------------------
# 表示用の整形（Discord・コンソール共通）
# --------------------------------------------------------------------------
def format_extraction(result: dict) -> str | None:
    """解析結果を Discord 向けのテキストにする。行動できる情報が無ければ None。"""
    if not result.get("actionable"):
        return None
    lines: list[str] = []
    if result.get("summary"):
        lines.append(result["summary"])
    start, end = result.get("period_start"), result.get("period_end")
    if start or end:
        lines.append(f"\n⏰ **期間**: {start or '?'} 〜 {end or '?'}")
    actions = result.get("actions") or []
    if actions:
        lines.append("\n🎯 **やること → もらえるもの**")
        for a in actions[:5]:
            line = f"・{a['requirement']}"
            if a.get("reward"):
                line += f" → **{a['reward']}**"
            if a.get("deadline"):
                line += f"（〆 {a['deadline']}）"
            lines.append(line)
    cautions = result.get("cautions") or []
    if cautions:
        lines.append("\n⚠️ **注意**")
        lines.extend(f"・{c}" for c in cautions[:3])
    return "\n".join(lines).strip() or None


# --------------------------------------------------------------------------
# CLI（保存済みの版で精度を確認する）
# --------------------------------------------------------------------------
def load_markdown(md_path: Path) -> tuple[dict, str]:
    """保存済みの版（.md）からメタ情報と本文を読む。"""
    text = md_path.read_text(encoding="utf-8")
    head, _, body = text.partition("\n---\n")
    meta = {"title": head.splitlines()[0].lstrip("# ").strip()}
    for line in head.splitlines():
        if line.startswith("- カテゴリ: "):
            cat, _, tag = line[len("- カテゴリ: "):].partition(" / ")
            meta["category"], meta["tag"] = cat, tag
        elif line.startswith("- 公開日時: "):
            meta["published_at"] = line[len("- 公開日時: "):]
    return meta, body.strip()


def _main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description="保存済み記事の LLM 抽出テスト")
    parser.add_argument("dirs", nargs="+", type=Path, help="data/archive/{category}/{id}")
    parser.add_argument("--model", default=None)
    parser.add_argument("--json", action="store_true", help="生の JSON も表示")
    args = parser.parse_args(argv)
    load_dotenv()
    if args.model:
        os.environ["OPENAI_MODEL"] = args.model
    analyzer = from_env()
    if analyzer is None:
        raise SystemExit("OPENAI_API_KEY が未設定です")

    for d in args.dirs:
        mds = sorted(d.glob("v*_*.md"))
        if not mds:
            raise SystemExit(f"{d} に版がありません")
        meta, body = load_markdown(mds[-1])
        out = analyzer.analyze(meta["title"], meta.get("category", ""), meta.get("tag", ""), meta.get("published_at"), body)
        print(f"\n===== {meta['title']}  [{d.parent.name}/{d.name}] 本文{len(body)}字")
        print(f"({out['model']} / {out['elapsed_sec']}秒 / 入力{out['input_tokens']}・出力{out['output_tokens']}トークン)")
        print(format_extraction(out["result"]) or f"（行動できる情報なし）{out['result']['summary']}")
        if args.json:
            print(json.dumps(out["result"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(_main())
