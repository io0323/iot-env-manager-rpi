# 変更履歴

作品04（iot-env-manager-rpi、device_id `app-01`）の版ごとの変更。共通仕様は iot-common-spec v0.2.9（submodule）。
版を上げたら `uv run app04 db upgrade` を実行する（未適用の移行があると `app04 serve` は終了コード 2 で止まる）。

## v0.9.1（P7：共通仕様 v0.2.9 への追随）

**移行が1つ増えた（0005）。** 上げたら `uv run app04 db upgrade` を実行する。

- **時刻ずれ（#66、OQ-4）**：作品03の CLOCK_SKEW について、ずれた機器・元の時刻・受信時刻との差を、/events・ダッシュボード・通知・日次レポートに出す。
  通知の重複判定に対象の機器を足し、別々の機器のずれを別の通知にする。DEVICE_OFFLINE・DEVICE_ONLINE も対象の機器を出す（OQ-25）
- **捨てられたデータ（#66・#69、OQ-11）**：/events に、期間内の DATA_DROPPED の件数を発行元と source ごとに足して「少なくとも N 件」と出す。知らない source も名前のまま出す
- **安全制約による制限（#67、OQ-12）**：request/ack の done の `limited`・`applied` を保存し、true なら「安全制約により 80% で実行しました」と出す（保持の画面にも）。
  失敗扱いにしない。`GET /api/v1/requests`・`/requests/{id}` に `limited`・`applied` を足した（無ければ null）
- **シミュレータ（#68、OQ-9）**：デモ・e2e・性能試験・結合テストを `iotspec-sim run --start now` に切り替え、`envmgr.sim.live` を消した
- **契約**：v0.2.9 のキットで app-01 の10チェックが合格

## v0.9.0（P6：品質ゲートと書類）

- **通知（OQ-22）**：30分の抑制が明けたときに異常が続いていれば、もう一度知らせる。event の dedupe_key に対象
  （チャネル、DEVICE_OFFLINE・DEVICE_ONLINE は対象の機器）を足し、temp_air と soil、別々の機器の断を別の通知にする
- **API（OQ-24）**：`GET /api/v1/notifications`（通知の履歴、viewer 以上、カーソル）。設定とトークンは API にしない
- **コマンド**：`app04 db check`（移行が最新か確かめるだけ。systemd の ExecStartPre 用）
- **性能試験**（`-m perf`）：NFR-01〜03 を1年分・2年分の模擬データで測り、[docs/perf-results.md](docs/perf-results.md) に記録。CI では手で回す
- **画面の E2E**（`-m e2e`、Playwright）：ログイン、ダッシュボード、グラフ、操作、保持、スケジュール、レポート、CSV、幅360px、ブローカー停止中の画面と API
- **MQTT 結合**：受けた event の通知と復旧、受けた値の1分集約
- **運用**：`deploy/systemd/app04.service`（専用ユーザー、ProtectSystem=strict、LoadCredential など）。CI で `systemd-analyze verify`
- **デモ**：`docker compose up`（Mosquitto・iotspec-sim の mcu-cpp-01 と gw-01 簡易版・app04）と `make demo-init`、`.env.example`。
  シナリオは `python -m envmgr.sim.live` で開始時刻を今にして流す（OQ-9、共通仕様 v0.2.9 待ち）
- **書類**：README、テスト仕様の要件との対応表と受け入れ基準の根拠、この変更履歴

## v0.5.0（P5：分析・レポート・通知）— 2026-12-14

- **分析**：`/analytics` と `/stats` にしきい値超過時間（`APP04_THRESHOLDS_FILE`）と直前の期間との比較。`/readings/export`（CSV、BOM 付き）
- **レポート**：日次（毎朝6:00）・週次（月曜6:00）の HTML。止まっていた分は起動時に直近7日分まで作る。印刷用 CSS（A4 縦）。`app04 report`
- **通知**：Discord（Webhook）とメール（SMTP、STARTTLS）。30分の抑制、復旧、10・60・300秒の再送。両方なければ記録だけ
- **画面**：`/settings`（admin。送り先の状態とテスト送信、しきい値、API トークンの発行・失効）、`/reports`、通知の履歴
- **スケジュール**：OQ-16（skip_if は4つまで、どれか1つで見送る）、OQ-19（丸ごと過ぎた window を missed として残す）、OQ-20（window の終了後は再送しない）
- **DB**：移行 0004（notifications・reports）
- **直したバグ**：停止のとき、裏の書き込みがちょうど終わった直後だと `settle()` が CPU を使い切って回り続け、
  プロセスが終わらなくなることがあった（`asyncio.gather` は、終わったタスクだけを渡すと一度も譲らずに戻る）。
  **このバグは v0.3.0 と v0.4.0 にもある**（保持・要求・スケジュールの3か所）

## v0.4.0（P4：スケジュール）— 2026-12-13

- **スケジュール**：単発（pulse）と区間（window）、曜日と時刻（Asia/Tokyo）、見送りの条件（skip_if）。
  request_id は `schedule_request_id(schedule_id, planned_at)` で、発火の行を先に入れて二重実行を防ぐ。再起動では区間の続きから送る
- **API と画面**：`/api/v1/schedules` の CRUD と実行履歴、`/schedules`。`/api/docs`（Swagger UI を同梱）、最新値カードの小グラフ
- **OQ-13〜15**：保持が終わったら応答待ちの再送をやめる、保持中の出力への単発は 409、理由の文言を詳細設計の表に合わせる
- **契約**：`--only` なしで app-01 の全10チェック
- **DB**：移行 0003（schedules・schedule_runs・schedule_run_renewals）

## v0.3.0（P3：要求・保持・画面・認証）— 2026-12-12

- **要求**：RequestTracker（同じ request_id で5秒ごとに3回再送、20秒・受理から60秒で failed、遅れて届いた結果を残す）
- **保持**：HoldManager（lease_s 60、20秒ごとに新しい request_id で更新、24時間まで。再起動では再開しない）、EMERGENCY 解除の承認
- **API**：`/requests`・`/actuators`・`/holds`・`/system/approve-normal`
- **認証**：画面はセッション（Argon2id、署名付き Cookie、CSRF、5回失敗で15分拒否）、API はトークン。役割は viewer・operator・admin。`app04 user create`
- **画面**：ログイン、ダッシュボード、グラフ、操作、イベント（htmx・Plotly.js を同梱）
- **DB**：移行 0002（requests・holds・users）。新しい必須の設定 `APP04_SESSION_SECRET`

## v0.2.0（P2：保存とデータ品質）— 2026-12-12

- **保存**：SQLite（WAL）と Alembic、書き込みは DbWriter の1本（1秒ごとの一括）。raw 7日・1分集約 90日・1時間集約 2年、incremental_vacuum
- **データ品質**：stale の判定、時刻ずれの記録（MQTT には出さない、#65）、DATA_DROPPED（OQ-6）
- **参照 API**：devices・readings・readings/latest・events・stats。auto の粒度は残っている粒度まで上げる（OQ-8）
- **過去データ**：`app04 seed-history`。停止中の集約漏れは起動時に集計し直す（OQ-7）
- **起動の順番**：設定 → ロック → DB の版の確認 → BootRecord（OQ-10）。reset_reason は作品03の6行の表（OQ-5）

## v0.1.0（P1：骨組み・MQTT の取り込み・BOOT・契約）— 2026-12-12

- uv のプロジェクト、submodule（iot-common-spec v0.2.8）、設定（pydantic-settings、`$CREDENTIALS_DIRECTORY`）、プロセスのロック
- MqttLink（LWT、接続のたびに state(online)、最初の接続だけ BOOT、再接続、送信の上限）、Ingestor と DeviceRegistry、`/health`
- `app04 serve`・`app04 --contract-scenario`、docker compose の Mosquitto、CI。契約は共通4チェックと no_clock_skew_event
