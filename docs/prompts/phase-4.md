# Phase 4：スケジュール（v0.4.0）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の P4 です。最初に P3 の open-questions（OQ-13〜15）の決定を反映し、
そのあとスケジュール（単発 pulse・区間 window）の定義・発火・送り直し・二重実行防止・再起動を作ります。
このフェーズで `iotspec-contract --role app-01` の**全チェック**に合格させます。

## 着手の前に
1. **P3 のタグ v0.3.0 を付ける**（io の依頼）：
   - `git fetch --tags origin` のあと main を最新にし、PR #3 のマージコミットが main にあること、main の pyproject の version が `0.3.0` であること、
     タグ v0.3.0 がまだ無いことを確かめる。どれかが違えば止めて報告する（未マージ、または squash・rebase でマージされていたら止める）
   - PR #3 のマージコミットに注釈付きタグ：`git tag -a v0.3.0 -m "v0.3.0: P3 要求・保持・画面・認証"`、`git push origin v0.3.0`。
     付けたら `git rev-parse v0.3.0^{commit}` がマージコミットと一致することを確かめてから次へ進む
2. マージ済みの `phase-3/*` ブランチをローカルとリモートから消す
3. main から `phase-4/schedules` を切り、pyproject の version を `0.4.0.dev1` にする
4. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-4.md`（未追跡）は io が置いた新しい版。消さずに手順1でコミットする

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `external/iot-common-spec`（v0.2.8）の `docs/spec.md` 第4章（スケジュール・request_id・リース）、`src/iotspec/ids.py` の `schedule_request_id`、
   `docs/contract-tests.md` の app-01
3. `docs/design/02-detailed-design.md` の第6章（OQ-13〜15 を反映した版）・第7章・第8章（/schedules）・第11章・第13章
4. `docs/open-questions.md`

## 手順
1. **書類のコミット**（書類だけ）：`docs/design/02-detailed-design.md` と `docs/prompts/phase-4.md`。
   `docs/open-questions.md` の OQ-12〜15 を次のように更新する：
   OQ-12「未決（v0.2.9 の候補、io が共通仕様側で進める）」、OQ-13「決定（2026-12-12、io）：A」、OQ-14「決定（2026-12-12、io）：B」、
   OQ-15「決定（2026-12-12、io）：A（第6章の表）」
2. **OQ-13**（独立したコミット）：保持が終わったら（どの end_reason でも）、その保持の応答待ちの set_actuator は再送をやめ、結果だけを期限まで待つ。
   受けた応答の扱いと20秒・60秒の期限は変えない。テスト：解除・置き換え・時間切れのあとに古い更新が再送されない
3. **OQ-14**（独立したコミット）：保持中の出力への単発・set_actuator・release は作品04が断る。API は 409（type `/problems/hold-active`、
   detail で `DELETE /holds/{id}` を案内）、画面は保持中の出力の「単発」を無効にする。新しい保持は従来どおり superseded。
   スケジュールの request はこの対象にしない（優先度の判断は作品03）
4. **OQ-15**（独立したコミット）：`texts.py` を詳細設計 第6章の文言の表に合わせる。rejected は「受け付けられませんでした（理由）」、
   遅れて届いた結果は「後から結果（実行／拒否／未確認）を受信しました」（英語の status を出さない）
5. 以下を実装する（意味のある単位でコミット）

## 実装する範囲

### 3.1 DB（Alembic の移行を1つ足す）
schedules、schedule_runs（UNIQUE(schedule_id, planned_at)）、schedule_run_renewals（詳細設計 第5章の表の列）

### 3.2 スケジュールの定義（第7章「定義」）
- mode pulse（trigger：days・at、action：target・actuator・level・duration_s 1〜600）と window（trigger：days・start・end、action：target・actuator・level）
- 時刻は Asia/Tokyo。window は日をまたがない（start < end）。skip_if は device・channel・op（>=・<=・>・<）・value の配列
- 入力の検証は pydantic で。通らなければ 422

### 3.3 ScheduleLoop（第7章）
- 有効なスケジュールごとに APScheduler の `CronTrigger`（Asia/Tokyo）で次の予定時刻を計算し、いちばん近い予定まで待つ（APScheduler のジョブで発火させない）。
  待ちは Clock を注入し、テストでは VirtualClock を進めて発火させる
- 発火 `fire(schedule_id, planned_at)`：schedule_runs に先に挿入し、一意制約で失敗したら何もしない。挿入できたら skip_if → request を登録して送る
- request：kind schedule、`schedule: {id, planned_at}`、request_id は `iotspec.ids.schedule_request_id(schedule_id, planned_at)`、
  planned_at は計算した予定時刻ちょうど（UTC、ミリ秒、末尾 Z）。送信・再送・期限は P3 の RequestTracker をそのまま使う
- skip_if は実行直前の最新値で判定。値が stale・fault・不明なら「判定できない」として送る。見送ったら result skipped（skip_if）
- pulse：args.lease_s = duration_s。予定時刻から60秒以内に拾えば実行、60秒を過ぎていたら skipped（missed）。たまった分をまとめて実行しない
- window：lease_s 60、planned_at = S + k×20秒（S + k×20秒 < E）ごとに request。k=0 は schedule_runs、k≥1 は schedule_run_renewals。
  終了時刻 E に release を planned_at = E の決定的な request_id で送る。途中の rejected・failed でも送り直しは続け、結果は行ごとに残す
- 再起動したとき window の区間内なら、次の送り直しの時刻（S + k×20秒 ≥ 現在）から続ける。schedule_runs の行がなければ result resumed で作る
- 編集・無効化したら次の予定を計算し直す。実行中の window は、編集ならその回の終わりまで元の内容で続け、無効化・削除ならその場で止める（release を送る）

### 3.4 API と画面（第8章）
- `GET /schedules`・`POST /schedules`・`PUT /schedules/{id}`・`DELETE /schedules/{id}`・`GET /schedules/{id}/runs`（カーソル）。変更系は operator 以上
- `/schedules`：一覧（次回の予定時刻）、作成・編集のフォーム、実行履歴（window は送り直しの件数と失敗数）
- P3 で残ったもの：`/api/docs`（OpenAPI の画面、viewer 以上）と、ダッシュボードの最新値カードの「直近24時間の小グラフ」（基本設計 第5章の画面の表。
  1分集約から作り、Plotly の小さな線グラフ、5秒ごとの更新では描き直さない）

### 3.5 契約シナリオ（第11章の表）
- 3秒の時刻にスケジュールの発火（pulse、schedule_id 1、planned_at = その時刻）を足す。一時 DB にスケジュールを登録し、本番と同じ `fire` を通す
- これで手動2件・スケジュール1件・保持・再送がそろい、全チェックを観測できる

## テスト（決定的に。固定の sleep を使わない。落ちたテストを xfail にしない）
- 第7章の3つ：同じ予定を並行で2回発火させても request は1回、停止中に過ぎた pulse は実行されない（60秒以内は実行）、再起動しても window の request_id は同じ
- request_id が `schedule_request_id(schedule_id, planned_at)` と一致し、planned_at が予定時刻ちょうど
- window：送り直しの時刻が S+k×20秒からずれない、E に release、途中の rejected でも続く、区間の途中からの再開（resumed）
- skip_if：条件成立で skipped、stale・fault・不明は送る
- 日付・曜日の境界（JST）、編集・無効化・削除の扱い
- OQ-13・14・15 のテスト（上の手順2〜4）
- API：CRUD・検証・401・403・409（OQ-14）・Problem Details。画面：/schedules の主要部分
- MQTT 結合（`-m mqtt`）：gw_01_lite 相手に pulse の request が done になり、request_id が決定的

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt` がすべて合格
- `make contract` を **`--only` なし**で実行し、app-01 の全チェック（request_schema・retransmission・schedule_request_id・lease_renewal・ack_tracking・
  no_clock_skew_event・schema・seq_and_boot_id・publish_rate・boot_after_online）が合格。**省略が1つもないこと**。
  Makefile と CI の contract も `--only` なしにする。手元では `MQTT_HOST_PORT=11883` を渡す（ほかのプロジェクトのコンテナには触らない）
- CI の全ジョブが緑。カバレッジ（行）80% 以上
- `docs/test-spec.md` に P4 のテストを足す。README の進み具合を更新

## 仕上げ
- 最後のコミットで pyproject の version を `0.4.0` にする（タグは次のフェーズの最初に付ける）
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ）、設計から変えた点と理由、足した open-questions、次のフェーズへの申し送り
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに `docs/open-questions.md` に書いて止め、報告する
