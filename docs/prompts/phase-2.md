# Phase 2：保存とデータ品質（v0.2.0）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の P2 です。P1 で作った取り込みに保存を足し、
集約・保持・stale の判定・時刻ずれの記録・参照 API・過去データの一括生成を作ります。
共通仕様は P1 から v0.2.8 のまま。契約テストは P1 と同じ5チェックです。

## 着手の前に
1. **P1 のタグ v0.1.0 を付ける**（io の依頼）：
   - `git fetch --tags origin` のあと main を最新にし、PR #1 のマージコミットが main にあること、main の pyproject の version が `0.1.0` であること、
     タグ v0.1.0 がまだ無いことを確かめる。どれかが違えば止めて報告する
   - main の先頭（PR #1 のマージコミット）に注釈付きタグ：`git tag -a v0.1.0 -m "v0.1.0: P1 骨組み・MQTT の取り込み・BOOT・契約テスト"`、`git push origin v0.1.0`
2. マージ済みの `phase-1/*` ブランチをローカルとリモートから消す
3. main から `phase-2/storage` を切り、pyproject の version を `0.2.0.dev1` にする
4. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-2.md`（未追跡）は io が置いた新しい版。消さずに手順2でコミットする

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `external/iot-common-spec`（v0.2.8）の CHANGELOG の v0.2.8、`docs/spec.md` 第5章、`docs/contract-tests.md` の app-01
3. `docs/design/02-detailed-design.md` の第4章・第5章・第8章（API）・第10章（模擬データ）・第11章
4. `docs/open-questions.md`

## 手順
1. submodule が v0.2.8 であることを確かめる（`git submodule update --init --recursive`）
2. **書類のコミット**（書類だけ）：`docs/design/02-detailed-design.md`（第3章の判定表を6行にした版）と `docs/prompts/phase-2.md`。
   `docs/open-questions.md` の OQ-5 を「決定（2026-12-12、io）：B（作品03 v0.9.6 の6行の表をそのまま採る）」にする
3. **OQ-5 の修正**（独立したコミット）：詳細設計 第3章の6行の表どおりに直す
   - `decide_reset_reason` の入力に「前回の記録が読めない」と「いまの OS の boot_id が読めない」を足す（作品03 の `ResetEvidence` と同じ意味）
   - 上から順に：印あり → software／clean_shutdown_marker、記録が読めない → unknown／record_unreadable、
     記録がない → power_on／no_previous_record、いまの OS の boot_id が読めない → unknown／os_boot_id_unreadable、
     同じ → watchdog／same_os_boot、違う → power_on／new_os_boot
   - BootRecord：壊れたファイル（空・読めない・通常ファイルでない）は「記録が読めない」として返し、起動は止めない（warning）
   - 単体テストを6行すべてと、壊れたファイル・OS の boot_id が取れない場合に直す
4. 以下を実装する（意味のある単位でコミット）

## 実装する範囲

### 3.1 依存
sqlalchemy[asyncio]（2.x）、aiosqlite、alembic、apscheduler（`>=3.10,<4`）。dev：time-machine、hypothesis。P3 以降のもの（pandas・Jinja2・argon2 など）はまだ入れない

### 3.2 DB（詳細設計 第5章）
- `adapters/db/`：SQLAlchemy のモデルと Alembic の初版の移行。テーブルは第5章の表のうち、P2 で使うもの：
  readings_raw、readings_1m、readings_1h、latest_readings、latest_actuators、devices、events、clock_skew_findings、api_tokens。
  requests・holds・schedules・schedule_runs・schedule_run_renewals・notifications・reports・users は**後のフェーズの移行で足す**
- 接続時の PRAGMA：`journal_mode=WAL`、`synchronous=NORMAL`、`busy_timeout=5000`、`foreign_keys=ON`。
  `auto_vacuum=INCREMENTAL` は DB を作るとき（最初の移行の前）に設定する
- 時刻は UTC の Unix ミリ秒（INTEGER）。変換は1か所（`adapters/db/time.py`）に集める
- `app04 db upgrade`。`app04 serve` は未適用の移行があれば起動しない（終了コード 2）
- repository は Protocol で定め、単体テスト用のインメモリ実装も作る

### 3.3 DbWriter（第5章「書き込み経路」）
- 有界の待ち行列（20,000件）。計測値は1秒または500件ごとに1トランザクションで readings_raw と latest_readings を書く（遅延到着の値は最新値を上書きしない）
- あふれたら古い telemetry から捨て、event と state は残す（`queue_dropped`）
- `submit(op)`：計測値以外の書き込みを同じタスクで直列に行い、結果を Future で返す（P3 以降の要求などもここを通る）
- 失敗はバッチ単位で3回まで再試行し、それでも失敗したらログ（error）と件数。通知は P5
- readings_raw の主キーが重なる値は先着を残し、件数を数える
- 停止時は待ち行列を書き切ってから終わる（詳細設計 第3章の停止の順序 4）

### 3.4 Ingestor の保存と品質（第4章）
- telemetry → readings（quality・unit・orig_ts・received_at・boot_id 付き）と latest_actuators、event → events、state → devices
- 時刻ずれ：ts を受信時刻に置き換えて orig_ts を残し、`clock_skew` を数え、clock_skew_findings に記録する（同一機器1時間に1行。それ以外は件数だけ）。
  **CLOCK_SKEW を MQTT に発行しない**（v0.2.8 #65）。gw-01 の電文も同じく判定して記録する
- stale：Maintenance が5秒ごとに判定し、stale に変わった回数（`stale_transitions`）を数える。period_ms は state の channels[]、無ければプロファイル
- UPSTREAM_LOST は保存はそのまま。「次の RESTORED までを1回の断にまとめる」のは表示・通知の側（P3・P5）なので、ここではまとめるための問い合わせ（repository の関数）だけ用意する

### 3.5 集約と保持（第5章「集約と保持」）
- APScheduler（AsyncIOScheduler、Asia/Tokyo）で：1分集約（毎分5秒、直前10分を raw から集計し直して upsert）、
  1時間集約（毎時5分、直前2時間を 1m から）、保持期間の削除と `PRAGMA incremental_vacuum`（毎日3時）
- 集約は count・sum・sumsq・min・max・fault_count。quality fault は count に入れない。何度実行しても同じ結果
- 集約・削除の本体は時刻を引数に取る関数にし、テストでは APScheduler を通さず直接呼ぶ

### 3.6 参照 API（第8章、/api/v1）
- `GET /devices`（状態は online／offline／不明、最後の時刻ずれを含む）、`GET /readings/latest`、`GET /readings`（resolution raw／1m／1h／auto。auto は第8章の規則）、
  `GET /stats`（平均・最大・最小・標準偏差。しきい値超過時間は P5）、`GET /events`（device・severity・期間で絞り込み、カーソル方式、上限100件）
- 認証：API トークン（`Authorization: Bearer`）。api_tokens には SHA-256 のハッシュと役割（viewer／operator／admin）だけ。
  `app04 token create --role viewer --name <名前>` で発行し、平文は一度だけ表示。P2 の参照 API は viewer 以上。画面のログインと CSRF は P3
- エラーは RFC 9457（`application/problem+json`）、時刻はタイムゾーン付き ISO 8601
- `/health`：DB の状態（開けるか、移行の版）、件数に `queue_dropped`・`stale_transitions` と、時刻ずれの最終検知（機器ごと）を足す

### 3.7 過去データの一括生成（第10章「模擬データ」）
- `app04 seed-history --days N --seed S`：mcu-cpp-01 の7チャネルと gw-01 の自己監視のチャネルについて、温度の日周変動・照度の昼夜・
  土壌水分の減少と給水後の上昇を作る。raw は直近7日、1m は90日、1h はそれより前を直接書く。同じ種なら同じデータ
- 作品04の自前のシナリオ（`sim/scenarios/`）を置き、mcu_cpp_01 の代役には7チャネル分の信号を書く（共通仕様 #53）

## テスト（決定的に。固定の sleep を使わない。落ちたテストを xfail にしない）
- DB：移行の適用、PRAGMA、DbWriter（1秒・500件で書く、あふれたら telemetry だけ捨てる、event と state は残る、重なる主キーは先着、停止時に書き切る、失敗時の再試行）
- 集約：平均・標準偏差が raw から直接求めた値と一致（hypothesis で任意の列）、fault を除く、10分前の遅延到着を拾う、二度実行しても同じ、
  日付境界（JST の0時と UTC の0時がずれる日）
- 保持：7日・90日・2年・1年の境界の行が消える／残る
- 品質：時刻ずれで clock_skew_findings が1時間に1行、gw-01 の電文でも記録、stale の切り替わりを数える、遅延到着で最新値を更新しない
- API：各エンドポイントの正常系・入力検証・トークンなし（401）・役割不足（403）・Problem Details の形・カーソル
- MQTT 結合（`-m mqtt`）：iotspec-sim の代役の telemetry が DB と `/readings/latest` に入る。ts を10分ずらした telemetry で clock_skew が増え、MQTT に CLOCK_SKEW が出ない
- seed-history：同じ種で同じ件数・同じ値、保持の形どおりのテーブルに入る

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt` がすべて合格
- `make contract`（手元では 1883 番がほかのプロジェクトの Mosquitto に使われているので `MQTT_HOST_PORT=11883` を渡す。ほかのプロジェクトのコンテナには触らない）：`--only schema --only seq_and_boot_id --only publish_rate --only boot_after_online --only no_clock_skew_event` が合格（キットは v0.2.8）
- CI の全ジョブが緑。カバレッジ（行）80% 以上
- `docs/test-spec.md` に P2 のテストを足す。README の進み具合を更新

## 仕上げ
- 最後のコミットで pyproject の version を `0.2.0` にする（マージ後に io が v0.2.0 のタグを付ける）
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ）、設計から変えた点と理由、足した open-questions、次のフェーズへの申し送り
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに `docs/open-questions.md` に書いて止め、報告する
