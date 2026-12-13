# iot-env-manager-rpi

IoT ポートフォリオの作品04（device_id `app-01`）：スマート環境管理・自動化システム（Python × Raspberry Pi）。

作品01〜03 のデータを MQTT で取り込み、保存・表示・分析し、人の操作とスケジュールを作品03（gw-01）への
request として送ります。アクチュエーターは直接動かしません（cmd は出さない）。
通信・データの共通仕様は [iot-common-spec](https://github.com/io0323/iot-common-spec) v0.2.8（submodule `external/iot-common-spec`）。

- 書類：[要件定義・基本設計](docs/design/01-requirements-basic-design.md)、[詳細設計](docs/design/02-detailed-design.md)、
  [テスト仕様](docs/test-spec.md)、[未決事項](docs/open-questions.md)
- 技術：Python 3.12、uv、FastAPI、uvicorn（1ワーカー）、aiomqtt、pydantic-settings、
  SQLAlchemy 2・Alembic・SQLite（WAL）、APScheduler、Jinja2・htmx・Plotly.js・Swagger UI（同梱。CDN は使わない）、argon2-cffi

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

# セッションの鍵（32バイト以上）。再起動のたびに変えるとログインし直しになる
export APP04_MQTT_PASSWORD=iotspec-dev
export APP04_SESSION_SECRET=$(openssl rand -hex 32)

# 初期ユーザー（役割は viewer・operator・admin）。パスワードは端末で聞かれる。標準入力の1行目からも読む
uv run app04 user create --role admin --name io

# アプリ（画面は http://127.0.0.1:8000/、/health は認証なし）
uv run app04 serve
```

### 画面

| パス | 内容 |
|---|---|
| `/` | 最新値、機器の状態、モード、直近のイベント、直近24時間の時刻ずれ（5秒ごとに更新）。最新値のカードに直近24時間の小さなグラフ |
| `/charts` | 時系列のグラフ。周期の3倍を超えて途切れた所は線を切り、故障の点は別の印にする |
| `/control` | 出力ごとの「単発」「保持」「解除」、EMERGENCY 解除の承認（operator 以上） |
| `/schedules` | スケジュールの一覧と次回の予定時刻、登録・編集（operator 以上）、実行履歴 |
| `/events` | イベントの履歴。UPSTREAM_LOST から UPSTREAM_RESTORED までは1回の断にまとめる |
| `/api/docs` | OpenAPI の画面（Swagger UI、同梱） |

保持は作品04が動いている間だけ続きます。作品04が止まると、出力は最大60秒で機器の自律制御に戻ります。再起動しても再開しません。
「実行を確認できませんでした」は結果を確かめられなかったという意味で、機器が動かなかったという意味ではありません。横の現在の出力で確かめてください。

スケジュールには、決まった時刻に秒数だけ動かす「単発（pulse）」と、開始から終了まで保つ「区間（window）」があります（時刻は Asia/Tokyo）。

- 予定の時刻に作品04が止まっていた単発は、60秒以内に起動すれば実行し、過ぎていたら実行せずに「見送り」を残します
- 区間は20秒ごとに要求を送り直し、終わりに解除を送ります。途中で再起動しても続きから送ります
- 見送りの条件は、実行する直前の最新値で判定します。値が古い・故障・不明のときは見送らずに送り、可否は作品03が決めます

HTTPS で公開するときは `APP04_COOKIE_SECURE=true` にします。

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

### 操作 API（/api/v1）

参照は viewer 以上、変更は operator 以上。画面のセッションで変更系を呼ぶときは `X-CSRF-Token` が要ります（Bearer では要りません）。

| パス | 内容 |
|---|---|
| `POST /requests` | request を1件送る。本文 `{target, op, args, lease_s?}`。202 と `Location`。MQTT の切断中や gw-01 が offline のときも 202 で、状態が failed になる |
| `GET /requests`、`GET /requests/{id}` | 要求の履歴と経過（pending → accepted → done／failed／rejected） |
| `GET /actuators` | 出力ごとの level・owner・時刻、保持中なら hold |
| `POST /holds` | 保持を始める。本文 `{target, actuator, level, until}`（24時間以内） |
| `GET /holds`、`GET /holds/{id}`、`DELETE /holds/{id}` | 保持の一覧（`status=active\|ended`）・1件・解除 |
| `GET /schedules`、`POST /schedules` | スケジュールの一覧・登録 |
| `GET /schedules/{id}`、`PUT /schedules/{id}`、`DELETE /schedules/{id}` | 1件・置き換え・削除。無効化・削除は、実行中の区間をその場で止める |
| `GET /schedules/{id}/runs` | 実行履歴（新しい順）。区間は送り直しの件数と失敗数 |
| `POST /system/approve-normal` | EMERGENCY 解除の承認。EMERGENCY でなければ 409 |

```sh
TOKEN=$(uv run app04 token create --role operator --name 操作)
curl -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' http://127.0.0.1:8000/api/v1/requests \
  -d '{"target":"mcu-cpp-01","op":"set_actuator","args":{"id":"fan_main","level":300},"lease_s":20}'
```

```sh
curl -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' http://127.0.0.1:8000/api/v1/schedules -d '{
  "name": "朝の給水", "mode": "pulse",
  "trigger": {"days": ["mon","tue","wed","thu","fri","sat","sun"], "at": "07:00"},
  "action": {"target": "mcu-cpp-01", "actuator": "pump", "level": 1000, "duration_s": 20},
  "skip_if": [{"device": "mcu-cpp-01", "channel": "soil", "op": ">=", "value": 60}]}'
```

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
| `APP04_SESSION_SECRET` | なし（必須） | 秘密、32バイト以上。画面のセッションの署名。`$CREDENTIALS_DIRECTORY` からも読める |
| `APP04_COOKIE_SECURE` | false | true ならセッションの Cookie を HTTPS だけで送る |
| `APP04_DB_PATH` | ./var/app04.db | SQLite のファイル |
| `APP04_TIMEZONE` | Asia/Tokyo | 表示と日付の区切り、定期処理の時刻（保存は UTC） |
| `APP04_STATE_DIR` | ./var/state | ロック、正常停止の印、OS の boot_id |
| `APP04_PROFILES_DIR` | iotspec 同梱の profiles | 周期の既定値と app-01 の state |
| `APP04_DATA_DIR` | ./var/data | レポートの HTML（この下の `reports/YYYY/`） |
| `APP04_THRESHOLDS_FILE` | なし | 表示用のしきい値の YAML（下の「しきい値」） |
| `APP04_NOTIFY_DISCORD_URL` | なし | 秘密。Discord の Webhook の URL。あれば Discord に通知する |
| `APP04_NOTIFY_SMTP_HOST`・`_PORT` | なし・587 | SMTP サーバー（STARTTLS）。あればメールで通知する。`_FROM`・`_TO` も要る |
| `APP04_NOTIFY_SMTP_FROM`・`_TO` | なし | 差出人と宛先（宛先はカンマ区切りで複数） |
| `APP04_NOTIFY_SMTP_USER`・`_PASSWORD` | なし | ログインが要るサーバーだけ。パスワードは秘密 |

設定に誤りがあるか DB の移行が未適用なら終了コード 2、同じ状態ディレクトリで別の app04 が動いていれば終了コード 1 で止まります。

### しきい値

分析とレポートの「しきい値超過時間」に使う値です。作品03の警報のしきい値とは別のもので、通知や操作には使いません。
機器・チャネルごとに `high`（上限）と `low`（下限）を書きます。片方だけでもかまいません。読むのは起動時だけです。

```yaml
mcu-cpp-01:
  temp_air: {high: 30, low: 10}
  soil: {low: 35}
```

### 通知

送り先の設定がなければ、通知は記録だけ残ります（画面の「イベント」→「通知の履歴」）。知らせるのは、warning 以上のイベントと
その復旧、機器の offline が5分続いたとき、要求の実行を確認できなかったとき、保持が途中で終わったとき、レポートを作ったとき、
DB に書けなかったときです。同じ内容の通知は30分に1回までです。送信に失敗したら10秒・60秒・300秒後に送り直します。
送り先が正しいかは、admin でログインして「設定」の「テスト送信」で確かめられます。

秘密（Webhook の URL、SMTP のパスワード）は、環境変数のほかに `$CREDENTIALS_DIRECTORY` のファイルからも読めます。

### レポート

毎朝6時に前日分、月曜の6時に前週分を作り、画面の「レポート」に並べます。止まっていて作れなかったものは、次の起動で直近7日分まで
作ります。PDF が要るときは、ブラウザの印刷（A4 縦）で保存します。手で作るには：

```sh
uv run app04 report --kind daily --date 2026-12-11
uv run app04 report --kind weekly --date 2026-12-07   # この日を含む週（月〜日）
```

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

`make contract` は `iotspec-contract --role app-01 --target-cmd "uv run app04 --contract-scenario"` を実行し、
app-01 の全10チェックを確かめます。

## フェーズの進み具合

| フェーズ | 版 | 内容 | 状態 |
|---|---|---|---|
| P1 | v0.1.0 | 骨組み、MQTT の接続と取り込み（保存なし）、起動時の BOOT、/health、契約（共通4チェック・no_clock_skew_event） | 完了 |
| P2 | v0.2.0 | 保存とデータ品質（SQLite・集約・保持・stale・参照 API・過去データの生成） | 完了 |
| P3 | v0.3.0 | 要求・保持・画面・認証 | 完了 |
| P4 | v0.4.0 | スケジュール、契約の全チェック | 完了 |
| P5 | v0.5.0 | 分析・レポート・通知 | PR 中 |
| P6 | v0.9.0 | 品質ゲートと書類 | 未着手 |
