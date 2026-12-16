# iot-env-manager-rpi

IoT ポートフォリオの作品04（device_id `app-01`）：スマート環境管理・自動化システム（Python × Raspberry Pi）。

作品01〜03 のデータを MQTT で取り込み、保存・表示・分析します。人の操作とスケジュールは作品03（gw-01）への
request として送ります。アクチュエーターは直接動かしません（cmd は出しません）。
通信・データの共通仕様は [iot-common-spec](https://github.com/io0323/iot-common-spec) v0.2.8 です（submodule `external/iot-common-spec`）。

- 書類：[要件定義・基本設計](docs/design/01-requirements-basic-design.md)、[詳細設計](docs/design/02-detailed-design.md)、
  [テスト仕様](docs/test-spec.md)、[性能試験の結果](docs/perf-results.md)、[未決事項](docs/open-questions.md)、[変更履歴](CHANGELOG.md)
- 技術：Python 3.12、uv、FastAPI、uvicorn（1ワーカー）、aiomqtt、pydantic-settings、
  SQLAlchemy 2・Alembic・SQLite（WAL）、APScheduler、pandas、Jinja2・htmx・Plotly.js・Swagger UI、argon2-cffi、httpx、aiosmtplib。
  ブラウザ用のライブラリはリポジトリに同梱しています（CDN は使いません）

![ダッシュボード](docs/images/dashboard.png)

## 4作品の中での役割

| 作品 | device_id | 構成 | 役割 |
|---|---|---|---|
| 作品01 | mcu-c-01 | C × STM32 | センサーとアクチュエーター。UART で作品03につながる |
| 作品02 | mcu-cpp-01 | C++ × ESP32 | センサーとアクチュエーター。MQTT に直接つながる |
| 作品03 | gw-01 | C++ × Raspberry Pi | ゲートウェイ。UART の中継、ルールによる自動制御、要求の調停（cmd を出すのは作品03だけ） |
| **作品04** | **app-01** | **Python × Raspberry Pi** | **保存・表示・分析・通知・レポート。人の操作とスケジュールを作品03への request にする** |

```mermaid
flowchart LR
  subgraph devices[機器]
    m1["作品01 mcu-c-01<br/>STM32"]
    m2["作品02 mcu-cpp-01<br/>ESP32"]
  end
  gw["作品03 gw-01<br/>ゲートウェイ"]
  broker[("Mosquitto<br/>MQTT")]
  app["作品04 app-01<br/>本リポジトリ"]
  db[("SQLite<br/>WAL")]
  user(["ブラウザ・API"])
  notify(["Discord・メール"])

  m1 -- UART --> gw
  m2 -- "telemetry・event・state" --> broker
  gw -- "telemetry・event・state・cmd" --> broker
  broker -- "購読（全デバイス）" --> app
  app -- "request（操作・スケジュール）" --> broker
  broker -- "request/ack" --> app
  app --> db
  user <-- "画面・REST" --> app
  app --> notify
```

作品04が送るのは request（と自分の state・event）だけです。可否の判断（EMERGENCY・安全制約）は作品03が行い、
作品04は `request/ack` と telemetry の出力（level・owner）で結果を確かめます。

## できること

| 機能 | 内容 |
|---|---|
| 収集と品質 | 全デバイスの telemetry・event・state を購読し、Schema の検証・重複・欠番・時刻ずれ・遅延を判定して保存（`iotspec` の規則） |
| 保存と集約 | 生データ7日、1分集約90日、1時間集約2年。書き込みは1本の DbWriter が1秒ごとにまとめて行う |
| ダッシュボード | 最新値・機器の状態・モード・直近のイベントを5秒ごとに更新。MQTT が切れていれば「データ更新停止中」 |
| グラフと分析 | 期間に応じて粒度を自動で選ぶ時系列、統計・しきい値超過時間・前の期間との比較、CSV |
| 操作 | 単発・保持（リースを lease_s/3 ごとに新しい request_id で更新）・解除、EMERGENCY 解除の承認 |
| スケジュール | 単発（pulse）と区間（window）、曜日・時刻（Asia/Tokyo）、見送りの条件、実行履歴 |
| 通知 | warning 以上のイベント、offline の5分継続、実行を確認できなかった要求などを Discord・メールに。30分の抑制と復旧の通知 |
| レポート | 毎朝6時に日次、月曜6時に週次の HTML。印刷用 CSS で PDF にできる |
| REST API | 画面でできることは API でもできる。OpenAPI（`/api/docs`） |
| 認証 | 画面はセッション（Argon2、CSRF）、API はトークン。役割は viewer・operator・admin |

| グラフ | 操作 | スマートフォン（幅360px） |
|---|---|---|
| ![グラフ](docs/images/charts.png) | ![操作](docs/images/control.png) | ![スマートフォン](docs/images/phone-dashboard.png) |
| **分析** | **スケジュール** | **ブローカーの停止中** |
| ![分析](docs/images/analytics.png) | ![スケジュール](docs/images/schedules.png) | ![ブローカーの停止中](docs/images/broker-down.png) |

画面の写真は E2E テストが撮ります（`E2E_SCREENSHOT_DIR=docs/images make test-e2e`）。

## デモ（docker compose）

ブローカー（Mosquitto）・模擬デバイス・app04 の3つのコンテナを起動します。要るのは Docker だけです。

```sh
git clone --recurse-submodules https://github.com/io0323/iot-env-manager-rpi.git
cd iot-env-manager-rpi
cp .env.example .env        # IOTSPEC_MQTT_PASSWORD と APP04_SESSION_SECRET を乱数に書き換える
make demo-init              # パスワードファイル、イメージ、DB の移行、過去30日分のデータ、管理者（パスワードを聞かれる）
docker compose up -d
```

http://localhost:8000/ を開き、`admin` と決めたパスワードでログインします。模擬デバイス（作品02・作品01・作品03の代役）が
今の時刻で値を送り、作品03の代役は request に `done` を返します。止めるのは `docker compose stop`、
データごと消すのは `docker compose down -v` です。ポートが使われていれば `.env` の `MQTT_HOST_PORT`・`APP04_HTTP_PORT` を変えます。

## 開発

```sh
git clone --recurse-submodules https://github.com/io0323/iot-env-manager-rpi.git
cd iot-env-manager-rpi
git submodule update --init --recursive
uv sync

# Mosquitto（共通仕様の設定・ACL。パスワードは IOTSPEC_MQTT_PASSWORD、既定 iotspec-dev）
make mosquitto                       # 手元で 1883 番が使われていれば MQTT_HOST_PORT=11883 を付ける

# DB を作る（版を上げたときも実行する。未適用の移行があると serve は終了コード 2 で止まる）
uv run app04 db upgrade
uv run app04 seed-history --days 120 --seed 1   # 過去データ（任意。raw 7日、1m 90日、1h は全期間）

# セッションの鍵（32バイト以上）。再起動のたびに変えるとログインし直しになる
export APP04_MQTT_PASSWORD=iotspec-dev
export APP04_SESSION_SECRET=$(openssl rand -hex 32)

# 初期ユーザー（役割は viewer・operator・admin）。パスワードは端末で聞かれる。標準入力の1行目からも読む
uv run app04 user create --role admin --name io

# アプリ（画面は http://127.0.0.1:8000/、/health は認証なし）
uv run app04 serve

# 別の端末で模擬デバイスを今の時刻から流す（IOTSPEC_MQTT_URL・IOTSPEC_MQTT_PASSWORD を読む）
uv run python -m envmgr.sim.live sim/scenarios/app04_demo.yaml --site home --duration-s 3600
```

`seed-history` は実際に受けた値を上書きしません。

## Raspberry Pi への導入（systemd）

Raspberry Pi OS（64bit、Debian 12 以降）を想定しています。ユニットは [deploy/systemd/app04.service](deploy/systemd/app04.service) です。
root 以外の `app04` ユーザーで動き、秘密は systemd の資格情報（`LoadCredential`）で渡します。

```sh
# 1. ユーザーとコード（/opt/app04 は root のもの。app04 は読むだけ）
sudo useradd --system --home-dir /var/lib/app04 --shell /usr/sbin/nologin app04
sudo git clone --recurse-submodules https://github.com/io0323/iot-env-manager-rpi.git /opt/app04
cd /opt/app04 && sudo uv sync --locked --no-dev     # uv は https://docs.astral.sh/uv/ の手順で入れる

# 2. 秘密（root だけが読める）
sudo install -d -m 700 /etc/app04/credentials
printf '%s' 'MQTT のパスワード' | sudo tee /etc/app04/credentials/APP04_MQTT_PASSWORD > /dev/null
openssl rand -hex 32 | tr -d '\n' | sudo tee /etc/app04/credentials/APP04_SESSION_SECRET > /dev/null
sudo chmod 600 /etc/app04/credentials/*

# 3. 秘密でない設定（任意。例：APP04_SITE=home、APP04_MQTT_URL=mqtt://localhost:1883）
sudo install -m 644 /dev/null /etc/app04/app04.env

# 4. DB の移行と初期ユーザー（app04 ユーザーで。版を上げたときも db upgrade を実行する）
sudo install -d -o app04 -g app04 -m 750 /var/lib/app04
sudo -u app04 APP04_DB_PATH=/var/lib/app04/app04.db /opt/app04/.venv/bin/app04 db upgrade
sudo -u app04 APP04_DB_PATH=/var/lib/app04/app04.db /opt/app04/.venv/bin/app04 user create --role admin --name io

# 5. 起動
sudo install -m 644 deploy/systemd/app04.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now app04
systemctl status app04; journalctl -u app04 -f
```

- 画面は `http://<Raspberry Pi のアドレス>:8000/` です。LAN の外に出すときは HTTPS のリバースプロキシを前に置き、`APP04_COOKIE_SECURE=true` にします
- 通知の秘密（Discord の Webhook の URL、SMTP のパスワード）は、同じく `/etc/app04/credentials/` に置き、ユニットの該当する `LoadCredential` の行を有効にします（ファイルがない行を有効にすると起動しません）
- 停止は SIGTERM で、state(offline) を出してから15秒以内に終わります。終了コード 1（別の app04 が動いている）・2（設定の誤り・未適用の移行）は直すまで再起動しません

## 設定

環境変数で渡します（詳細設計 第10章）。秘密は `$CREDENTIALS_DIRECTORY` の同じ名前のファイルからも読めます。

| 変数 | 既定 | 内容 |
|---|---|---|
| `APP04_SITE` | home | トピックの site |
| `APP04_MQTT_URL` | mqtt://localhost:1883 | ブローカー。ユーザー名は app-01 固定 |
| `APP04_MQTT_PASSWORD` | なし（必須） | 秘密 |
| `APP04_SESSION_SECRET` | なし（必須） | 秘密、32バイト以上。画面のセッションの署名 |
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
`app04 db check` は、DB を作らずに移行が最新かだけを確かめます（systemd の ExecStartPre）。

### しきい値

分析とレポートの「しきい値超過時間」に使う値です。作品03の警報のしきい値とは別のもので、通知や操作には使いません。
機器・チャネルごとに `high`（上限）と `low`（下限）を書きます。片方だけでもかまいません。読むのは起動時だけです。

```yaml
mcu-cpp-01:
  temp_air: {high: 30, low: 10}
  soil: {low: 35}
```

### 通知

送り先の設定がなければ、通知は記録だけ残ります（画面の「イベント」→「通知の履歴」、`GET /api/v1/notifications`）。
知らせるのは、warning 以上のイベントとその復旧、機器の offline が5分続いたとき、要求の実行を確認できなかったとき、
保持が途中で終わったとき、レポートを作ったとき、DB に書けなかったときです。同じ内容（機器・コード・チャネルごと）の通知は
30分に1回までで、抑制中に起きた再発は、抑制が明けたときにまだ続いていれば知らせます。送信に失敗したら10秒・60秒・300秒後に送り直します。
送り先が正しいかは、admin でログインして「設定」の「テスト送信」で確かめられます。

### レポート

毎朝6時に前日分、月曜の6時に前週分を作り、画面の「レポート」に並べます。止まっていて作れなかったものは、次の起動で直近7日分まで
作ります。PDF が要るときは、ブラウザの印刷（A4 縦）で保存します。手で作るには：

```sh
uv run app04 report --kind daily --date 2026-12-11
uv run app04 report --kind weekly --date 2026-12-07   # この日を含む週（月〜日）
```

## 画面と API

| パス | 内容 |
|---|---|
| `/` | 最新値、機器の状態、モード、直近のイベント、直近24時間の時刻ずれ（5秒ごとに更新）。最新値のカードに直近24時間の小さなグラフ |
| `/charts` | 時系列のグラフ。周期の3倍を超えて途切れた所は線を切り、故障の点は別の印にする |
| `/control` | 出力ごとの「単発」「保持」「解除」、EMERGENCY 解除の承認（operator 以上） |
| `/schedules` | スケジュールの一覧と次回の予定時刻、登録・編集（operator 以上）、実行履歴 |
| `/analytics` | 統計・しきい値超過時間・前の期間との比較、CSV |
| `/events` | イベントの履歴（UPSTREAM_LOST から UPSTREAM_RESTORED までは1回の断にまとめる）、通知の履歴 |
| `/reports` | 日次・週次レポートの一覧と本体 |
| `/settings` | 通知の設定の確認とテスト送信、API トークンの発行・失効（admin） |
| `/api/docs` | OpenAPI の画面（Swagger UI、同梱） |
| `/health` | 動作の状態（認証なし）。MQTT の接続、DB、拒否・重複・欠番・時刻ずれの件数 |

保持は作品04が動いている間だけ続きます。作品04が止まると、出力は最大60秒で機器の自律制御に戻ります。再起動しても再開しません。
「実行を確認できませんでした」は結果を確かめられなかったという意味で、機器が動かなかったという意味ではありません。横の現在の出力で確かめてください。

スケジュールには、決まった時刻に秒数だけ動かす「単発（pulse）」と、開始から終了まで保つ「区間（window）」があります（時刻は Asia/Tokyo）。

- 予定の時刻に作品04が止まっていた単発は、60秒以内に起動すれば実行し、過ぎていたら実行せずに「見送り」を残します
- 区間は20秒ごとに要求を送り直し、終わりに解除を送ります。途中で再起動しても続きから送ります
- 見送りの条件は、実行する直前の最新値で判定します。値が古い・故障・不明のときは見送らずに送り、可否は作品03が決めます

### REST API（/api/v1）

全体は `/api/docs`（OpenAPI）にあります。API トークンが要ります（役割は viewer・operator・admin）。平文は発行したときに一度だけ表示し、
DB にはハッシュだけを残します。参照は viewer 以上、変更は operator 以上。画面のセッションで変更系を呼ぶときは
`X-CSRF-Token` が要ります（Bearer では要りません）。

| パス | 内容 |
|---|---|
| `GET /devices` | 機器の一覧、online／offline／unknown（不明）、最後の時刻ずれ |
| `GET /readings/latest` | 全チャネルの最新値、更新停止（stale）の印 |
| `GET /readings?device=&channel=&from=&to=&resolution=` | 時系列。resolution は raw／1m／1h／auto（既定）。使った粒度を応答の `resolution` に入れる |
| `GET /readings/export` | CSV（BOM 付き、日本時間） |
| `GET /stats?device=&channel=&from=&to=` | 平均・最大・最小・標準偏差・しきい値超過時間・前の期間との比較（fault を除く） |
| `GET /events`、`GET /notifications`、`GET /reports` | イベント・通知・レポートの履歴（新しい順、カーソル、1ページ最大100件）。`GET /reports/{id}` は本体 |
| `POST /requests` | request を1件送る。本文 `{target, op, args, lease_s?}`。202 と `Location`。MQTT の切断中や gw-01 が offline のときも 202 で、状態が failed になる |
| `GET /requests`、`GET /requests/{id}` | 要求の履歴と経過（pending → accepted → done／failed／rejected） |
| `GET /actuators` | 出力ごとの level・owner・時刻、保持中なら hold |
| `POST /holds`、`GET /holds`、`GET /holds/{id}`、`DELETE /holds/{id}` | 保持（24時間以内）の開始・一覧・1件・解除 |
| `GET /schedules`、`POST /schedules`、`GET`・`PUT`・`DELETE /schedules/{id}`、`GET /schedules/{id}/runs` | スケジュールと実行履歴 |
| `POST /system/approve-normal` | EMERGENCY 解除の承認。EMERGENCY でなければ 409 |

```sh
TOKEN=$(uv run app04 token create --role operator --name 操作)
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/readings/latest
curl -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' http://127.0.0.1:8000/api/v1/requests \
  -d '{"target":"mcu-cpp-01","op":"set_actuator","args":{"id":"fan_main","level":300},"lease_s":20}'
```

`from`・`to` はタイムゾーン付きの ISO 8601 で、`from` 以上 `to` 未満。応答の時刻は UTC。エラーは RFC 9457（`application/problem+json`）。

## 品質

| 項目 | 結果 |
|---|---|
| 静的解析 | ruff（警告ゼロ）、mypy strict（全コード） |
| テスト | 単体・DB・API 693 件、MQTT 結合 13 件、E2E（Playwright）10件。対応は [テスト仕様](docs/test-spec.md) |
| カバレッジ | 行 98%（基準 85%） |
| 契約 | `iotspec-contract --role app-01` の10チェックすべて合格（省略なし） |
| 性能 | 下の表（[詳細](docs/perf-results.md)） |

性能（NFR-01〜03。1年分の模擬データ＋動いている模擬デバイス、Apple M3・macOS で計測）：

| 項目 | 結果 | 基準 |
|---|---|---|
| ダッシュボード | 最大 5.1 ms | 1秒以内 |
| 30日のグラフ（8系列、5,752点） | ページ＋データの最大 88.9 ms | 2秒以内 |
| 参照系 API 17種類 | いちばん遅いもので p95 87.9 ms | p95 300ms 以内 |
| 取り込み | 毎秒200件を5分、60,000件すべて保存（拒否・あふれ 0）。その間の API は p95 126.4 ms 以内 | 取りこぼしなし、API が遅くならない |
| DB の大きさ | 2年分（11チャネル）で 284 MiB | 2GB 以内 |

Raspberry Pi での計測は実機フェーズで行います。

```sh
make lint typecheck test             # ruff・mypy（strict）・既定の pytest（単体・DB・API）
make coverage                        # 行カバレッジ
make test-mqtt                       # MQTT 結合（Mosquitto を起こしてから実行）
make test-e2e                        # 画面の E2E（初回は uv run playwright install chromium）
make test-perf                       # 性能試験（10分ほど）
make contract                        # 契約テスト iotspec-contract --role app-01（全10チェック）
```

手元で 1883 番が使われていれば、`MQTT_HOST_PORT=11883 make test-mqtt` のように別の番号を渡します。

## 既知の制約

- 保持は作品04が動いている間だけ続きます。再起動しても再開しません（出力は最大60秒で機器の自律制御に戻ります）
- 通知の「抑制中に起きた再発」はメモリーに持つので、抑制の途中で再起動すると、その再発は知らせません
- BOOT の reset_reason は、正常停止の印（起動時に読んで消す）と OS の boot_id で決めます。印を消したあとの起動の途中で失敗すると
  （プロファイルがない、HTTP のポートが使われている、起動中に強制終了したなど）、その次の起動は異常終了と区別できず、
  同じ OS の起動の中なら watchdog（same_os_boot）になります。設定の誤り・ロック・未適用の移行で止まったときは印を消さないので、
  影響はありません（OQ-10）
- 週次レポートの PDF は作りません。ブラウザの印刷（A4 縦）で保存します
- 画面の更新はポーリング（ダッシュボード5秒、要求の経過は終端まで1秒）です
- uvicorn は1ワーカーで動かします（DbWriter・MQTT の接続・定期処理を1つのプロセスに持つため）

## 未決事項

詳しくは [docs/open-questions.md](docs/open-questions.md)。

| 待っているもの | 番号 | 内容 |
|---|---|---|
| 共通仕様 v0.2.9 | OQ-4・OQ-11 | 作品03の CLOCK_SKEW と DATA_DROPPED の detail の形。今は detail の項目に頼らない |
| 共通仕様 v0.2.9 | OQ-9 | `iotspec-sim run --start now`。それまではシナリオの開始時刻を今に置き換える `envmgr.sim.live` を使う |
| 共通仕様 v0.2.9 | OQ-12 | done が limited のときの表示。今は「実行しました」と出し、実際の出力は出力カードに出す |
| 実機フェーズ | OQ-2 | 週次レポートの PDF（WeasyPrint など）を Raspberry Pi で試す |
| 実機フェーズ | OQ-3 | 画面の SSE。Raspberry Pi の負荷を見て決める |

## フェーズの進み具合

| フェーズ | 版 | 内容 | 状態 |
|---|---|---|---|
| P1 | v0.1.0 | 骨組み、MQTT の接続と取り込み（保存なし）、起動時の BOOT、/health、契約（共通4チェック・no_clock_skew_event） | 完了 |
| P2 | v0.2.0 | 保存とデータ品質（SQLite・集約・保持・stale・参照 API・過去データの生成） | 完了 |
| P3 | v0.3.0 | 要求・保持・画面・認証 | 完了 |
| P4 | v0.4.0 | スケジュール、契約の全チェック | 完了 |
| P5 | v0.5.0 | 分析・レポート・通知 | 完了 |
| P6 | v0.9.0 | 品質ゲート（性能・E2E・systemd・デモ）と書類 | PR 中 |

4作品の結合（iot-system-integration の P5）と実機フェーズを経て v1.0.0 とします。
