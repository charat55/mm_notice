# OUTCOME（引き継ぎ記録）

## 完了した作業
- 2026-12-07: プロジェクト初期化（ドキュメント・環境変数テンプレート・.gitignore）
- 2026-12-07: 公式サイト構造調査（curl で一覧4種・詳細2件・knownissues の2タブを取得して確認）
- 2026-12-07: CLAUDE.md のベースURLを `https://mabinogimobile.nexon.co.jp` に修正、`git init`（main）
- 2026-12-07: **Step 1 スクレイパー実装・動作確認完了**（`src/scraper.py`）
  - 実サイトで notice 20件 / event 20件 / update 19件 / knownissues 20件を取得し、各カテゴリ1件の詳細（本文・画像・公開日時）も取得できた
  - 実行: `.venv/Scripts/python -m src.scraper --details 1 --out tmp/scrape.json`
- 2026-12-07: 一覧の2ページ目を確認（新しい順・重複なし）→ 記事は1ページ目巡回で十分と確定
- 2026-12-07: **Step 2 完了**（既読管理・更新検知・版保存）
  - 本番 `data/` に初回登録済み: notice 21 / event 27 / update 19 / knownissues 53（計120件、エラー0）。その後の再実行で 0件（変化なし）を確認
  - `data/` のコピーで書き換えを偽装し、記事と knownissues（1ページ目・2ページ目の項目）の更新検知、v002 と .diff の生成、2回目に再通知されないことを確認
  - 実行: `.venv/Scripts/python -m src.main`（`--dry-run` で保存なし、`--data-dir` で別ディレクトリ）
- 2026-12-07: GitHub へ初回 push（`https://github.com/charat55/mm_notice`、main）。`.gitattributes` で改行を LF に統一
- 2026-12-07: **Step 3 完了**（Discord 通知）。毎回本文まで比べる方式に変更
  - テストサーバーのフォーラム `mm_notice`（type 15、タグ必須）に実際に送信。新着（notice・event）、【更新】の新規投稿、不具合対応状況の新着の4件が、正しいタグ付きで投稿された。既存スレッドへの差分返信（event・不具合対応状況）も成功
  - 画像19枚の記事は3メッセージ（ギャラリー4枚＋10枚＋5枚）に分かれて投稿された
  - Bot 導入時の注意: 招待URLを scope=bot と権限付きで作らないと、「成功」と表示されても参加していないことがある（今回実際に起きた）。確認は `GET /users/@me/guilds`
- 2026-12-07: **Step 4 実装**（`.github/workflows/notify.yml`）。Secrets 登録後に手動実行し、1分57秒・エラー0で完了した（変化なしのため投稿とコミットは無し）。Actions の IP からでも公式サイトを取得でき、Secrets で Discord にも接続できることを確認した
- 2026-12-07: **Step 5 実装**（LLM による抽出）。7記事で精度を確認したうえで通知に組み込み、テストサーバーで新着3件と更新の返信1件を実際に送って確認した
  - その過程で、Discord の埋め込みに**バイト数の上限**があることを実測して突き止め、notifier を直した（下の設計メモ参照）

## 変更したファイル
- `todo.md`（新規）
- `outcome.md`（新規）
- `.env.example`（新規）
- `.gitignore`（新規）
- `CLAUDE.md`（ベースURL修正）
- `requirements.txt`（新規）
- `src/__init__.py`（新規・空）
- `src/scraper.py`（新規。Step 2 で複数ページ取得 `max_pages` を追加）
- `src/state.py` / `src/archive.py` / `src/tracker.py` / `src/main.py`（新規）
- `data/notified.json` / `data/archive/`（初回登録の結果）
- `.gitattributes`（新規）/ `src/notifier.py`（新規）
- `.github/workflows/notify.yml`（新規）
- `src/analyzer.py`（新規）、`src/notifier.py` / `src/main.py` / `src/archive.py`（抽出の組み込み・バイト数での予算管理）、`.env.example`（`OPENAI_MODEL` を追記）

## 前提条件
- 目的: マビノギモバイル公式サイトのニュースを定期巡回し、新着を Discord へ通知する
- Phase 1: GitHub Actions（cron）＋リポジトリ内 JSON で状態管理、Bot Token で送信、プライベートサーバーで検証
- Phase 2: マルチサーバー・無料/有料プラン、必要に応じて VPS / Supabase へ移行
- 環境変数: `DISCORD_BOT_TOKEN` / `DISCORD_CHANNEL_ID`（**フォーラムチャンネルのID**）/ `OPENAI_API_KEY`
- Bot: MM_NOTICE（アプリID 1579307921999667273）。必要な権限は チャンネルを見る・メッセージ送信・スレッドでのメッセージ送信・埋め込みリンク（permissions=274877926400）
- ベースURL: `https://mabinogimobile.nexon.co.jp`

## 設計判断・メモ（重要）

### 技術スタック（採用）
- **Python 3.11+**（ローカルは 3.12.10）
- **httpx + BeautifulSoup4（lxml）** で取得・解析。調査の結果、全ページがサーバー側で描画済みの静的HTMLで、JSで後から読み込まれるデータは無い → **Playwright は不要**（ブラウザ導入が不要になり、Actions が速く安定する）。サイトがJS描画に変わった場合のみ Playwright を予備手段として使う。
- **Discord: REST API を直接呼び出す**（`POST https://discord.com/api/v10/channels/{id}/messages`、`Authorization: Bot <token>`）。discord.py は常時接続（Gateway）前提で単発バッチには重いため。Phase 2 でスラッシュコマンドを作る段階で discord.py を導入する。
- **LLM: OpenAI SDK**（`openai`）。低コストモデルで構造化出力（JSON）を使う。

### サイト構造（2026-12-07 時点）
- robots.txt は無し（エラーページが返る）。User-Agent はブラウザ風でも一般的なBot名でも 200 が返る。
- 一覧は1ページ20件。ページ送りは `?pageNo=2&blockStartNo=1&blockStartKey=...`（`a.c-pagination__next[href]` から次ページURLを取れる）。
  - 2026-12-07 に確認: notice・event とも**掲載日の新しい順**に並び、2ページ目は1ページ目より古い記事だけで重複も無い（notice 2ページ目は1件、event は7件）。→ 新着は必ず1ページ目の先頭に出るので、定期巡回は1ページ目だけで足りる。
  - 並びは掲載日順で、**記事ID順ではない**（event で 3564046 が 3571886 より前に並ぶ例あり）。新着判定は「ID が大きいか」ではなく「既読IDの集合に無いか」で行うこと。
  - 実装済み: 初回だけ全ページを読んで既読登録する。1ページ目が全件未読なら最大5ページまで追加で読む。
- `?headline=xxx` は絞り込み用。「全体」（パラメータ無し）にすべて含まれるので、巡回は**パラメータ無しの3一覧＋knownissues の計4リクエスト**で済む。カテゴリはタグ要素から取れる。

| ページ | 一覧の要素 | 取れる項目 |
|---|---|---|
| `/news/notice` | `.c-news-list` | `.c-news-list__head-tag`（お知らせ/キャンペーン/メンテナンス情報）、`a.c-news-list__head-title[href=/news/notice/{id}]`、`.c-news-list__date`（YYYY.MM.DD） |
| `/news/update` | `.c-news-list`（notice と同じ構造） | タグ: アップデート/ショップ |
| `/news/event` | `a.c-event-list[href=/news/event/{id}]` | `.c-event-list__thumb img`（バナー画像）、`.c-event-list__head-tag`（実施中/終了）、`.c-event-list__head-title`、`.c-event-list__date` |
| `/news/knownissues` | `.p-knownissues__list`（完了済みは `--done` クラスが付く） | `__list-tag`（カテゴリ）、`__list-report`（不具合内容）、`__list-answer-text`（回答）、`__list-status`（対応中/完了、`--1`/`--2`）、`__list-time`（最終更新日） |

- event ページ上部の `.l-news__card .swiper` 内の `.c-notice-card` はピックアップのカルーセル。**一覧と重複する**ので無視する。
- `knownissues?tab=knownIssuesDetails` はタブ無しと同じHTMLが返る（JSでの表示切替のみ）。1回の取得で足りる。
- **knownissues には記事IDが無い** → `カテゴリ + 不具合内容` のハッシュをキーにし、`ステータス + 最終更新日` が変わったら「更新」として通知する方針。

### 詳細ページ `/news/{category}/{id}`
- `.l-detail__header-category` / `h2.l-detail__header-title` / `.l-detail__header-date`（`YYYY.MM.DD HH:MM`、日本時間）
- 本文: `.l-detail__contents > div.notice`。中は `<p>` / `<h2 class="section-title">` / `<h3 class="middle-title">` / `<div class="notice-box">`（注意事項）/ `<strong>` などの素直なHTML。末尾に `<style>` があるので除去する。
- 画像: `https://dszw1qtcnsa5e.cloudfront.net/community/YYYYMMDD/{uuid}/xxx.png`。全記事共通の `header.png` / `footer.png` は除外する。
- og:image は全記事共通の汎用画像なので使えない → 本文1枚目のバナー画像（event は一覧のサムネ）を Embed のメイン画像にする。
- og:description も汎用文言なので使えない。

### 新着判定の注意
- 記事IDは数値で、新しいほど大きい傾向。ただし判定は「既読IDの集合に無いか」で行う（並び順に依存しない）。
- メンテナンス記事などはタイトルに「[完了]」「(11月25日13:00更新)」が付き、**IDは同じまま内容が更新される**。→ ユーザー判断で**再通知する**。

### scraper.py の設計
- 公開API: `SiteClient`（ウェイト1.5秒・最大3回リトライ・5xx/429のみ再試行）、`fetch_list(client, category)`、`fetch_detail(client, category, id)`、`fetch_known_issues(client)`。HTMLを受け取る `parse_*` 関数を分けてあるので、ネットに出ずにテストできる。
- データ: `ListItem` / `ArticleDetail` / `KnownIssue`（dataclass）。`ArticleDetail` は Discord 用の `body_text` と、LLM に渡す元の `body_html` の両方を持つ。
- **0件抽出は例外にする**（サイト構造が変わったときに「新着なし」と見分けがつかなくなるのを防ぐ）。main 側で捕まえて Discord かログで知らせる想定。
- 本文の整形ルール: h2 → `**■ 見出し**`、h3 → `**見出し**`、strong → `**…**`、li → `・…`（中身が ■※▼ 等で始まる場合は記号を重ねない）、表 → `セル | セル`、リンク → `[文字](URL)`、`display:none` の要素は除外。
  - Discord の Embed で見出し記法（`#`）が使えるかは不確かなため、太字で代用している。
- knownissues: `key = sha1(カテゴリ, 不具合内容)`、`state_hash = sha1(ステータス, 最終更新日, 回答)`。key が新しければ「新規」、state_hash が変われば「更新」として扱う予定。
- 本文の長さの実例: メンテナンス記事は約1,400字、イベント記事は約700字。Embed description の上限（4096字）に収まることが多いが、大型アップデート記事は超える可能性があるので Step 3 で分割処理を入れる。

### Step 2: 既読管理・更新検知・版保存の設計
- モジュール分担: `tracker.collect()` が変化の一覧（`Change`）を返し、`main` が通知して、成功したものだけ `apply_change()` で版保存と状態に反映する。
  - **通知に失敗したら版も状態も書かない** → 次回同じ差分で再通知できる。そのために archive は「prepare（計算のみ）→ commit（書き込み）」の二段階にしている。
- 更新の判定:
  - 記事は**一覧のタイトルが変わったら「更新」**とする。一覧だけで判定でき、毎回全記事の詳細を読まずに済む。公式は更新時にタイトルを書き換える運用なので、これで拾える。
  - タイトルを変えずに本文だけ直した場合は検知できない。必要になったら「直近N日の記事は数時間おきに詳細も読んで本文を比べる」処理を足す。
  - タグだけの変化（event の 実施中 → 終了）は通知せず、状態だけ書き換える。
  - knownissues は `state_hash`（ステータス＋最終更新日＋回答）が変わったら「更新」。**並びが日付順ではない**（1ページ目に完了 11/11 → 11/06 → 11/25 の順で並ぶ）ため、毎回全ページ（現在3ページ）を読む。
- 初期化はカテゴリ単位（`initialized` 配列）。一覧の取得に失敗したカテゴリは初期化済みにしない。初期化前のカテゴリが通常モードで動いて、過去記事を大量に通知するのを防ぐため。
- 版保存 `data/archive/{category}/{id}/`（knownissues は `knownissues/{key}/`）:
  - `vNNN_YYYYMMDD-HHMM.md`（メタ情報＋整形済み本文）、`.html`（元の本文HTML。knownissues には無い）、`.diff`（前の版との unified diff。v002 以降）
  - 差分を比べるときは「取得日時」の行を除く。内容が同じなら新しい版は作らない。
  - 容量は初回登録で約1MB（update が一番大きく約330KB）。月数十記事なら Git 管理で問題ない。大きくなったら HTML を gzip にするか、古い版を別ブランチへ逃がす。
- 状態ファイルは一時ファイルに書いてから置き換えるので、途中で落ちても JSON が壊れない。
- Phase 2 で DB へ移すときは、`State` と `Archive` を同じ操作を持つ実装に差し替える（例: Archive → Supabase Storage、State → テーブル）。

### Step 3: 本文の比較と Discord 通知の設計
- **本文の比較**: ユーザー判断で、1ページ目（最新20件×3カテゴリ）は毎回詳細も読み、保存済みの最新版（.md、取得日時の行は除く）と比べる。タイトルを変えない修正も拾える。本番データで誤検知0件を確認。1回の巡回は約66リクエスト・約1分40秒。
  - 既読なのに版が保存されていない記事は、通知せず初版だけ保存する（版保存を入れる前の記事への対策）。
- **通知先の扱い**: `DISCORD_CHANNEL_ID` はフォーラムチャンネルのID（ユーザーは「カテゴリーチャンネル」と呼んでいるが、タグ必須の設定ができるのはフォーラム）。起動時に `GET /channels/{id}` で種類とタグ一覧を取り、タグ名から ID を引く。種類 4（カテゴリ）なら分かりやすいエラーにする。テキストチャンネル（0/5）の場合は普通のメッセージで送る。
  - タグの対応: notice → お知らせ / update → アップデート / event → イベント / knownissues → 不具合対応状況（`TAG_NAMES`）
- **フォーラムでの投稿**:
  - 新着は `POST /channels/{forum}/threads`（name は100字まで、applied_tags、message）。
  - 更新はそのスレッドに返信する。内容は「🔄 内容が更新されました（vNNN）」、変更前のタイトル、差分の抜粋（＋/−の行だけを ```diff で表示、3500字まで）。あわせてスレッド名を新しいタイトルに変える。
  - スレッドが無い（初回登録分）か返信に失敗した場合は、「【更新】タイトル」の新規投稿に全文と差分を載せる。
- **埋め込みの組み立て**: 1通目は タイトル・URL・本文（3800字まで）・1枚目の画像・公開日時・フッター（タグ）。2〜4枚目の画像は同じ url を持つ埋め込みにしてギャラリー表示にする。続きの本文と5枚目以降の画像は、続きのメッセージ（スレッド内）で送る。
- **失敗時の扱い**: 投稿の作成に失敗したら状態に反映せず、次回再送する。投稿はできて続きだけ失敗した場合は警告にとどめ、スレッドIDを保存する（重複投稿を防ぐ）。
- **Phase 2 を見据えて**: スレッドIDは `threads: {チャンネルID: スレッドID}` で持つので、配信先が複数サーバーになっても同じ形で増やせる。
- **GitHub Actions の実行時間**: リポジトリは**ユーザーの意図で公開**（公式サイトの公開情報を取得するだけなので、コードを隠す理由が無い）。公開なので Actions は無料・無制限。非公開にすると無料枠は月2,000分で、15分ごとに約2分の巡回だと月約5,800分になり超える（非公開にするなら間隔を延ばすか、本文比較の範囲を絞る）。

### Step 4: GitHub Actions の設計
- 15分ごとの cron（UTC 指定だが「15分ごと」なので時差は関係ない）と `workflow_dispatch`。GitHub の混雑で遅れたり飛ばされたりすることがある。
- `concurrency: notify`（cancel-in-progress: false）で実行を1本ずつにし、`data/` の書き戻しが衝突しないようにする。
- 巡回の step は `continue-on-error` にし、**エラーがあっても成功した分の `data/` は先にコミットしてから**、最後の step でジョブを失敗にする。失敗すると Actions の画面が赤くなり、GitHub からメールが届く（サイト構造の変化に気付く手段を兼ねる）。
  - サイト構造が変わると15分ごとに失敗メールが届き続けるので、その場合は早めに直すか、一時的にワークフローを無効にする。
- `data/` のコミットは github-actions[bot] 名義。push 前に `pull --rebase` し、最大3回まで再試行する。GITHUB_TOKEN による push は他のワークフローを起動しない。
- **手元で実行するときの注意**: Actions が `data/` を更新し続けるので、手元で `python -m src.main` を実行する前に必ず `git pull` する。古い `data/` で実行すると、二重通知や push 時の衝突が起きる。動作確認だけなら `--dry-run`、または `--data-dir` で別のディレクトリを使う。
- 公開リポジトリでは、60日間リポジトリに動きが無いと cron が自動で止まる。`data/` へのコミットは記事が更新されるたびに入るので、通常は止まらない想定。
- アクションのバージョン: actions/checkout@v5、actions/setup-python@v6（Node 24 対応版）。

### Step 5: LLM による抽出の設計
- **モデル**: `gpt-5.4-mini`（環境変数 `OPENAI_MODEL` で変更可）。Responses API の `responses.parse` に Pydantic モデルを渡す Structured Outputs で、`reasoning.effort=low`。
  - 7記事で比較した結果: mini は期間・報酬・受取期限・使用期限まで正確だった。nano は報酬を「やること」に混ぜたり、イベント名を「備え」→「準備」と誤記したりした。
  - 実測: 1記事2〜6秒、入力約1,900〜6,500トークン、出力約130〜800トークン。新着・更新があったときだけ呼ぶので、回数は月に数十回程度。
- **スキーマ**（`Extraction`）: `actionable`（行動して得られる情報があるか）、`summary`、`period_start` / `period_end`、`actions[]`（requirement・reward・deadline、最大5件）、`cautions[]`（最大3件）。
- **プロンプトの工夫**:
  - 記事に書かれていないことは書かない（null・空配列にする）。
  - 日時は「YYYY-MM-DD HH:MM」に揃える。年が無いときは公開日時から判断する。「メンテナンス後」のような表現はそのままでよい。
  - 「イベントに参加」のような曖昧な書き方を禁止し、「レイドを〇回クリア」のように具体的に書かせる。段階報酬は主なものにまとめる。
  - 定型の注意文（「予告なく変更」など）は除き、損をする注意点（受け取り忘れ・期限・サーバー/キャラクター単位）だけにする。
  - お詫び配布や期間限定の販売も対象にする。注意喚起・規約・結果発表は対象外（actionable=false）。
- **要約の対象外の判定は二段構え**（ユーザー判断で案2）:
  1. ルールで除外: タイトルか本文に `EXCLUDE_KEYWORDS`（現在は「禁止」のみ、ユーザー指定）を含む記事は LLM に送らない。`skipped_result()` を `.analysis.json` に残し、ログに「要約の対象外（語句「禁止」を含む）」と出す。
  2. LLM が判定: 残りの記事は `actionable` が false なら要点を表示しない。
  - 「禁止」を選んだ理由（ユーザー）: イベントや通常の記事には出てこない否定的な語句だから。2026-12-07 時点の全67記事で確認したところ、注意喚起の記事1件の本文にだけ出てくる（タイトルに含む記事は0件。そのため**タイトルだけで判定すると注意喚起の記事は外せない** → 本文も対象にした）。
  - 想定されるリスク: シリアルコード配布などで「譲渡・転売は禁止」と書かれると、要約が付くべき記事でも外れる。外れるのは要約だけで通知は届くので、被害は小さい。ログで気付いたら、語句を変えるか、例外の条件を足す。
- **出力の後処理**: NFKC で正規化する（LLM が「ﾒﾝﾃﾅﾝｽ後」のように半角カナを出すことがあったため）。
- **組み込み方**:
  - `main.analyze_changes()` が、通知する記事の変化（knownissues 以外）にだけ抽出をかける。dry-run では呼ばない（料金がかかるため）。
  - 失敗しても警告だけ出して、抽出なしで通知する。結果は `Snapshot.analysis` に入れ、通知に成功したら `vNNN_*.analysis.json` として版と一緒に保存する。
  - 表示は `format_extraction()`。actionable=false なら要点の埋め込みは付けない。
- **Phase 2 を見据えて**: 抽出は1回の実行につき変化1件あたり1回だけ行い、結果を `Change` に持たせて配信する。サーバーごとの無料/有料の出し分けは、notifier で要点の埋め込みを付けるかどうかを切り替えるだけで済む。
- **Discord の埋め込みサイズ（重要・実測）**: ドキュメント上は「埋め込みの合計6,000字」だが、実際には **UTF-8 のバイト数でも制限があり、1メッセージ約10,140バイト（日本語で約3,380字）を超えると 413** になる。2026-12-07 にテスト用スレッドで二分探索して確認した。
  - 対策: notifier は文字数とバイト数の両方で予算を管理する（1メッセージ9,000バイト、続きの本文は1チャンク8,000バイト、要点は3,000バイト、差分は4,500バイト）。1通目の本文は、要点・タイトル・画像URLのバイト数を引いた残りに収める。
  - 保存済みの全120件について、要点を上限いっぱいにし、差分も全文が入れ替わった最悪のケースで組み立てても上限内に収まり、本文の欠落も無いことを確認した。
- Bot には「スレッドの管理」権限が無いので、自分が作った投稿も削除できない（必要になったら権限を足す）。
