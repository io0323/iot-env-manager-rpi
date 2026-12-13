# Phase 5：分析・レポート・通知（v0.5.0）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の P5 です。最初に P4 の open-questions（OQ-16〜21）の決定を反映し、
そのあと分析（統計・しきい値超過時間・前日比／前週比・CSV）、日次・週次レポート、通知（Discord・メール）、/settings と /reports を作ります。

## 着手の前に
1. **P4 のタグ v0.4.0 を付ける**（io の依頼）：
   - `git fetch --tags origin` のあと main を最新にし、PR #4 のマージコミットが main にあること、main の pyproject の version が `0.4.0` であること、
     タグ v0.4.0 がまだ無いことを確かめる。どれかが違えば止めて報告する（squash・rebase でマージされていたら止める）
   - PR #4 のマージコミットに注釈付きタグ：`git tag -a v0.4.0 -m "v0.4.0: P4 スケジュール"`、`git push origin v0.4.0`。
     付けたら `git rev-parse v0.4.0^{commit}` がマージコミットと一致することを確かめてから次へ進む
2. マージ済みの `phase-4/*` ブランチをローカルとリモートから消す
3. main から `phase-5/analytics-reports-notify` を切り、pyproject の version を `0.5.0.dev1` にする
4. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-5.md`（未追跡）は io が置いた新しい版。消さずに手順1でコミットする

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `external/iot-common-spec`（v0.2.8）の `docs/spec.md` 第6章（event の severity と、対になる復旧コード）
3. `docs/design/02-detailed-design.md` の第7章「P4 で決めた細部」・第9章・第8章（/analytics・/reports・/settings）・第10章（設定）・第13章
4. `docs/design/01-requirements-basic-design.md` の FR-05・FR-08・FR-10・FR-11
5. `docs/open-questions.md`

## 手順
1. **書類のコミット**（書類だけ）：`docs/design/02-detailed-design.md` と `docs/prompts/phase-5.md`。
   `docs/open-questions.md` の OQ-16〜21 を「決定（2026-12-13、io）」にし、内容は詳細設計 第7章「P4 で決めた細部」のとおり書く
2. **OQ-20**（独立したコミット、実際の出力に効くので最初に）：window が E・無効化・削除で終わったら、その回の応答待ちの set_actuator は再送をやめ、
   結果だけを期限まで待つ（OQ-13 と同じ仕組みを使う）。テスト：終わったあとに古い送り直しが再送されない
3. **OQ-16**（独立したコミット）：skip_if は条件4つまで受け付け、どれか1つ成立で見送る。判定できない条件（stale・fault・不明）は成立しないものとして扱う。
   画面のフォームも複数の条件を入力できるようにする。テスト：成立・不成立・判定できない条件が混ざる場合、5つ以上は 422
4. **OQ-19 (2)**（独立したコミット）：起動時、停止中に丸ごと過ぎた window の回（直近7日）を schedule_runs に skipped（missed）で残す。送信はしない。
   (1)「区間の途中で作成・有効化したら次の開始まで待つ」はいまの動きのまま
5. OQ-17・18・21 はいまの仮実装のまま。open-questions の状態を「決定」にするだけ
6. 以下を実装する（意味のある単位でコミット）

## 実装する範囲

### 3.1 依存
pandas、plotly（Python）、httpx（本体の依存へ移す）、aiosmtplib。dev：respx、aiosmtpd

### 3.2 しきい値（詳細設計 第9章「分析」、第10章）
- 表示用しきい値は `APP04_THRESHOLDS_FILE` の YAML（device・channel ごとの high・low）。起動時に読み、誤りがあれば起動しない。
  この版では画面からは編集しない（/settings は表示だけ）。編集が要ると判断したら open-questions に書いて止める

### 3.3 分析（FR-05、第9章）
- `GET /stats` にしきい値超過時間を足す（1分平均がしきい値を超えた分数。90日を超える期間は1時間平均で数え、応答と画面にそう書く）
- 前日比・前週比：同じ長さの直前の期間との平均の差と変化率
- `GET /readings/export`：CSV（UTF-8、BOM 付き）。列は ts（JST）・device_id・channel・value・quality、または集約の列。StreamingResponse
- `/analytics`：期間・機器・チャネルを選び、統計の表、しきい値超過時間、前日比・前週比、CSV のダウンロード
- pandas は同期の読み出し専用エンジンで `asyncio.to_thread` の中で使う。取り込み経路では使わない

### 3.4 レポート（FR-10・11、第9章、D5）
- 日次（毎朝6:00 JST、前日）・週次（月曜6:00 JST、前週の月〜日）。内容は第9章の表のとおり
- HTML を `APP04_DATA_DIR/reports/YYYY/` に保存し、reports テーブル（移行を1つ足す）に記録。Plotly は `/static/vendor/plotly.min.js` を参照し、埋め込まない
- 印刷用 CSS（A4 縦、グラフの途中で改ページしない）。ブラウザの印刷で PDF にできる
- 同じ期間で何度作っても同じ HTML。停止中に作り損ねたものは、起動時に直近7日分まで作り直す
- `/reports`：一覧と表示（viewer 以上）。`app04 report --kind daily --date YYYY-MM-DD` で手で作れるようにする

### 3.5 通知（FR-08、第9章、D4）
- notifications テーブル（移行に含める）。Notifier は DbWriter の `submit` で記録し、チャネルごとに送る
- 条件と dedupe_key は第9章の表：warning 以上の event（対になる復旧コードで復旧の通知）、機器の offline が5分続いた（online に戻ったら復旧の通知）、
  要求の failed・保持の異常終了（P3 で用意した口を使う）、レポートの生成。DB の書き込みがバッチ単位の再試行でも失敗したときも通知する
- 同じ dedupe_key は30分抑制。復旧の通知は元の通知を送ったときだけ。状態が「不明」の機器の通知は出さず、gw-01 の offline の通知にまとめる
- UPSTREAM_LOST は次の UPSTREAM_RESTORED までを1回の断として1件にする（#54）
- Discord（Webhook、httpx）と SMTP（aiosmtplib、STARTTLS）。設定（`APP04_NOTIFY_DISCORD_URL`・`APP04_NOTIFY_SMTP_*`）があるチャネルだけ有効、既定は両方 off。
  失敗したら 10秒・60秒・300秒で再送し、尽きたら failed を記録して画面に出す。両方 off でも notifications に記録し、/events で見られる
- 秘密（Webhook の URL・SMTP のパスワード）はログにも画面にも出さない

### 3.6 /settings（admin）
- 通知チャネルの有効・無効の表示と「テスト送信」、しきい値の表示（読み込んだ YAML の中身）、API トークンの一覧・発行・失効（平文は発行時に一度だけ表示）

## テスト（決定的に。固定の sleep を使わない。落ちたテストを xfail にしない）
- OQ-16・19・20 のテスト（上の手順2〜4）
- 分析：しきい値超過時間（1分・1時間の境界、fault を除く）、前日比・前週比、CSV の形（BOM、JST、ストリーミング）
- レポート：日付境界（JST の0時、週の月曜）、同じ入力で同じ HTML、起動時の作り直し（7日分まで）、印刷用 CSS が入っている
- 通知：各条件、30分の抑制、復旧の通知は元の通知を送ったときだけ、不明の機器は出さず gw-01 にまとめる、断のまとめ、
  再送（10・60・300秒、VirtualClock）、尽きたら failed、Discord は respx、メールは aiosmtpd、秘密がログに出ない
- 画面：/analytics・/reports・/settings の主要部分、権限（/settings は admin）

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt` がすべて合格
- `make contract`（`--only` なし）で app-01 の全10チェックが合格し、省略なし。手元では `MQTT_HOST_PORT=11883` を渡す（ほかのプロジェクトのコンテナには触らない）
- CI の全ジョブが緑。カバレッジ（行）80% 以上
- `docs/test-spec.md` に P5 のテストを足す。README（しきい値の YAML の書き方、通知の設定、進み具合）を更新

## 仕上げ
- 最後のコミットで pyproject の version を `0.5.0` にする（タグは次のフェーズの最初に付ける）
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ）、設計から変えた点と理由、足した open-questions、次のフェーズへの申し送り
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに `docs/open-questions.md` に書いて止め、報告する
