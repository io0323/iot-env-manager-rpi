# iot-env-manager-rpi

IoT ポートフォリオの作品04（device_id `app-01`）：スマート環境管理・自動化システム（Python × Raspberry Pi）。

作品01〜03 のデータを MQTT で取り込み、保存・表示・分析し、人の操作とスケジュールを作品03（gw-01）への
request として送ります。アクチュエーターは直接動かしません（cmd は出さない）。
通信・データの共通仕様は [iot-common-spec](https://github.com/io0323/iot-common-spec) v0.2.8（submodule `external/iot-common-spec`）。

- 書類：[要件定義・基本設計](docs/design/01-requirements-basic-design.md)、[詳細設計](docs/design/02-detailed-design.md)、
  [テスト仕様](docs/test-spec.md)、[未決事項](docs/open-questions.md)
- 技術：Python 3.12、uv、FastAPI、uvicorn（1ワーカー）、aiomqtt、pydantic-settings、
  SQLAlchemy 2・Alembic・SQLite（WAL）、APScheduler

## 動かし方

```sh
git clone --recurse-submodules https://github.com/io0323/iot-env-manager-rpi.git
cd iot-env-manager-rpi
git submodule update --init --recursive
uv sync

# Mosquitto（共通仕様の設定・ACL。パスワードは IOTSPEC_MQTT_PASSWORD、既定 iotspec-dev）
make mosquitto                       # 手元で 1883 番が使われていれば MQTT_HOST_PORT=11883 を付ける

# DB を作る（版を上げたときも実行する。未適用の移行があると serve は終了コード 2 で止まる）
uv run app04 db upgrade

# アプリ（/health は http://127.0.0.1:8000/health）
APP04_MQTT_PASSWORD=iotspec-dev uv run app04 serve
```

### 参照 API（/api/v1）

API トークンが要ります（役割は viewer・operator・admin）。平文は発行したときに一度だけ表示し、DB にはハッシュだけを残します。

```sh
TOKEN=$(uv run app04 token create --role viewer --name 手元)
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/readings/latest
```

| パス | 内容 |
|---|---|
| `GET /devices` | 機器の一覧、online／offline／unknown（不明）、最後の時刻ずれ |
| `GET /readings/latest` | 全チャネルの最新値、更新停止（stale）の印 |
| `GET /readings?device=&channel=&from=&to=&resolution=` | 時系列。resolution は raw／1m／1h／auto（既定）。auto は保持期間を過ぎた粒度を避け、使った粒度を応答の `resolution` に入れる |
| `GET /stats?device=&channel=&from=&to=` | 平均・最大・最小・標準偏差（fault を除く） |
| `GET /events?device=&severity=&from=&to=&cursor=&limit=` | イベントの履歴（新しい順、1ページ最大100件） |
| `GET /openapi.json` | OpenAPI |

`from`・`to` はタイムゾーン付きの ISO 8601 で、`from` 以上 `to` 未満。応答の時刻は UTC。エラーは RFC 9457（`application/problem+json`）。

### 模擬データ

```sh
uv run app04 seed-history --days 120 --seed 1   # 過去データを DB に直接作る（raw 7日、1m 90日、1h は全期間）
```

実際に受けた値は上書きしません。`sim/scenarios/app04_demo.yaml` は iotspec-sim 用のシナリオですが、開始時刻が固定なので、
そのまま流すと作品04は時刻ずれと判定します。共通仕様 v0.2.9 で `iotspec-sim run --start now` を足す予定です（[未決事項](docs/open-questions.md) OQ-9）。

主な設定（環境変数。詳細設計 第10章）：

| 変数 | 既定 | 内容 |
|---|---|---|
| `APP04_SITE` | home | トピックの site |
| `APP04_MQTT_URL` | mqtt://localhost:1883 | ブローカー。ユーザー名は app-01 固定 |
| `APP04_MQTT_PASSWORD` | なし（必須） | 秘密。`$CREDENTIALS_DIRECTORY/APP04_MQTT_PASSWORD` からも読める |
| `APP04_DB_PATH` | ./var/app04.db | SQLite のファイル |
| `APP04_TIMEZONE` | Asia/Tokyo | 表示と日付の区切り、定期処理の時刻（保存は UTC） |
| `APP04_STATE_DIR` | ./var/state | ロック、正常停止の印、OS の boot_id |
| `APP04_PROFILES_DIR` | iotspec 同梱の profiles | 周期の既定値と app-01 の state |

設定に誤りがあるか DB の移行が未適用なら終了コード 2、同じ状態ディレクトリで別の app04 が動いていれば終了コード 1 で止まります。

### 既知の制約

- BOOT の reset_reason は、正常停止の印（起動時に読んで消す）と OS の boot_id で決めます。印を消したあとの起動の途中で失敗すると
  （プロファイルがない、HTTP のポートが使われている、起動中に強制終了したなど）、その次の起動は異常終了と区別できず、
  同じ OS の起動の中なら watchdog（same_os_boot）になります。設定の誤り・ロック・未適用の移行で止まったときは印を消さないので、
  影響はありません（[未決事項](docs/open-questions.md) OQ-10）。

## テスト

```sh
make lint typecheck test             # ruff・mypy（strict）・既定の pytest（単体・DB・API）
make test-mqtt                       # MQTT 結合（Mosquitto を起こしてから実行）
make contract                        # 契約テスト iotspec-contract --role app-01
```

`make contract` は `iotspec-contract --role app-01 --target-cmd "uv run app04 --contract-scenario"` を実行します。
フェーズに応じて `--only` でチェックを絞ります（P1・P2 は共通の4チェックと `no_clock_skew_event`）。

## フェーズの進み具合

| フェーズ | 版 | 内容 | 状態 |
|---|---|---|---|
| P1 | v0.1.0 | 骨組み、MQTT の接続と取り込み（保存なし）、起動時の BOOT、/health、契約（共通4チェック・no_clock_skew_event） | 完了 |
| P2 | v0.2.0 | 保存とデータ品質（SQLite・集約・保持・stale・参照 API・過去データの生成） | PR 中 |
| P3 | v0.3.0 | 要求・保持・画面・認証 | 未着手 |
| P4 | v0.4.0 | スケジュール | 未着手 |
| P5 | v0.5.0 | 分析・レポート・通知 | 未着手 |
| P6 | v0.9.0 | 品質ゲートと書類 | 未着手 |
