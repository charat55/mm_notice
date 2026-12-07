# TODO

## Phase 1（初期検証・MVP / プライベートサーバー）

### Step 0. 環境準備
- [x] `todo.md` / `outcome.md` 作成
- [x] `.env.example` / `.gitignore` 作成
- [x] 公式サイト構造調査（→ `outcome.md` 参照）
- [x] `git init`（main ブランチ）
- [x] GitHub リポジトリ作成と初回コミット・push（`charat55/mm_notice`、公開リポジトリ）
- [x] `requirements.txt`（httpx / beautifulsoup4 / lxml / openai / python-dotenv）と `.venv` 作成

### Step 1. スクレイピング単体（`src/scraper.py`）✅ 完了
- [x] 一覧取得: `notice` / `event` / `update` の1ページ目から記事ID・タイトル・タグ・日付・サムネを抽出
- [x] 詳細取得: `/news/{category}/{id}` から本文テキスト・本文画像URL・公開日時を抽出
  - [x] 共通ヘッダー/フッター画像（`header.png` / `footer.png`）を除外
  - [x] 本文HTML → Discord向けプレーンテキスト（見出し・改行・リンクの整形）
- [x] `knownissues` 取得: 記事IDが無いため「カテゴリ＋改善内容」のハッシュをキーにし、ステータス／最終更新日の変化も検知
- [x] リクエスト間ウェイト（1〜2秒）と User-Agent 設定、タイムアウト・リトライ
- [x] CLI で実行して結果をJSON出力し、目視確認

- [ ] （任意）保存済みHTMLを使ったパーサーの単体テスト（pytest）

### Step 2. 状態管理・更新検知・版保存 ✅ 完了
- [x] 通知済みID（カテゴリ別）を保存・読み込み（`src/state.py` → `data/notified.json`）
- [x] 初回実行時は全ページを読み、通知せず既読登録のみ（本番 `data/` に登録済み: 120件）
- [x] 1ページ目が全件未読なら追加ページも読む安全策
- [x] knownissues は並びが日付順でないため毎回全ページ巡回に変更
- [x] 記事の書き換え（タイトル変化）を「更新」として再通知
- [x] 書き換え前後の版と差分を `data/archive/` に保存（`src/archive.py`）
- [x] `src/main.py`（`--dry-run` / `--data-dir`）と仮の ConsoleNotifier

### Step 3. Discord 通知（`src/notifier.py`）✅ 完了
- [x] 毎回1ページ目の全記事の本文も比べる（本番データで誤検知0件、1回 約1分40秒）
- [x] DiscordNotifier（REST API 直叩き）。フォーラムなら新着は新規投稿＋タグ、更新は同じスレッドへ差分を返信
- [x] スレッドIDを state（`threads: {チャンネルID: スレッドID}`）に保存
- [x] 本文の分割（3800字ごと）、画像ギャラリー（4枚まで）、残りの画像は続きのメッセージ
- [x] レート制限（429 / `retry_after`）と 5xx の再試行、メンション無効化
- [x] 保存済み67記事で投稿内容を組み立て、Discord の上限内に収まることを確認（送信はしていない）
- [x] `.env` のトークン差し替え・Bot のテストサーバー参加（フォーラム `mm_notice`、タグ必須、タグ4種）
- [x] 実送信テスト（`data/` のコピーで、新着2件・更新1件・不具合1件の投稿と、既存スレッドへの差分返信2件）
- [ ] フォーラムの権限を everyone から外し、MM_NOTICE（またはそのロール）だけに付け直す（ユーザー作業）
- [ ] テスト投稿6件の後片付け（残すか削除するか）

### Step 4. GitHub Actions ✅ ほぼ完了（新着が出たときの実動作確認待ち）
- [x] main: 取得 → 新着判定 → 通知 → 状態保存（解析は Step 5 で追加）
- [x] `.github/workflows/notify.yml`（15分ごとの cron と手動実行）
- [x] `data/` を Actions からコミットして戻す（`contents: write`、`concurrency` で1本ずつ、push 前に pull --rebase）
- [x] Secrets 登録（`DISCORD_BOT_TOKEN` / `DISCORD_CHANNEL_ID`）
- [x] 手動実行で初回動作確認（1分57秒、エラー0、変化なしのため投稿とコミットは無し）
- [ ] 新着が出たときに、Actions からの投稿・`data/` のコミット・二重投稿が無いことを確認
- [ ] Step 5 の前に `OPENAI_API_KEY` を Secrets に登録

### Step 5. LLM 解析（`src/analyzer.py`）✅ 実装済み
- [x] 抽出スキーマ（対象かどうか / 要約 / 期間 / やること→報酬→期限 / 注意点）と Structured Outputs
- [x] 7記事で精度確認（gpt-5.4-mini を採用。nano は報酬の混在や固有名詞の誤記があった）
- [x] 投稿の先頭に「📌 要点（AI抽出）」の埋め込みを付ける。更新の返信には差分の下に最新の要点を付ける
- [x] 結果を `vNNN_*.analysis.json` として版と一緒に保存
- [x] 抽出に失敗しても通知は止めない。`OPENAI_API_KEY` が無ければ抽出なしで動く
- [x] Discord の実際のサイズ上限（約10,140バイト/メッセージ）を実測し、文字数とバイト数の両方で予算を管理するよう修正
- [ ] **`OPENAI_API_KEY` を GitHub Secrets に登録**（ユーザー作業）
- [ ] テスト投稿「[上限テスト・削除予定]」をフォーラムから手動で削除（Bot に削除権限が無いため）（ユーザー作業）
- [x] ルールによる除外（`EXCLUDE_KEYWORDS`、まずは「禁止」のみ。タイトルと本文の両方で判定）を LLM 判定と併用
- [ ] 運用しながら抽出の精度を見て、プロンプトを調整する（`PROMPT_VERSION` を上げる）。ログの「要約の対象外（語句…）」で、要約が付くべき記事を誤って外していないか確認する
- [ ] OpenAI の利用料金を数週間見て、月額の目安を出す

### Step 6. サーバーイベント（Discord Scheduled Events）✅ 実装済み
- [x] 重複投稿の対策（失敗と返っても作られていた投稿を探して続きを送る）
- [x] 既存67記事への一括抽出（`python -m src.backfill`、失敗0件）とバナー画像URLの記録
- [x] 「現在有効なイベント一覧」を毎回作り直して `data/events.json` に書き出す（現在18件）
- [x] サーバーイベントへの同期（作成・内容更新・開催中へ切替・終了/削除）。記録は `data/discord_events.json`
- [x] テストサーバーに18件作成し、2回目で変化なし（二重作成なし）を確認
- [ ] ショップ系（ラッキーボックス・パック・冒険者パス）もサーバーイベントに載せ続けるか決める（現在は載せている。`EVENT_CATEGORIES` やタグで絞れる）
- [ ] 終了日時を迎えたときに、Discord 側で自動で終わるか、Bot が終了させるかを実際に見届ける（最初は 2026-12-09 05:59 の「閃光の主」「冒険者ギルドの補給商店」）
- [ ] 新着記事のサーバーイベントの「場所」が、フォーラム投稿へのリンクになることを確認する（既存記事は投稿が無いので公式記事へのリンク）

## Phase 2（一般公開・マルチサーバー対応）
- [ ] `data/servers.json`（guild_id / フォーラムID / is_premium / サーバーイベントの有無 / 購読カテゴリ）設計。今は環境変数の1サーバーだけ。`DiscordNotifier` と `sync_scheduled_events` をサーバーごとに回す形にする
- [ ] 「1回取得・1回解析 → 全サーバーへ配信」の配信層分離
- [ ] スラッシュコマンド（`/setup` `/channel` など）→ 常駐プロセスが必要なため VPS 等へ移行検討
- [ ] 状態管理を Supabase 等のDBへ移行
- [ ] Discord App Subscriptions による有料プラン判定
