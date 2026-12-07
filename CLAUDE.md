# Project Overview
マビノギモバイル公式サイトのニュースを定期巡回し、新着記事をDiscordへ自動通知するBot。
初期はプライベートサーバーで検証し、将来的には「基本通知（無料）＋ LLMによるお役立ち情報抽出（有料プラン）」として複数サーバーへ一般公開することを目指す。

## Goals & Architecture Strategy
詳細な要件・サイト構造メモは `やりたいこと.md` を参照すること。

- **Phase 1（初期検証・MVP）**:
  - 実行基盤: GitHub Actions（定期cron実行）＋ リポジトリ内JSONで状態管理
  - 配信方式: Discord Bot Token を使用（※将来の一般公開を見据え、WebhookではなくBotとして送信する）
  - 機能: 4カテゴリのスクレイピング、新着記事の本文・画像通知、およびLLMによる「期限・要件・報酬」の要約抽出をプライベートサーバーで検証する。
- **Phase 2（一般公開・マルチサーバー対応）**:
  - 複数サーバーの通知先チャンネルとプラン状態（無料 / 有料）を管理できる設計にする。
  - スクレイピングとLLM解析は1回の実行につき1度だけ行い、生成したデータを各サーバーのプランに応じて配信する（APIコスト最適化）。
  - 必要に応じて実行基盤を VPS / クラウドDB（Supabase等）へ移行し、Discord内の課金機能（App Subscriptions）や設定コマンドを実装する。

## Tech Stack（推奨構成）
- **Language**: Python 3.11+（`discord.py` + `playwright` + `google-genai` / `openai`）または TypeScript (Node.js)
- **Scraping**: Playwright（動的描画・API取得に対応）
- **Discord SDK**: discord.py または discord.js（REST API経由での単発送信・将来的なスラッシュコマンド対応）
- **LLM API**: Gemini API（Flash系など低コスト・高速モデル推奨）または OpenAI API

## Target Site Structure
ベースURL: `https://mabinogimobile.nexon.co.jp`
1. `notice`（お知らせ）: `?headline=お知らせ` / `キャンペーン` / `メンテナンス情報`
2. `event`（イベント）: `?headline=実施中` / `終了`
3. `update`（アップデート）: `?headline=アップデート` / `ショップ`
4. `knownissues`（不具合対応状況）: `?tab=knownIssuesDetails`

## Directory Structure
- `src/`
  - `scraper.py` (または `.ts`) : 公式サイトからの記事・画像取得
  - `analyzer.py` : LLMを用いたイベント期限・要件・報酬の抽出（有料機能向け）
  - `notifier.py` : Discord Bot によるチャンネルへのメッセージ送信
  - `main.py` : 全体のオーケストレーション
- `data/`
  - `notified.json` : 通知済み記事IDの管理
  - `servers.json` : 配信先サーバー・チャンネル・プラン（`is_premium`）の設定（※Phase 2でDBへ移行想定）
- `.github/workflows/` : GitHub Actions ワークフロー
- `やりたいこと.md` / `todo.md` / `outcome.md` : ドキュメント・引き継ぎファイル

## Session Handover Rules（引き継ぎルール）

### 1. セッション開始時（`/clear` 実行後）
新しいセッションを開始したら、まず以下のファイルを読み込み、現在の開発状況を把握してから作業に入ること。
- `todo.md`
- `outcome.md`
- 必要に応じて `やりたいこと.md`

### 2. 引き継ぎファイル更新時（ユーザーから更新指示があった時）
ユーザーから「引き継ぎ更新」「ドキュメント更新」「clear準備」などの指示があったら、以下のルールで2つのファイルを最新化すること。

- **`todo.md` の更新内容**:
  - 完了したタスクにチェック（`[x]`）を入れる、または `outcome.md` に移動して削除する
  - 次にやるべき具体的なタスクを Phase 1 / Phase 2 に分けて優先度順に整理する
- **`outcome.md` の更新内容**:
  - **完了した作業**: 実装した機能や調査結果の要約
  - **変更したファイル**: 作成・編集したファイルパスの一覧
  - **設計判断・メモ（重要）**: サイトのデータ取得方法、LLMプロンプトの工夫、将来のマルチサーバー化・DB移行に向けた設計上の注意点

## Development Guidelines
- **関心の分離**: 「データ取得」「LLM解析」「Discord配信」を密結合にせず、モジュールを分けて実装すること。
- **機密情報管理**: `DISCORD_BOT_TOKEN` や `LLM_API_KEY` は `.env` および GitHub Secrets で管理すること。
- **負荷軽減・重複防止**: 公式サイトへの連続アクセス時はウェイトを入れ、既読記事はスキップすること。

