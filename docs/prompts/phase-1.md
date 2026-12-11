# Phase 1：骨組み・MQTT の取り込み・BOOT・契約テスト（v0.1.0）

あなたは io0323/iot-env-manager-rpi（作品04、device_id `app-01`）の実装を担当します。
このフェーズでは、アプリの骨組みと MQTT の接続・取り込み（保存はまだしない）・起動時の BOOT を作り、
契約テスト `iotspec-contract --role app-01` の共通4チェックと `no_clock_skew_event` に合格させます。

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `external/iot-common-spec`（v0.2.8）の CHANGELOG（v0.2.7・v0.2.8）、 `docs/spec.md` 第2・3・5・6章、`docs/contract-tests.md`、`src/iotspec/`
   （特に `constants.py`・`envelope.py`・`schema.py`・`dedup.py`・`quality.py`・`clock.py`・`profile.py`・`sim/devices/app_01.py`）
3. `docs/design/02-detailed-design.md` の第1〜4章・第10〜12章
4. `docs/design/01-requirements-basic-design.md` の第0章

## 準備（io が済ませていること）
- GitHub に空のリポジトリ io0323/iot-env-manager-rpi がある
- 作業ツリーに io が次のファイルを置いている（未コミット）：`CLAUDE.md`、`docs/design/01-requirements-basic-design.md`、
  `docs/design/02-detailed-design.md`、`docs/prompts/phase-1.md`（このファイル）

## 手順
0. main が空なら、README.md（1行）だけの初期コミットを main に置いて push する。そこから `phase-1/skeleton` を切る
1. submodule：`git submodule add https://github.com/io0323/iot-common-spec.git external/iot-common-spec`、タグ `v0.2.8` に固定し、
   `git submodule update --init --recursive`
2. 作業ツリーに io が置いた書類4点をコミットする（書類だけのコミット）
3. 以下を実装する（それぞれ意味のある単位でコミット）

## 実装する範囲

### 3.1 プロジェクト
- `pyproject.toml`：name `envmgr`、version `0.1.0.dev1`、`requires-python = ">=3.12,<3.13"`、`[project.scripts] app04 = "envmgr.cli:main"`、
  `[tool.uv.sources] iotspec = { path = "external/iot-common-spec" }`、hatchling で `src/envmgr` をパッケージに
- 依存は P1 で使うものだけ：fastapi、uvicorn、aiomqtt、pydantic-settings、iotspec。dev：pytest、pytest-asyncio、httpx、ruff、mypy、types-PyYAML、pytest-cov
- ruff（line-length 100、target py312）、mypy strict（`src` と `tests`）、pytest のマーカー `mqtt` を登録し、既定では `-m "not mqtt"`
- `src/envmgr/constants.py`：作品04の値（再接続のバックオフ 1→30秒、ロックファイル名など）。共通仕様の値は `iotspec.constants` から読む

### 3.2 設定（`config.py`）
- 詳細設計 第10章の表のうち、P1 で使うもの：`APP04_SITE`・`APP04_MQTT_URL`・`APP04_MQTT_PASSWORD`（必須）・`APP04_STATE_DIR`・`APP04_PROFILES_DIR`
- `secrets_dir` は環境変数 `CREDENTIALS_DIRECTORY` があればそれを使う。誤りがあれば起動しない（終了コード 2 と分かりやすいメッセージ）

### 3.3 起動と停止（詳細設計 第3章）
- プロセスロック：`STATE_DIR/app04.lock` に `fcntl.flock(LOCK_EX | LOCK_NB)`。取れなければ終了コード 1
- `domain/boot.py`：`decide_reset_reason(marker_present, prev_os_boot_id, cur_os_boot_id) -> (reset_reason, platform_reason)`（第3章の表のとおり）
- `adapters/system/boot_record.py`：印（`clean-shutdown`）と `os-boot-id` の読み書き（書いたら fsync）。印は読んだら消す。
  OS の boot_id の取得（Linux `/proc/sys/kernel/random/boot_id`、macOS `sysctl -n kern.boottime`）は注入できる関数にする。
  ファイルが壊れていても起動は止めず warning を出して power_on
- 停止時（lifespan の終了）：state(offline、retain) を発行して切断 → 正常停止の印を書く → ロックを外す

### 3.4 MqttLink（`adapters/mqtt/`）
- ユーザー名 `app-01`、クライアント ID `app-01`。LWT は state offline（retain、seq は進めず `SeqCounter.peek`）
- 接続のたびに state(online、retain) を発行。**最初の接続のときだけ**その直後に event BOOT（`detail.reset_reason`・`detail.platform_reason`）を1回。
  再接続では BOOT を出さない
- state の payload は `profiles/app-01.yaml` から作る（channels・actuators は空、mode は代役 `iotspec.sim.devices.app_01` と同じ値、fw_version はパッケージの版）
- エンベロープは `iotspec.envelope.EnvelopeBuilder`、boot_id は `iotspec.ids.new_boot_id()`、QoS と retain は `iotspec.constants` の表に従う
- 送信の上限：kind ごとのトークンバケット（平均10件/秒・瞬間50件/秒）。超える分は待たせる。QoS 1 の確認待ちは32件まで（paho の max inflight を設定）
- 購読：`iot/v1/{site}/+/telemetry`・`+/event`・`+/state`・`iot/v1/{site}/app-01/request/ack`
- 切断されたら指数バックオフ（1→2→4…→30秒）で再接続を続ける。接続状態と最終受信時刻を公開する

### 3.5 Ingestor と DeviceRegistry（詳細設計 第4章。保存はまだしない）
- 判定の順序 1〜8 を実装し、理由ごとの件数を数える。重複・時刻ずれ・遅延は iotspec の関数を使う
- DeviceRegistry：機器ごとの status（online／offline／不明。bridged_by の扱いを含む）、boot_id、mode、channels の period_ms、
  最新値（遅延到着では更新しない）、actuators の level・owner
- request/ack は受け取ったら「P3 で RequestTracker に渡す」口（Protocol）に渡すだけ。P1 ではログに出して捨てる
- stale の判定は P2（ここでは period_ms を持つところまで）

### 3.6 Web とコマンド
- `web/app.py` の `create_app(settings, container)` と lifespan。`GET /health`（認証不要）：DB は P2 から（今は `"db": null`）、
  MQTT の接続状態、最終受信時刻、件数、boot_id、reset_reason、版
- `cli.py`：`app04 serve [--host --port]`（uvicorn、1ワーカー）と `app04 --contract-scenario`（P1 では接続して online → BOOT を出し、
  SIGTERM まで動き続けるだけ。request の部分は P3・P4 で足す。詳細設計 第11章の表の骨組みを置いておく）

### 3.7 開発環境と CI
- `docker-compose.yml`：mosquitto（`external/iot-common-spec/deploy/mosquitto` の設定と ACL をマウント。パスワードは gen_passwd.sh で作る）
- `Makefile`：`lint`・`typecheck`・`test`・`test-mqtt`・`contract`（P1 は `--only schema --only seq_and_boot_id --only publish_rate --only boot_after_online --only no_clock_skew_event`）
- GitHub Actions：lint・typecheck・test（ubuntu と macOS）と、mqtt・contract（ubuntu、docker compose）。checkout は `submodules: recursive`。
  例は iot-common-spec の `docs/contract-tests.md` 第4章

### 3.8 書類
- `docs/open-questions.md`：詳細設計 第13章の OQ-1〜4 を同じ状態で載せる（OQ-1 は決定済み、表の形は iot-common-spec と同じ）
- `docs/test-spec.md`：テストと要件・仕様の対応表（P1 の分）
- `README.md`：概要、動かし方（uv・docker compose・make contract）、フェーズの進み具合

## テスト（すべて決定的に。固定の sleep を使わない）
- 単体：`decide_reset_reason` の4行すべて、BootRecord（印の消費、壊れたファイル、OS の boot_id が取れない）、
  Ingestor の判定1〜8（時刻ずれでも CLOCK_SKEW を発行しないことを含む。JSON 不正・Schema 違反・トピック不一致・offline の state は判定外・重複・欠番の数・時刻ずれで ts 置換と orig_ts・遅延で最新値を更新しない）、
  DeviceRegistry の status（bridged_by の gw-01 が offline なら配下は不明、state 未受信は不明）、トークンバケット（VirtualClock）、Settings の検証
- API：`/health` の形（httpx.AsyncClient、MQTT は FakeLink）
- MQTT 結合（`-m mqtt`、Docker の Mosquitto）：起動すると state(online) → BOOT が1回、その順。ブローカーを再起動して再接続しても BOOT は増えない。
  観測用ユーザー observer で購読して確かめる。待ちは `wait_until(pred, timeout)`
- プロセスロック：2つ目の起動が終了コード 1 で止まる

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt` がすべて合格
- `make contract`（`--only` で schema・seq_and_boot_id・publish_rate・boot_after_online・no_clock_skew_event）が合格
- CI の全ジョブが緑
- カバレッジ（行）を測って PR に書く（P1 は基準なし。P5 まで 80%、P6 で 85%）

## 仕上げ
- 最後のコミットで pyproject の version を `0.1.0` にする（マージ後に io が v0.1.0 のタグを付ける）
- `gh pr create` で PR を出す。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ）、
  設計から変えた点とその理由、`docs/open-questions.md` に足した論点（あれば）、次のフェーズへの申し送り
- このプロンプトの写しを `docs/prompts/phase-1.md` に置く（io が置いたものがあればそのまま）
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに open-questions に書いて止め、報告する
