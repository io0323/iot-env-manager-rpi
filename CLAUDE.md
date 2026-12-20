# iot-env-manager-rpi（作品04：app-01）

IoT ポートフォリオの作品04（Python × Raspberry Pi、可視化・分析・要求）。作品01〜03 のデータを取り込んで保存・表示・分析し、
人の操作とスケジュールを作品03（gw-01）への request として送る。アクチュエーターを直接動かさない（cmd は出さない）。
共通仕様は iot-common-spec（タグ v0.2.9、submodule `external/iot-common-spec`）。

## 正とするもの（食い違ったら上を優先する）
1. iot-common-spec v0.2.9 の `docs/spec.md`・`schemas/`・`profiles/`・`docs/open-questions.md` と、パッケージ `iotspec`。
   合否は契約テスト `iotspec-contract --role app-01` で決まる
2. `docs/design/02-detailed-design.md`（詳細設計書）
3. `docs/design/01-requirements-basic-design.md` の第0章
4. `docs/design/01-requirements-basic-design.md` の第1〜7章

## 判断の約束
- 仕様・設計書に書かれていないことを独断で決めない。`docs/open-questions.md` に「論点・選択肢・推奨案」を書き、
  その件に関わる作業を止めて報告する（タイムアウト・容量・表示の文言の決まりなども同じ）
- 共通仕様の変更が要るときは、作品04で吸収せず iot-common-spec への変更案（v0.2.x）にする（仕様が先）
- 共通仕様の規則（Schema の検証・重複排除・品質の判定・`schedule_request_id`・エンベロープ・定数）は `iotspec` を使い、作り直さない

## 技術スタック
- Python 3.12、uv。FastAPI、uvicorn（**1ワーカー**）、SQLAlchemy 2（async、aiosqlite）＋ Alembic、SQLite（WAL）、aiomqtt、
  APScheduler 3.x（CronTrigger と定期処理。スケジュールの発火は自前の ScheduleLoop）、pandas（分析・レポートだけ）、Plotly、
  Jinja2 ＋ htmx（ポーリング）、pydantic-settings、argon2-cffi、httpx、aiosmtplib
- htmx と plotly.min.js は `src/envmgr/web/static/` に同梱する。CDN を使わない
- 層：web（router）→ services → repository／adapters。domain は入出力を持たない純粋な関数と dataclass で、時刻は引数で受ける
- DB への書き込みは DbWriter の1本だけ（計測値のバッチも、要求・保持・スケジュール・通知の書き込みも）

## コマンド
- `uv sync` / `git submodule update --init --recursive`（submodule の更新はいつも `--init --recursive`）
- `uv run app04 serve` / `uv run app04 --contract-scenario` / `uv run app04 db upgrade` / `uv run app04 db check` / `uv run app04 seed-history` / `uv run app04 report --kind daily --date YYYY-MM-DD`
- `uv run iotspec-sim run sim/scenarios/app04_demo.yaml --speed 1 --start now --duration-s N`：模擬デバイスを今の時刻から流す（site はシナリオの `site`、無ければ home）
- `uv run ruff check .` / `uv run ruff format --check .` / `uv run mypy`（strict）
- `uv run pytest`：単体・DB・API（既定）。`-m mqtt`：MQTT 結合、`-m e2e`：画面の E2E（Playwright。初回は `uv run playwright install chromium`）、
  `-m perf`：性能試験 NFR-01〜03（10分ほど。結果は `var/perf/results.json` → `docs/perf-results.md`）。mqtt・e2e・perf は Mosquitto が要り、
  環境変数 `IOTSPEC_MQTT_URL`・`IOTSPEC_MQTT_PASSWORD` を読む。make では `make test-mqtt` / `make test-e2e` / `make test-perf` / `make coverage`
- `docker compose up -d mosquitto`（`make mosquitto`）：iot-common-spec の deploy/mosquitto の設定と ACL で起動。パスワードは `IOTSPEC_MQTT_PASSWORD`
- 手元では 1883 番がほかのプロジェクトに使われているので `MQTT_HOST_PORT=11883` を渡す（例：`MQTT_HOST_PORT=11883 make contract`、
  pytest には `IOTSPEC_MQTT_URL=mqtt://localhost:11883`）。ほかのプロジェクトのコンテナには触らない
- デモ：`cp .env.example .env`（秘密を書き換える）→ `make demo-init` → `docker compose up -d`（mosquitto・sim・app04）。
  デモの app04・sim が動いている間は mqtt・e2e・perf・contract を流さない（同じ app-01 で接続がぶつかる）
- 配備：`deploy/systemd/app04.service`（CI で `systemd-analyze verify`）。手順は README「Raspberry Pi への導入」
- `make contract`：Mosquitto を起こし `iotspec-contract --role app-01 --target-cmd "uv run app04 --contract-scenario"` を実行
  （`--only` なしで全10チェック。詳細設計 第11章）
- テスト・要件の対応は `docs/test-spec.md`。テストを足したら表も直す

## 規約
- 時刻を読む処理は `iotspec.clock.Clock` を注入する。テストは VirtualClock。保存は UTC のミリ秒、表示と日付の区切りは Asia/Tokyo
- テストは決定的に書く。固定の sleep でなく条件待ち（上限付き）。落ちたテストを xfail・skip にしない
- 数値・上限・既定値は `src/envmgr/constants.py` に集める（共通仕様の値は `iotspec.constants` から読む）
- 型ヒントを全コードに付け、mypy strict と ruff の警告ゼロ
- 起動ごとに state(online) → BOOT を1回。再接続では BOOT を出さない。reset_reason は正常停止の印と OS の boot_id で決める（詳細設計 第3章）
- リースの更新は lease_s/3 ごとに**新しい request_id**。応答を受けた request_id を使い回さない。スケジュールの request_id は
  `schedule_request_id(schedule_id, planned_at)` で、planned_at は計算で決めた予定時刻（現在時刻から作らない）
- CLOCK_SKEW は MQTT に出さない（v0.2.8 #65）。時刻ずれは判定して自分の記録（clock_skew_findings）と /health に残す。作品03 の CLOCK_SKEW は detail の {device_id, ts} を画面と通知で使う（v0.2.9 #66）
- DATA_DROPPED の count は source ごとの増分。足して「少なくとも N 件」と見せ、知らない source も捨てない（v0.2.9 #69）
- request/ack の done の limited は失敗ではない。無ければ「分からない」（v0.2.9 #67）
- failed は「実行を確認できませんでした」と表示し、「実行されなかった」とは言わない。telemetry の出力（level・owner）を並べる
- 秘密（MQTT のパスワード、セッションの鍵、Webhook の URL、SMTP の資格情報）はリポジトリに入れない
- Docker：このリポジトリのコンテナ・イメージ以外（ほかのプロジェクトのイメージ・ボリューム）には触らない

## Git と PR
- 各フェーズは main から `phase-N/<名前>` を切り、完了条件のコマンドと CI 全ジョブが通ってから `gh` で PR にする。マージとタグ付けは io が行う
- io がマージしたことを確かめた作業ブランチは、次のフェーズの前に削除してよい（ローカルとリモート）。main とマージされていないブランチは対象外
- pyproject.toml の version は、マージ後に付けるタグと同じ値にしておく（作業中は `0.N.0.dev1`、PR の最後のコミットで `0.N.0`）
- 整形（`ruff format`）だけの変更は、他の変更と混ぜず独立したコミットにする
- コミットメッセージの trailer（Co-Authored-By など）の前には空行を1行入れる
- フェーズのプロンプトは `docs/prompts/phase-N.md` に写しを置く
