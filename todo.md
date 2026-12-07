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

### Step 5. LLM 解析（`src/analyzer.py`）
- [ ] event / notice(キャンペーン) 記事を対象に「期間・参加条件・報酬・注意事項」を構造化抽出（JSON出力）
- [ ] プロンプト設計と数記事での精度検証
- [ ] 解析結果を Embed の fields として通知に追加
- [ ] 解析結果のキャッシュ（同一記事を再解析しない）

## Phase 2（一般公開・マルチサーバー対応）
- [ ] `data/servers.json`（guild_id / channel_id / is_premium / 購読カテゴリ）設計
- [ ] 「1回取得・1回解析 → 全サーバーへ配信」の配信層分離
- [ ] スラッシュコマンド（`/setup` `/channel` など）→ 常駐プロセスが必要なため VPS 等へ移行検討
- [ ] 状態管理を Supabase 等のDBへ移行
- [ ] Discord App Subscriptions による有料プラン判定
