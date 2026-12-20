# Phase 7：共通仕様 v0.2.9 への追随（v0.9.1）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の P7 です。共通仕様 v0.2.9（open-questions #66〜#69）に追随します。
作品03 は v0.9.9 で追随済みです（request/ack の done に limited・applied を写す。DATA_DROPPED の source に `inbound` が増えた）。

## 決まっていること（共通仕様 v0.2.9、2026-12-18、io）
- **#66**：event の detail を必須で定めた。CLOCK_SKEW は `{device_id, ts}`（ずれた電文の発信元と、その元の ts）、
  DATA_DROPPED は `{source, count}`、DEVICE_OFFLINE・DEVICE_ONLINE は `{device_id}`
- **#67**：request/ack の done に任意項目 `limited`（boolean）・`applied`（object、例 `{"level": 800}`）。無ければ「丸められたかどうかは分からない」と扱う
- **#68**：`iotspec-sim run --start now|<時刻>`。`at_s` は新しい開始時刻から数える
- **#69**：DATA_DROPPED の count は「その source について前回知らせてからの増分」。source は閉じた列挙ではなく、受け手は未知の値を受け流す。
  既知の値は作品03 の `history`・`history_queue`・`mqtt_out`（作品03 v0.9.8 から `inbound` も出る）、作品04 の `db_writer`

## 着手の前に
1. main を最新にし、`phase-7/spec-v0.2.9` を切る。pyproject の version を `0.9.1.dev1` にする
2. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-7.md`（未追跡）は io が置いた新しい版。消さずに手順1でコミットする。
   作業ツリーに未追跡の `docs/prompts/integration-phase-5.md` があれば消す（写しは結合リポジトリにある）
3. `CLAUDE.md`、共通仕様 v0.2.9 の CHANGELOG と open-questions #66〜#69、`docs/spec.md` 第3章（request/ack）・第6章（event の表）・第8章（シミュレータ）、
   `docs/design/02-detailed-design.md` の第6章・第8章・第9章・第10章・第13章、`docs/open-questions.md` を読む

## 手順（それぞれ独立したコミット）
1. **書類**：`docs/design/02-detailed-design.md` と `docs/prompts/phase-7.md` をコミットする。`docs/open-questions.md` に OQ-25（DEVICE_OFFLINE・DEVICE_ONLINE の detail、P6 で発見）を足し、
   OQ-4・11・25 を「決定（v0.2.9 #66）」、OQ-12 を「決定（#67）」、OQ-9 を「決定（#68）」にする
2. **共通仕様を v0.2.9 に上げる**：submodule をタグ v0.2.9 にして `git submodule update --init --recursive`、`uv lock`。この時点で既存のテストと契約が通ることを確かめる
   （v0.2.9 で必須になった detail を作品04 の代役やテストの電文が欠いていれば、その電文を直す）
3. **CR-1（#66）event の detail を使う**
   - `/events`：CLOCK_SKEW は detail.device_id（ずれた機器）と、ずれの大きさ（受信時刻 − detail.ts）を出す。DATA_DROPPED は source と count、DEVICE_OFFLINE・DEVICE_ONLINE は device_id を出す。
     未知の source はそのまま出す
   - 通知の重複判定（OQ-22 (2)）：DEVICE_OFFLINE・DEVICE_ONLINE の detail.device_id を「仕様の項目」として使う。無い電文は v0.2.9 の Schema で捨てられるので、無い場合のための分岐は消してよい
   - P6 で「仕様に定めがない」と書いたコメント・README の既知の制約を直す
4. **CR-2（#67）limited・applied**
   - Alembic の移行を1つ足し、requests に `limited`（真偽、NULL 可）と `applied`（JSON、NULL 可）を加える。done で受けたら保存する。無ければ NULL
   - `/control` と要求の経過：limited が true なら「安全制約により {applied} で実行しました」（applied の level は第6章の表示と同じ％の形。未知のキーはそのまま）。
     失敗扱いにしない。false か NULL なら今の「実行しました」
   - `GET /api/v1/requests/{id}`・一覧に `limited`・`applied` を足す（無ければ null）
   - 保持（HoldManager）の更新の done で limited が true なら、保持の画面にも出す
5. **CR-3（#68）`sim.live` を消す**
   - `envmgr.sim.live` と `tests/unit/test_sim_live.py` を消し、docker compose のデモ・`tests/process.py`・README・CLAUDE.md を `iotspec-sim run <シナリオ> --speed 1 --start now` に置き換える
   - `sim.live` にあった `--site` などの指定が iotspec-sim に無ければ、シナリオや環境変数で同じことができるか確かめる。できなければ open-questions に書いて止める
6. **CHANGELOG と書類**：CHANGELOG に v0.9.1、`docs/test-spec.md` に足したテスト、README の「未決事項」から v0.2.9 待ちの4件を外す

## テスト（決定的に。固定の sleep を使わない。落ちたテストを xfail にしない）
- /events の表示（CLOCK_SKEW のずれの大きさ、DATA_DROPPED の未知の source、DEVICE_OFFLINE の機器）
- 通知の重複判定が detail.device_id で分かれる
- limited：done に limited true・applied ありで保存と表示、false、無い（NULL）、保持の更新での limited、移行の適用（既存の行は NULL）
- `--start now` を使ったデモと MQTT 結合テストで時刻ずれが0
- 既存のテスト（単体・DB・API・mqtt・e2e）がすべて通る

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt`、`uv run pytest -m e2e` がすべて合格
- `make contract`（`--only` なし、キットは v0.2.9）で app-01 の全チェックが合格し、省略なし。手元では `MQTT_HOST_PORT=11883` を渡す（ほかのプロジェクトのコンテナには触らない）
- CI の全ジョブが緑。カバレッジ（行）85% 以上

## 仕上げ
- 最後のコミットで pyproject の version を `0.9.1` にする。あとから CI のためにコミットを足しても version は 0.9.1 のまま
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果、設計から変えた点、結合テスト v1.1.0 への申し送り（移行が1つ増えた、`--start now` を使う、limited を API で返す）
- PR を出して止める（マージとタグは io）。作業で起動した Docker のコンテナは、このリポジトリのものだけを PR のあとに止める
- 仕様外の判断は `docs/open-questions.md` に書いて止め、報告する
