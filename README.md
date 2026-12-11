# iot-env-manager-rpi

IoT ポートフォリオの作品04（device_id `app-01`）：スマート環境管理・自動化システム（Python × Raspberry Pi）。

作品01〜03 のデータを MQTT で取り込み、保存・表示・分析し、人の操作とスケジュールを作品03（gw-01）への
request として送ります。アクチュエーターは直接動かしません（cmd は出さない）。
通信・データの共通仕様は [iot-common-spec](https://github.com/io0323/iot-common-spec) v0.2.8（submodule `external/iot-common-spec`）。

- 書類：[要件定義・基本設計](docs/design/01-requirements-basic-design.md)、[詳細設計](docs/design/02-detailed-design.md)、
  [テスト仕様](docs/test-spec.md)、[未決事項](docs/open-questions.md)
- 技術：Python 3.12、uv、FastAPI、uvicorn（1ワーカー）、aiomqtt、pydantic-settings（P2 から SQLAlchemy・SQLite ほか）

## 動かし方

```sh
git clone --recurse-submodules https://github.com/io0323/iot-env-manager-rpi.git
cd iot-env-manager-rpi
git submodule update --init --recursive
uv sync

# Mosquitto（共通仕様の設定・ACL。パスワードは IOTSPEC_MQTT_PASSWORD、既定 iotspec-dev）
make mosquitto                       # 手元で 1883 番が使われていれば MQTT_HOST_PORT=11883 を付ける

# アプリ（/health は http://127.0.0.1:8000/health）
APP04_MQTT_PASSWORD=iotspec-dev uv run app04 serve
```

主な設定（環境変数。詳細設計 第10章）：

| 変数 | 既定 | 内容 |
|---|---|---|
| `APP04_SITE` | home | トピックの site |
| `APP04_MQTT_URL` | mqtt://localhost:1883 | ブローカー。ユーザー名は app-01 固定 |
| `APP04_MQTT_PASSWORD` | なし（必須） | 秘密。`$CREDENTIALS_DIRECTORY/APP04_MQTT_PASSWORD` からも読める |
| `APP04_STATE_DIR` | ./var/state | ロック、正常停止の印、OS の boot_id |
| `APP04_PROFILES_DIR` | iotspec 同梱の profiles | 周期の既定値と app-01 の state |

設定に誤りがあれば終了コード 2、同じ状態ディレクトリで別の app04 が動いていれば終了コード 1 で止まります。

## テスト

```sh
make lint typecheck test             # ruff・mypy（strict）・既定の pytest（単体・API）
make test-mqtt                       # MQTT 結合（Mosquitto を起こしてから実行）
make contract                        # 契約テスト iotspec-contract --role app-01
```

`make contract` は `iotspec-contract --role app-01 --target-cmd "uv run app04 --contract-scenario"` を実行します。
フェーズに応じて `--only` でチェックを絞ります（P1・P2 は共通の4チェックと `no_clock_skew_event`）。

## フェーズの進み具合

| フェーズ | 版 | 内容 | 状態 |
|---|---|---|---|
| P1 | v0.1.0 | 骨組み、MQTT の接続と取り込み（保存なし）、起動時の BOOT、/health、契約（共通4チェック・no_clock_skew_event） | PR 中 |
| P2 | v0.2.0 | 保存とデータ品質（SQLite・集約・保持・stale・参照 API・過去データの生成） | 未着手 |
| P3 | v0.3.0 | 要求・保持・画面・認証 | 未着手 |
| P4 | v0.4.0 | スケジュール | 未着手 |
| P5 | v0.5.0 | 分析・レポート・通知 | 未着手 |
| P6 | v0.9.0 | 品質ゲートと書類 | 未着手 |
