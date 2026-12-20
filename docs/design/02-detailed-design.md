# 作品04 詳細設計書：スマート環境管理・自動化システム（Python × Raspberry Pi）

Dec 11, 2026 · @io

作品04（app-01、リポジトリ io0323/iot-env-manager-rpi）の詳細設計。共通仕様 v0.2.9 と「作品04 要件定義・基本設計書」（第0章を優先）を正とし、実装に必要な形・値・時刻をここで決める。

## 1. 決定事項と前提

2026-12-11 に io が D1〜D8 をすべて推奨案で決めた。この章の決定は基本設計書の第0章・第7章の未決事項を閉じ、第1〜7章と食い違うところはこの書類を優先する。

| # | 論点 | 決定 |
| --- | --- | --- |
| D1 | 保持操作の形 | 作品04のサーバー側（HoldManager）で保持する。保持時間は必ず指定（15分／1時間／指定時刻まで、上限24時間）。lease\_s は60秒固定で、20秒ごとに新しい request\_id で送り直す。解除は送り直しの停止＋release の request。送り直しが rejected・failed なら保持を終えて通知。作品04の再起動では再開しない（ended: restarted） |
| D2 | 作品04の reset\_reason | 作品03と同じ方式。状態ディレクトリの正常停止の印と前回の OS の boot\_id で判定し、根拠を platform\_reason に入れる（第3章） |
| D3 | 結合テスト P5 の範囲 | app-01 が出る S1・S3・S5・S6・S7 を本物に置き換え、S9（取り込み）と S10（作品04の再起動）を足す。要求は作品04の REST API から出す。代役 app\_01 はキットの自己テスト用に残す |
| D4 | 通知先 | Discord の Webhook とメール（SMTP）を両方実装し、チャネルごとに on/off。既定は両方 off |
| D5 | 週次レポートの PDF | 作らない。印刷用 CSS を付け、ブラウザの印刷で PDF にできるようにする。WeasyPrint・kaleido は拡張として未決事項に残す |
| D6 | 画面の更新 | htmx のポーリング。ダッシュボード5秒、要求の経過は終端まで1秒。SSE は拡張 |
| D7 | 名前 | リポジトリ io0323/iot-env-manager-rpi、Python パッケージ `envmgr`、コマンド `app04` |
| D8 | EMERGENCY 解除の承認 | /control に承認ボタン（操作権限、確認ダイアログ）。gw-01 への set\_mode NORMAL の request（共通仕様 第4章、#46） |

### 基本設計からの変更点

- **failed の時刻**：応答がまったくなければ最初の送信から20秒（5秒×4回）で failed（gateway\_timeout）。受理のあと最終結果が来なければ受理から60秒で failed（gateway\_timeout）。第0章の「最後の再送から60秒」は誤りで、共通仕様 第4章に合わせる
- **スケジュールの実行**：APScheduler のジョブで発火させず、自前の ScheduleLoop が CronTrigger で次の予定時刻を計算して、その時刻ちょうどを planned\_at にする。request\_id が planned\_at から決まるので、発火時刻のずれを持ち込まない（第7章）
- **二重起動の防止**：DB のロック行ではなく、状態ディレクトリのファイルロック（fcntl.flock）にする。取れなければ起動しない（第3章）
- **集約**：平均・最小・最大・件数に加えて、合計と二乗和を持ち、期間の標準偏差を正確に出す（第5章）
- **VACUUM**：週次の VACUUM はやめ、auto\_vacuum=INCREMENTAL と毎日の incremental\_vacuum にする（書き込みを長く止めない）

### 依存と版

- Python 3.12、uv。共通仕様は submodule `external/iot-common-spec`（v0.2.9 に固定）を `iotspec` として path 依存で取り込み、Schema の検証・重複排除・品質判定・`schedule_request_id`・エンベロープを使う（同じ規則を作り直さない）
- FastAPI、uvicorn（1ワーカー）、SQLAlchemy 2（async、aiosqlite）、Alembic、aiomqtt、APScheduler 3.x（CronTrigger と定期処理）、pandas、Plotly、Jinja2、htmx、pydantic-settings、argon2-cffi、httpx、aiosmtplib
- テスト：pytest、pytest-asyncio、time-machine、respx、aiosmtpd、Playwright（P6）。品質：ruff、mypy（strict）、pytest-cov
- 版はフェーズのタグと同じ値を pyproject.toml に書く（P1 = 0.1.0 … P5 = 0.5.0、P6 = 0.9.0）。作業中のブランチは `0.x.0.dev1`（共通仕様 #50 と同じ）

## 2. 構成

1つの uvicorn プロセス（1ワーカー）の中に、常駐タスクと定期処理を並べる。DB への書き込みは DbWriter の1本に集め、読み出しは別の接続で行う。時刻はすべて `iotspec.clock.Clock` から取り、テストでは VirtualClock に差し替える。

*Diagram: 取り込みと要求は別の経路、DB の書き手は1本 (プロセス内の構成 · 取り込みと要求の経路)*

受信は Ingestor を通って DbWriter へ、request/ack だけは RequestTracker へ直接届く。要求・保持・スケジュール・通知の書き込みも DbWriter を通る（図では省略）。

### 常駐タスクと定期処理

| 名前 | 形 | 役割 |
| --- | --- | --- |
| MqttLink | 常駐 | 接続（LWT 付き）、state(online)・BOOT の発行、購読、再接続（指数バックオフ 1→30秒）、送信の上限（kind ごとのトークンバケット、確認待ち32件） |
| Ingestor | 常駐 | 受信した電文の検証と品質判定（第4章）。計測値・イベント・状態を DbWriter へ、request/ack を RequestTracker へ渡す |
| DeviceRegistry | メモリ上の状態 | 機器ごとの online・offline・不明、boot\_id、チャネルの周期、最新値、出力（level・owner）、重複排除の窓 |
| DbWriter | 常駐 | 計測値は1秒または500件ごとに1トランザクションで書く。それ以外の書き込み（要求・保持・スケジュール・通知）も同じタスクで直列に行う |
| RequestTracker | 常駐 | 要求の送信・再送・期限（第6章） |
| HoldManager | 常駐 | 保持の送り直しと終了（第6章） |
| ScheduleLoop | 常駐 | スケジュールの発火と区間の送り直し（第7章） |
| Notifier | 常駐 | 通知条件の判定・抑制・送信・再送（第9章） |
| Maintenance | APScheduler | 集約（毎分・毎時）、保持期間の削除と incremental\_vacuum（毎日3時）、stale の判定（5秒ごと） |
| ReportJob | APScheduler | 日次（毎朝6時）・週次（月曜6時）。スレッドプールで実行 |

### パッケージ構成

```text
src/envmgr/
  cli.py            app04 serve / --contract-scenario / seed-history / user / token
  config.py         Settings（pydantic-settings）
  lifecycle.py      lifespan：起動と停止の順序（第3章）
  domain/           入出力を持たない規則（時刻は引数で受ける）
    quality.py  requests.py  holds.py  schedules.py  stats.py  notify_rules.py  boot.py
  adapters/
    mqtt/           MqttLink、送信の上限
    db/             モデル、リポジトリ、DbWriter、Alembic の env
    notify/         discord.py  smtp.py
    system/         BootRecord（印と OS の boot_id）、プロセスロック
  services/         Ingestor  DeviceRegistry  RequestTracker  HoldManager  ScheduleLoop
                    Notifier  Maintenance  Reports  Analytics
  web/
    app.py          create_app(settings, container)
    routers/        api_*.py（/api/v1）  pages.py（画面）  partials.py（htmx の部分）
    auth.py  csrf.py  problems.py（RFC 9457）
    templates/  static/（htmx・plotly.min.js を同梱、CDN を使わない）
  sim/history.py    過去データの一括生成（FR-13）
migrations/          Alembic
external/iot-common-spec/   submodule（v0.2.7）
```

- 層は router → service → repository／adapter。service と repository は Protocol でつなぎ、単体テストではインメモリ実装に替える
- domain は純粋な関数と dataclass だけで、`now` を引数に取る。時刻に関わる判定はすべてここに置き、決定的に試験する

## 3. 起動と停止

起動ごとに state(online) → BOOT を1回だけ発行し、reset\_reason は作品03と同じく「正常停止の印」と「OS の boot\_id」で決める。

### 起動の順序（lifespan）

1. 設定を読み、検証する。誤りがあれば起動しない（NFR-08）
2. 状態ディレクトリのロックファイル `app04.lock` に `fcntl.flock(LOCK_EX | LOCK_NB)` を掛ける。取れなければ「別の app04 が動いている」とログに出して終了コード 1 で止まる
3. DB を開き、Alembic の版を確かめる。未適用の移行があれば終了コード 2 で止まり、**正常停止の印は消さない**（OQ-10。適用は `app04 db upgrade`）
4. BootRecord を読み、reset\_reason を決める（下の表）。印は読んだら消して fsync する
5. 前回の起動で active のまま残った保持を ended（restarted）にする（D1）
6. boot\_id（16進小文字8桁）を作り、EnvelopeBuilder と SeqCounter を用意する
7. DbWriter を起動し、集約を集計し直す（OQ-7、第5章）。購読の直後に届く電文も保存できるよう、書き込みは MQTT より先に動かす
8. MqttLink を起動する：LWT（state offline、retain、seq は進めずに peek の値）を登録して接続 → state(online、retain）→ event BOOT を1回 → 購読
9. Ingestor・RequestTracker・HoldManager・ScheduleLoop・Notifier・定期処理を起動する

- 再接続では state(online) を出し直すが、BOOT は出さない（第0章、#58）
- 接続できない間も画面と API は保存済みのデータで動く（NFR-09）。BOOT は最初の接続に成功したときに1回だけ出す

* 手順 1〜4（設定・ロック・DB の版の確認・起動要因の判定）は lifespan の中でなく、uvicorn を起動する前に `app04 serve` が行う。lifespan で失敗すると uvicorn の終了コードが 3 になり、「取れなければ 1」を守れないため（P1 で変更）。契約シナリオは一時ディレクトリを状態ディレクトリに使う

### 停止の順序

1. 新しい要求の受付を止める（API は 503）
2. ScheduleLoop・HoldManager を止める（release は送らない。保持はリースの期限で戻る）
3. RequestTracker を止め、未完了の要求はそのまま残す（次の起動で pending のものは failed（gateway\_timeout）にする）
4. DbWriter の待ち行列を書き切る
5. 未通知の DATA\_DROPPED があれば出し、state(offline、retain）を発行して切断する
6. 正常停止の印を書いて fsync する。最後にロックを外す

### reset\_reason の判定（D2）

上から順に当てはめる。作品03 v0.9.6 の表（作品03 詳細設計 第4章、`ResetReason.h`）と同じ値・同じ順番（OQ-5）。

| 前回の印 | 前回の OS の boot\_id | いまの OS の boot\_id | reset\_reason | platform\_reason |
| --- | --- | --- | --- | --- |
| ある | — | — | software | clean\_shutdown\_marker |
| ない | 読めない（空・壊れている・通常ファイルでない・印の有無が読めない） | — | unknown | record\_unreadable |
| ない | 無い（初回） | — | power\_on | no\_previous\_record |
| ない | ある | 読めない | unknown | os\_boot\_id\_unreadable |
| ない | ある | 前回と同じ | watchdog | same\_os\_boot |
| ない | ある | 前回と違う | power\_on | new\_os\_boot |

- OS の boot\_id は Linux では `/proc/sys/kernel/random/boot_id`、macOS では `sysctl -n kern.boottime` の文字列。取れないときは os\_boot\_id\_unreadable（unknown）
- 印と OS の boot\_id のファイルが壊れていても起動は止めず、warning をログに出して record\_unreadable（unknown）とする
- 判定は `domain/boot.py` の純粋な関数、ファイルの読み書きは `adapters/system/boot_record.py`。OS の boot\_id の取得は注入できるようにし、テストでは固定値を渡す
- platform\_reason の値は作品03に合わせる（結合テスト S4b と同じ観点で確かめられる）

* 区別できないこと（作品03と同じ）：正常に止めてから OS を再起動すると software になる。起動の途中（手順4より後）で失敗すると印が書かれず、次の起動は同じ OS なら watchdog になる。移行の不足だけは手順3を先にして避ける（OQ-10、README の既知の制約）

## 4. 取り込みとデータ品質

受信した電文は下の順で判定し、捨てたものも理由ごとに数えて /health に出す（共通仕様 第5章）。判定は iotspec の関数（`schema.validate`・`dedup.SeqDedupWindow`・`dedup.exempt_from_seq_checks`・`quality.*`）をそのまま使う。

### 購読

- `iot/v1/{site}/+/telemetry`・`+/event`・`+/state`（QoS 1）と `iot/v1/{site}/app-01/request/ack`。cmd と cmd/ack は購読しない
- 自分の電文（device\_id が app-01）は判定の対象にしない

### 判定の順序

1. JSON として読めない → 捨てる（`json_invalid`）
2. Schema 違反・未知の schema → 捨てる（`schema_invalid`）
3. トピックの device\_id・kind とエンベロープが合わない → 捨てる（`topic_mismatch`）
4. `status: offline` の state → 重複・欠損・遅延の判定から外し、必ず受け入れる
5. 重複（device\_id, boot\_id, kind, seq。発信元・kind ごとに直近1,024個）→ 捨てる（`duplicates`）
6. 欠損：同じ boot\_id 内の seq の飛びを数える（`gaps`）。値は捨てない
7. 時刻ずれ：`ts_source: device` で受信時刻との差が±5分超 → ts を受信時刻に置き換え、元の ts を `orig_ts` に残す（`clock_skew`）
8. 遅延到着：ts が受信時刻より周期の3倍超（5分以内）過去 → 時系列には保存し、最新値は更新しない（`late`）
9. 通ったものを種類ごとに処理する（下の表）

| kind | 処理 |
| --- | --- |
| telemetry | readings\[\] を1件ずつ DbWriter へ（quality も保存）。actuators\[\]（id・level・owner）は DeviceRegistry と latest\_actuators を更新。telemetry の `device_state` は機器の状態欄に出す |
| event | events へ保存。Notifier に渡す |
| state | DeviceRegistry の status・boot\_id・mode・channels（period\_ms）・actuators（min・max・max\_on\_s）・bridged\_by を更新し、devices へ保存。online→offline・offline→online の切り替わりを Notifier に渡す |
| request/ack | RequestTracker に渡す（DbWriter を経ずに即時に処理） |

### 機器の状態

| 表示 | 条件 |
| --- | --- |
| online | 最新の state が online で、bridged\_by が無いか、bridged\_by の機器が online |
| offline | 最新の state が offline（LWT・正常終了・作品03が代わりに出したもの） |
| 不明 | bridged\_by の機器（gw-01）が offline。または state を一度も受けていない |

- 不明の機器の値は表示するが「状態不明」の印を付け、分析・通知の判定には使わない
- stale：チャネルの最終更新から period\_ms の3倍を超えたら「更新停止」。period\_ms は state の channels\[\] から取り、まだ無ければ `profiles/{device_id}.yaml`。判定は Maintenance が5秒ごとに行い、stale に変わった回数を数える（`stale_transitions`）
- `quality: fault` の値は保存し、グラフでは別色の印、統計からは除く
- UPSTREAM\_LOST は次の UPSTREAM\_RESTORED までを1回の断としてまとめて表示・通知する（#54）

### 件数の公開

/health に起動からの累積を出す：`json_invalid`・`schema_invalid`・`topic_mismatch`・`duplicates`・`gaps`・`clock_skew`・`late`・`stale_transitions`・`queue_dropped`。CLOCK\_SKEW は MQTT に発行しない（共通仕様 v0.2.8 #65）。時刻ずれは件数に加えて clock\_skew\_findings に記録する（同一機器1時間に1行）。gw-01 自身の時刻ずれは作品03には判定できないので、作品04の記録と画面（第8章）で見えるようにする。

## 5. 保存と集約

SQLite（WAL、`synchronous=NORMAL`、`busy_timeout=5000`、`auto_vacuum=INCREMENTAL`、`foreign_keys=ON`）。時刻は UTC のミリ秒（INTEGER、Unix エポック）で持ち、表示と日付の区切りだけ Asia/Tokyo にする。定義は SQLAlchemy のモデル、移行は Alembic。

### テーブル

| テーブル | 主な列（主キー） | 保持 |
| --- | --- | --- |
| readings\_raw | (device\_id, channel, ts), value, quality, unit, orig\_ts, received\_at, boot\_id | 7日 |
| readings\_1m・readings\_1h | (device\_id, channel, bucket\_ts), count, sum, sumsq, min, max, fault\_count | 90日・2年 |
| latest\_readings | (device\_id, channel), ts, value, quality, unit, received\_at | 最新のみ |
| latest\_actuators | (device\_id, actuator\_id), level, owner, ts | 最新のみ |
| devices | (device\_id), status, boot\_id, mode, bridged\_by, channels(JSON), actuators(JSON), last\_state\_at, last\_seen\_at | 無期限 |
| events | (msg\_id), device\_id, boot\_id, seq, code, severity, detail(JSON), ts, received\_at | 1年 |
| requests | (request\_id), origin（manual／hold／schedule／approval）, kind, target, op, args(JSON), lease\_s, schedule\_id, planned\_at, hold\_id, status, reason, cmd\_id, attempts, first\_sent\_at, last\_sent\_at, accepted\_at, finished\_at, late\_status, created\_by | 1年 |
| holds | (id), target, actuator\_id, level, lease\_s, started\_at, until, status（active／ended）, end\_reason, created\_by | 1年 |
| schedules | (id), name, enabled, mode（pulse／window）, trigger(JSON), action(JSON), skip\_if(JSON), updated\_at | 無期限 |
| schedule\_runs | (id), UNIQUE(schedule\_id, planned\_at), result, request\_id, detail | 1年 |
| schedule\_run\_renewals | (run\_id, planned\_at), request\_id, result | 1年 |
| notifications | (id), channel, dedupe\_key, kind, title, body, created\_at, sent\_at, attempts, status | 1年 |
| reports | (id), kind（daily／weekly）, period\_start, period\_end, path, created\_at | 2年 |
| users・api\_tokens | ハッシュのみ（第8章） | 無期限 |

- readings\_raw の主キーが重なる値（同じ時刻）は先着を残し、件数を数える
- 欠損区間は保存せず、グラフで点の間隔が周期の3倍を超えたら線を切る（seq の欠番の件数は gaps で数える）

* clock\_skew\_findings：(id), device\_id, kind, ts, received\_at, skew\_ms, detected\_at。同一機器1時間に1行（それ以外は件数だけ）、保持1年（v0.2.8 #65）

### 書き込み経路

- Ingestor → 有界の待ち行列（20,000件）→ DbWriter。計測値は1秒または500件ごとに1トランザクションで readings\_raw と latest\_readings を書く。最新値は遅延到着の値で上書きしない
- 待ち行列があふれたら古い telemetry から捨て、event と state は残す（`queue_dropped`）
- 計測値以外の書き込み（要求・保持・スケジュール・通知）は `DbWriter.submit(op)` で同じタスクに直列に入れ、結果を Future で返す。SQLite の書き手を1つに保つ
- 書き込みに失敗したらバッチ単位で3回まで再試行し、続けて失敗したら通知する

* 捨てたら app-01 名義の event DATA\_DROPPED（warning、detail は {source: "db\_writer", count: 前回の通知から捨てた件数}）を60秒ごとにまとめて1件出す。捨てていない間は出さない。切断中に捨てた分は再接続後に出す。停止時は state(offline) の前に未通知の分を出す（共通仕様 第6章、OQ-6。detail の形は v0.2.9 #66・#69、OQ-11）

### 集約と保持

| 処理 | 時刻（Asia/Tokyo） | 内容 |
| --- | --- | --- |
| 1分集約 | 毎分5秒 | 直前の10分を readings\_raw から集計し直して upsert（遅延到着も拾う）。quality fault は count に入れず fault\_count に数える |
| 1時間集約 | 毎時5分 | 直前の2時間を readings\_1m から集計し直して upsert |
| 保持期間の削除 | 毎日3時 | 保持を過ぎた行を削除し、`PRAGMA incremental_vacuum` |

- 平均 = sum / count、標準偏差 = sqrt(sumsq / count − 平均²)（母標準偏差）。長い期間も集約から正確に出す
- 想定構成（約10チャネル、1〜10秒周期）で readings\_raw は7日で約400万行。2年運用で DB 2GB 以内（NFR-03）は P6 で実測する

* 起動時の集計し直し（OQ-7）：readings\_1m は最後の区間の10分前から今までを raw から（raw の保持期間7日より前は除く）、readings\_1h は最後の区間の2時間前から 1m で集計し直す。10分を超える停止でも集約が漏れない

## 6. 要求と保持

すべての操作は request として作品03に送り、受けるかどうかは作品03が決める。作品04が自分で断るのは、gw-01 が offline と分かっているときと MQTT につながっていないときだけ。

### RequestTracker の状態と時刻

| 状態 | 入るとき | 出るとき |
| --- | --- | --- |
| pending | 登録して最初に発行した | 最初の request/ack を受けた。応答がなければ5秒ごとに同じ request\_id・同じ payload で再送（最大3回、エンベロープは新しく作る）。最初の送信から20秒で failed（gateway\_timeout） |
| accepted | accepted（cmd\_id 付き）を受けた | done／failed を受けた。受理から60秒で failed（gateway\_timeout） |
| done・failed・rejected | 終端 | 動かない |

- request/ack を一度でも受けた request\_id は再送しない（契約 `ack_tracking`）
- 最初の応答が done／failed／rejected でもそのまま終端にする（重複に対して作品03が現在の状態を返すため）
- 自分が gateway\_timeout にしたあとで作品03の結果が届いたら、status は変えず `late_status` に残し、画面に「後から done を受信」と出す
- gw-01 が state で offline と分かっているとき、または MQTT につながっていないときは、送らずに failed（gateway\_timeout、detail に理由）。gw-01 の state を受けていない（不明）ときは送る
- 対象の機器が offline・不明でも API からは送る（判断は作品03、rejected（target\_offline）が返る）。画面は操作ボタンを無効にする
- 起動時に pending・accepted のまま残った要求は failed（gateway\_timeout、detail: restarted）にする
- 送信は kind ごと平均10件／秒・瞬間50件／秒の内に抑える（超える分は待たせる）
- 時刻の判定は `domain/requests.py` の純粋な関数 `next_action(state, now)` に置き、RequestTracker は次の期限まで待つだけにする

### 画面での結果の表示

| 結果 | 表示 |
| --- | --- |
| done | 「実行しました」。limited なら「安全制約により {applied} で実行」（失敗扱いにしない）。request/ack の done に limited: true があれば表示し、applied（例 {level: 800}）を画面の単位で出す。無ければ「丸められたかは分からない」として「実行しました」（v0.2.9 #67、OQ-12。v0.9.1） |
| rejected | 理由を日本語で（例：target\_offline →「機器が offline です」、lower\_priority →「より優先度の高い制御中です」） |
| failed | 「実行を確認できませんでした」と理由。横に telemetry の現在の出力（level・owner）を並べる（#62） |

理由の文言（OQ-15。`src/envmgr/web/texts.py`）。rejected は「受け付けられませんでした（理由）」、failed は「実行を確認できませんでした（理由）」の形で出す。

| reason・detail | 文言 |
| --- | --- |
| unsafe | 安全のため実行できません（EMERGENCY 解除の承認では「条件が回復していません」） |
| invalid\_arg | 値が正しくありません |
| unknown\_op | 対応していない操作です |
| unknown\_target | 機器または出力が見つかりません |
| expired | 指令の期限が切れました |
| busy | 機器が別の処理をしています |
| internal | 機器またはゲートウェイの内部エラーです |
| not\_permitted | 許可されていない操作です |
| lower\_priority | より優先度の高い制御中です |
| target\_offline | 機器が offline です |
| emergency\_mode | 緊急モード（EMERGENCY）中です |
| gateway\_timeout | ゲートウェイ（gw-01）から結果が届きません |
| 応答なし（20秒） | ゲートウェイ（gw-01）から応答がありません |
| 受理後に結果なし（60秒） | 受理のあと、結果が届きません |
| MQTT 切断中 | MQTT につながっていないため、送っていません |
| gw-01 offline | ゲートウェイ（gw-01）が offline のため、送っていません |
| 再起動 | 結果を待つ間に作品04が再起動しました |
| 遅れて届いた結果 | 後から結果（実行／拒否／未確認）を受信しました |

知らない reason は値をそのまま出す。

### 保持（HoldManager、D1）

1. 開始：holds に active で登録し、開始時刻 t0 に最初の request（origin hold、kind manual、set\_actuator、lease\_s 60、新しい ULID）を送る
2. 更新：t0 + k×20秒（k = 1, 2, …）ごとに新しい ULID で同じ内容を送る。時刻は現在時刻からでなく t0 から計算し、ずれを溜めない。前の更新の応答を待たずに送る
3. 終了：下の表。終わったら更新を送らない
4. 同じ出力に新しい保持を始めたら、古い保持は ended（superseded）にして release は送らない

| 終了のきっかけ | end\_reason | release を送るか | 通知 |
| --- | --- | --- | --- |
| 利用者が解除 | released | 送る（origin hold、op release、args.id） | しない |
| 保持時間が終わった | expired | 送らない（リースの期限で戻る。最大 60秒） | しない |
| 更新が rejected・failed | rejected・failed | 送らない | する |
| 作品04の停止・再起動 | restarted | 送らない | しない |

- 保持時間は 15分／1時間／指定時刻まで（上限24時間）。画面には「作品04が止まると最大60秒で戻ります」とだけ出し、lease\_s は見せない
- 保持しない単発の操作（例：給水20秒）は、lease\_s = 動かす秒数（1〜600）の request 1件
- 24時間保持しても要求は4,320件、3秒に1件以下で送信の上限に届かない

* 保持が終わったら（どの end\_reason でも）、その保持の応答待ちの set\_actuator は再送をやめ、結果だけを期限まで待つ（OQ-13。受けた応答の扱いと20秒・60秒の期限は変えない）
* 保持中の出力への単発・set\_actuator・release は作品04が断る（OQ-14）。API は 409（type `/problems/hold-active`、解除は `DELETE /holds/{id}` と案内）、画面は「単発」を無効にする。新しい保持はこれまでどおり superseded

### EMERGENCY 解除の承認（D8）

- gw-01 の mode が EMERGENCY のときだけ /control に承認ボタンを出す。操作権限が要り、確認ダイアログを経る
- request：origin approval、kind manual、target gw-01、op set\_mode、args.mode NORMAL
- done なら「解除しました」（SYSTEM\_MODE\_CHANGED を待って表示を更新）、rejected（unsafe）なら「条件が回復していません」

## 7. スケジュール

スケジュールは「単発（pulse）」と「区間（window）」の2種類。どちらも request\_id を `iotspec.ids.schedule_request_id(schedule_id, planned_at)` で決定的に作り、planned\_at は計算で決めた予定時刻ちょうど（UTC、ミリ秒、末尾 Z）にする。

### 定義

```json
{"name": "朝の給水", "enabled": true, "mode": "pulse",
 "trigger": {"days": ["mon","tue","wed","thu","fri","sat","sun"], "at": "07:00"},
 "action": {"target": "mcu-cpp-01", "actuator": "pump", "level": 1000, "duration_s": 20},
 "skip_if": [{"device": "mcu-cpp-01", "channel": "soil", "op": ">=", "value": 60}]}

{"name": "平日の照明", "enabled": true, "mode": "window",
 "trigger": {"days": ["mon","tue","wed","thu","fri"], "start": "18:00", "end": "22:00"},
 "action": {"target": "mcu-cpp-01", "actuator": "led_grow", "level": 700}}
```

- 時刻は Asia/Tokyo。window は日をまたがない（start < end）。pulse の duration\_s は 1〜600（= lease\_s）
- skip\_if は実行直前の最新値で判定し、値が stale・fault・不明なら「判定できない」として見送らずに送る（可否は作品03が決める）。見送ったら result skipped（skip\_if）

### ScheduleLoop

- 有効なスケジュールごとに APScheduler の `CronTrigger` で次の予定時刻を求め、いちばん近い予定まで待つ。待ちは時計を注入し、テストでは VirtualClock を進めて発火させる
- 発火：schedule\_runs に (schedule\_id, planned\_at) を先に挿入する。一意制約で失敗したら実行済みとして何もしない。挿入できたら skip\_if → request を登録して送る
- 編集・無効化したら次の予定を計算し直す。実行中の window はその回の終わりまで元の内容で続ける（無効化・削除はその場で止める）

### window の送り直し

- lease\_s は60秒。開始時刻 S から planned\_at = S + k×20秒（k = 0, 1, …、S + k×20秒 < 終了時刻 E）ごとに request を送る。k = 0 が schedule\_runs、k ≥ 1 が schedule\_run\_renewals
- 終了時刻 E に release を planned\_at = E の決定的な request\_id で送る（最後のリースが E を過ぎて最大60秒残るため）
- 途中の request が rejected・failed になっても、次の送り直しは続ける（より優先度の高い制御が終われば、その後の送り直しで取り戻せる）。結果はそれぞれの行に残す

### 停止中に過ぎた予定と再起動

| 場合 | 扱い |
| --- | --- |
| pulse を予定時刻から60秒以内に拾った | 実行する（planned\_at は予定時刻のまま） |
| pulse の予定時刻から60秒を過ぎた | 実行せず skipped（missed）を記録。たまった分をまとめて実行しない |
| 再起動したとき window の区間内だった | 次の送り直しの時刻（S + k×20秒 ≥ 現在）から続ける。schedule\_runs の行がなければ result resumed で作る |
| 同じ予定が並行で二度発火した | 一意制約で一方だけが送る。万一送っても request\_id が同じなので作品03が弾く |

- window の再開は「区間は状態であり、その間は出力を保つ」という扱い。pulse の「過ぎた予定は実行しない」とは分ける
- 単体テストで「同じ予定を並行で2回発火させても要求は1回」「停止中に過ぎた pulse は実行されない」「再起動しても window の request\_id は同じ」を確かめる

### P4 で決めた細部（OQ-16〜21）

- **skip\_if が複数**（OQ-16）：どれか1つが成立したら見送る。判定できない条件（stale・fault・不明）は成立しないものとして扱う。条件は4つまで
- **実行中の window の編集**（OQ-17）：元の回の終わり E より後に始まる予定から新しい内容にする。元の回と重なる予定は始めず、記録もしない
- **無効化・削除で送る release の planned\_at**（OQ-18）：まだ送っていない次の送り直しの時刻（S＋k×20秒、E を超えない）。止めた回は有効に戻しても途中から再開しない
- **window の途中からの開始**（OQ-19）：区間の途中で作成・有効化したときは次の開始まで待つ。停止中に区間が丸ごと過ぎたときは、起動時に schedule\_runs へ skipped（missed）を残す（対象は直近7日、送信はしない）
- **window が終わったあとの再送**（OQ-20）：OQ-13 と同じ。E・無効化・削除で終わったら、その回の応答待ちの set\_actuator は再送をやめ、結果だけを期限まで待つ
- **画面の細部**（OQ-21）：結果の文言は `texts.py`、名前は64文字まで、ダッシュボードの小グラフは1分ごとに描き直す
- そのほか P4 の実装で加えたもの：schedule\_runs に action・ends\_at・ended\_at、スケジュールの ID は使い回さない（request\_id の重なりを避ける）、発火は最初の MQTT 接続のあとに始める

## 8. 画面・API・認証

画面と API は同じ service を呼ぶ。画面は Jinja2 で HTML を作り、htmx のポーリングで部分だけ更新する（D6）。htmx と plotly.min.js は static に同梱し、CDN を使わない。

### 画面の更新

| 画面 | 更新 | 追加の決め事 |
| --- | --- | --- |
| / ダッシュボード | 最新値カード・機器・モード・イベントを5秒ごと（`hx-trigger="every 5s"`） | MQTT 切断中は「データ更新停止中（最終受信：時刻）」の帯。stale は「更新停止」、fault は「センサー故障」、不明は「状態不明」の印 |
| /charts | 操作時のみ | 粒度の自動選択：6時間以下 raw、48時間以下 1m、それより長ければ 1h。選んだ粒度の保持期間が期間の始まりまで届かなければ、届く粒度まで上げる（OQ-8。/stats も同じ。応答に使った粒度を入れる）。周期の3倍を超えた間隔で線を切る |
| /analytics | 操作時のみ | 第9章 |
| /control | 出力カードを5秒ごと、要求の経過を終端まで1秒ごと | 終端状態の部分は HTTP 286 を返して htmx のポーリングを止める。出力ごとに「単発」「保持」「解除」、保持中は残り時間。対象が offline・不明、MQTT 切断中はボタンを無効化 |
| /schedules | 操作時のみ | 次回の予定時刻と実行履歴（window は送り直しの件数と失敗数） |
| /events・/reports・/settings | 操作時のみ | /settings は通知先・表示用しきい値・API トークン（管理者のみ） |

- 幅360px で崩れないように、カードは1列に折り返す（NFR-10）

* 時刻ずれ：ダッシュボードの機器欄に、直近24時間に時刻ずれを検知した機器の最終の skew を出す。gw-01 を含み、作品04の記録（clock\_skew\_findings）から作る
* /events の CLOCK\_SKEW（作品03が発行）は code・severity・時刻・detail.device\_id（ずれた機器）と detail.ts（元の時刻）から、機器とずれの大きさ（受信時刻 − ts）を出す。DATA\_DROPPED は source と count（期間内の合計を、発行元と source ごとに「少なくとも N 件」と別の表に出す）、DEVICE\_OFFLINE・DEVICE\_ONLINE は device\_id を出す（v0.2.9 #66、OQ-4・11・25。v0.9.1）

### REST API（/api/v1）の追加・詳細

基本設計 第5章の表に加えるものと、形を決めるもの。

| メソッド | パス | 内容 | 権限 |
| --- | --- | --- | --- |
| POST | /requests | 本文 {target, op, args, lease\_s?}。202 と request\_id・Location。gw-01 offline・MQTT 切断でも 202 を返し、状態は failed | 操作 |
| GET | /actuators | 出力ごとの level・owner・時刻、保持中なら hold | 参照 |
| POST・GET | /holds | 保持の開始 {target, actuator, level, until}・一覧 | 操作／参照 |
| DELETE | /holds/{id} | 保持の解除（release を送る） | 操作 |
| POST | /system/approve-normal | EMERGENCY 解除の承認（D8） | 操作 |
| GET | /health | DB・MQTT・最終受信時刻・品質の件数・boot\_id・reset\_reason・版 | 認証不要 |

- エラーは RFC 9457（`application/problem+json`、type は `/problems/{種類}`）。時刻はタイムゾーン付き ISO 8601。一覧はカーソル（不透明な文字列）で上限100件
- OpenAPI は /api/v1/openapi.json、画面は /api/docs（参照権限）

### 認証と権限

| 項目 | 決め事 |
| --- | --- |
| 役割 | viewer（参照）・operator（参照＋操作）・admin（＋設定・ユーザー・トークン） |
| 画面 | ログインのセッション（署名付き Cookie、HttpOnly、SameSite=Lax、12時間）。パスワードは Argon2id |
| API | `Authorization: Bearer` のトークン。DB には SHA-256 のハッシュだけ。トークンに役割を付ける |
| CSRF | セッションでの変更系は、セッションに持つトークンと `X-CSRF-Token` ヘッダー（htmx は `hx-headers`）の一致を検査。Bearer の API は対象外 |
| ログインの試行 | 同じユーザー名で5回失敗したら15分拒否 |
| 初期ユーザー | `app04 user create --role admin`（パスワードは標準入力から） |

## 9. 分析・レポート・通知

pandas は分析とレポートだけで使い、同期の読み出し専用エンジンで `asyncio.to_thread` の中で実行する。取り込み経路では使わない。

### 分析（FR-05）

- 期間の平均・最大・最小・標準偏差は、期間に応じた集約テーブル（第8章の粒度）の count・sum・sumsq・min・max を合わせて出す。fault の値は含めない
- しきい値超過時間：「1分平均がしきい値を超えた分数」と定義する（90日を超える期間は1時間平均で数え、画面にそう書く）。しきい値は /settings の表示用の値
- 前日比・前週比：同じ長さの直前の期間との差（平均の差と変化率）
- CSV：`/readings/export` は UTF-8（BOM 付き、Excel 向け）、列は ts（JST）・device\_id・channel・value・quality、または集約の列。ストリーミングで返す

### レポート（FR-10・11、D5）

| 種類 | 時刻（JST） | 対象 | 内容 |
| --- | --- | --- | --- |
| 日次 | 毎朝6:00 | 前日 0:00〜24:00 | チャネルごとの統計、グラフ（1分集約）、しきい値超過時間、イベント一覧（warning 以上）、要求とスケジュールの結果の件数 |
| 週次 | 月曜6:00 | 前週 月〜日 | 日別の推移（1時間集約）、前週比、イベントの件数 |

- HTML を `data_dir/reports/YYYY/` に保存し、画面から配信する。Plotly は `/static/plotly.min.js` を参照（レポートに埋め込まない）
- 印刷用 CSS（A4 縦、グラフの改ページを避ける）を付け、ブラウザの印刷で PDF にできるようにする
- 生成は同じ期間で何度実行しても同じ結果（定形の入力で定形の HTML）。停止中で生成し損ねたものは起動時に直近7日分まで生成し直す。生成後に通知する

### 通知（FR-08、D4）

| 条件 | dedupe\_key | 復旧の通知 |
| --- | --- | --- |
| severity warning 以上の event | event:{device\_id}:{code} | 対になる復旧コード（共通仕様 第6章）を受けたとき |
| 機器の offline が5分続いた | offline:{device\_id} | online に戻ったとき |
| 要求の failed・保持の異常終了 | request:{target}:{actuator} | なし |
| レポートの生成 | report:{kind}:{period} | なし |

- 同じ dedupe\_key は30分抑制する。復旧は元の通知を送ったときだけ出す
- 状態が「不明」の機器の通知は出さず、gw-01 の offline の通知にまとめる
- 送信はチャネルごとに Discord（Webhook、httpx）とメール（aiosmtplib、STARTTLS）。失敗したら 10秒・60秒・300秒で再送し、尽きたら failed を記録して画面に出す
- 両方 off のときも通知は notifications に記録し、/events で見られる

* 抑制が明けたときに異常が続いていれば、もう一度知らせる（OQ-22 (1)。復旧を送っても抑制は解かない。しきい値の近くで揺れたときに通知が続かないようにするため）
* event の dedupe\_key は event:{device\_id}:{code}:{対象}。対象は detail の channel（THRESHOLD\_EXCEEDED など）、DEVICE\_OFFLINE・DEVICE\_ONLINE は対象の機器。無ければ省く（OQ-22 (2)）
* 通知の履歴は `GET /api/v1/notifications`（viewer 以上、カーソル）で参照できる。通知の設定と API トークンは画面とコマンドだけで、API にはしない（OQ-24。トークンでトークンを発行できると、漏れたときの影響が広がる）
* 文言・送信の上限10秒・CSV の形・レポートの作り直しなどの細部は、リポジトリの open-questions OQ-23 の13項目のとおり（P5 の仮実装を採る）
* 丸ごと過ぎた window の missed は、起動時だけでなく動作中（OS のスリープなど）にも残す（OQ-19 を P5 で広げた）

- 対象の取り方（P6）：channel は event のトップレベルの `channel` を先に見て、無ければ detail.channel。DEVICE\_OFFLINE・DEVICE\_ONLINE の機器は detail.device\_id（v0.2.9 #66 で必須になった。OQ-25）
- 抑制中の再発の記憶はメモリーだけに持つ。抑制の途中で再起動するとその再発は知らせない（README の既知の制約）

## 10. 設定と運用

設定は pydantic-settings（接頭辞 `APP04_`）で読み、誤りがあれば起動しない。秘密は環境変数か systemd の `LoadCredential`（`$CREDENTIALS_DIRECTORY` を secrets\_dir にする）で渡し、リポジトリに入れない。

### 主な設定

| 項目 | 既定 | 内容 |
| --- | --- | --- |
| `APP04_SITE` | home | トピックの site |
| `APP04_MQTT_URL` | mqtt://localhost:1883 | ユーザー名は app-01 固定 |
| `APP04_MQTT_PASSWORD` | なし（必須） | 秘密 |
| `APP04_DB_PATH` | ./var/app04.db |  |
| `APP04_STATE_DIR` | ./var/state | ロック、正常停止の印、OS の boot\_id |
| `APP04_DATA_DIR` | ./var/data | レポート |
| `APP04_TIMEZONE` | Asia/Tokyo | 表示と日付の区切り |
| `APP04_SESSION_SECRET` | なし（必須） | 秘密、32バイト以上 |
| `APP04_THRESHOLDS_FILE` | なし | 表示用しきい値の YAML |
| `APP04_NOTIFY_DISCORD_URL`・`APP04_NOTIFY_SMTP_*` | なし（off） | 秘密。設定があるチャネルだけ有効 |
| `APP04_PROFILES_DIR` | submodule の profiles | 周期の既定値 |

### コマンド（`app04`）

| コマンド | 内容 |
| --- | --- |
| `app04 serve` | アプリを起動（uvicorn、1ワーカー、--host・--port） |
| `app04 --contract-scenario` | 契約テスト用の動き（第11章） |
| `app04 db upgrade` | Alembic の移行を適用 |
| `app04 user create・token create` | 初期ユーザーと API トークン |
| `app04 seed-history --days N --seed S` | 過去データの一括生成（下） |

### 動かし方

- 開発・デモ：`docker compose up` で Mosquitto（共通仕様の deploy/mosquitto の設定と ACL）、iotspec-sim（mcu-cpp-01・gw-01 簡易版の代役。簡易版が request/ack を返す）、app04 が立ち上がる
- 実機：systemd のユニット（専用ユーザー app04、`ProtectSystem=strict`、`StateDirectory=app04`、`LoadCredential`、`Restart=on-failure`、`TimeoutStopSec=15`）。作るのは実機フェーズだが、ユニットファイルは P6 でリポジトリに置く

* P6 で足したもの：`app04 db check`（systemd の ExecStartPre で移行を確かめる）、`envmgr.sim.live`（v0.9.1 で消し、iotspec-sim の --start now（v0.2.9 #68）に置き換えた）、`make demo-init`、`deploy/systemd/app04.service`（0.0.0.0:8000 で待ち受け、LAN のスマートフォンから見られる。通知の秘密の LoadCredential は使うときにコメントを外す）

### 模擬データ（FR-13）

- リアルタイムのデータは iotspec-sim（共通仕様のシミュレータ）で作る。作品04はシナリオを自前で `sim/scenarios/` に持ち、mcu\_cpp\_01 の代役には7チャネル分の信号を書く（#53）
- 過去データは `app04 seed-history` が DB に直接書く：温度の日周変動（正弦波＋雑音）、照度の昼夜、土壌水分の減少と給水後の上昇。保持の形に合わせ、raw は直近7日、1分集約は90日、1時間集約はそれより前を直接作る。乱数の種を固定すれば同じデータになる

## 11. テスト設計

テストは決定的にする。時刻は注入した Clock で進め、待ちは固定の sleep でなく「条件が成り立つまで（上限付き）」で書く。落ちたテストを xfail にしない。

### レベルごとの作り方

| レベル | 対象 | 時刻と待ち | 外部 |
| --- | --- | --- | --- |
| 単体（tests/unit） | domain の純粋関数、service（インメモリの repository） | VirtualClock。service は `tick(now)` で進める | なし |
| DB（tests/db） | repository・DbWriter・集約・保持・移行 | VirtualClock | 一時ディレクトリの SQLite |
| API（tests/api） | 全エンドポイント、認証・権限・CSRF・Problem Details | time-machine | httpx.AsyncClient、一時 DB、MQTT は偽物（FakeLink） |
| MQTT 結合（tests/integration、`-m mqtt`） | 取り込み→保存→API、要求→ack→状態、起動時の BOOT | 条件待ち（`wait_until(pred, timeout)`） | Docker の Mosquitto、iotspec-sim の代役 |
| 契約 | `iotspec-contract --role app-01` | キットに任せる | Mosquitto |
| 性能（P6、`-m perf`） | 毎秒200件の取り込み、参照 API の p95、1年分のデータでのグラフ | 実時間 | Mosquitto |
| 画面（P6、`-m e2e`） | ログイン、ダッシュボード、操作と経過、幅360px | Playwright の自動待ち | 起動したアプリ |

- 既定の `uv run pytest` は単体・DB・API だけを動かす。mqtt・perf・e2e はマーカーで分け、CI では Mosquitto を docker compose で起こして mqtt と契約を回す
- カバレッジ（行）は P5 までは 80%、P6 で 85% 以上（NFR-05）

### 契約シナリオ（`app04 --contract-scenario`）

通常の起動と同じ順序（state(online) → BOOT）で接続し、一時 DB を使って次の操作を自動で行う。契約の観測時間（既定30秒）に収める。

| 時刻（接続から） | 操作 | 確かめるチェック |
| --- | --- | --- |
| 0秒 | state(online) → BOOT | boot\_after\_online |
| 1秒 | 手動 request A（mcu-cpp-01、fan\_main 300、lease\_s 9） | request\_schema、retransmission（相手役は最初の request\_id に応答しない） |
| 2秒 | 手動 request B（led\_grow 400、lease\_s 9） | request\_schema、ack\_tracking |
| 3秒 | スケジュールの発火（pulse、schedule\_id 1、planned\_at = 3秒の時刻） | schedule\_request\_id |
| 4〜19秒 | 保持（pump、lease\_s 9、3秒ごとに新しい request\_id） | lease\_renewal |

観測の時間のあと、キットが mcu-cpp-01 の役で ts を10分ずらした telemetry を送り、作品04が CLOCK\_SKEW を発行しないことを確かめる（no\_clock\_skew\_event、v0.2.8）。作品04が MQTT に出す event は BOOT と DATA\_DROPPED（あふれたときだけ）で、CLOCK\_SKEW は出さないので、特別な操作は要らない。

- lease\_s 9 は契約シナリオだけの値（通常は60秒）。保持の内部は本番と同じ HoldManager、スケジュールも本番と同じ発火の処理を通す
- 契約の相手役は gw-01 の state を出さないので、gw-01 は「不明」のままで、request は送られる（第6章）
- P1・P2 では `--only` で共通の4チェック（schema・seq\_and\_boot\_id・publish\_rate・boot\_after\_online）と no\_clock\_skew\_event を完了条件にし、P3 で手動と保持のチェック、P4 で全チェックを通す

## 12. フェーズ計画

6フェーズで進め、各フェーズはブランチ `phase-N/…` → PR。マージとタグは io が行う。全フェーズ共通の完了条件は「ruff（check・format --check）、mypy --strict、既定の pytest がすべて合格し、CI が緑」。

1. **P1 骨組み・MQTT の取り込み・BOOT・契約**（v0.1.0）：uv のプロジェクト、submodule（iotspec v0.2.8）、Settings、lifespan、プロセスロック、BootRecord と reset\_reason、MqttLink（LWT・online・BOOT・再接続・送信の上限）、Ingestor と DeviceRegistry（検証と品質判定。保存はまだしない）、/health、契約シナリオの骨組み、docker compose（Mosquitto）、CI。完了条件：契約 `--only` 共通4チェックと no\_clock\_skew\_event が合格
2. **P2 保存とデータ品質**（v0.2.0）：SQLAlchemy と Alembic、DbWriter、全テーブル、集約・保持・incremental\_vacuum、stale の判定、参照 API（devices・readings・latest・events・stats）、seed-history。完了条件：集約の正確さと JST の日付境界、品質の各判定、取り込み→保存→API の MQTT 結合テストが合格。契約は共通4チェックと no\_clock\_skew\_event
3. **P3 要求・保持・画面・認証**（v0.3.0）：RequestTracker、HoldManager、EMERGENCY 解除の承認、操作 API、認証（セッション・トークン・CSRF）、画面（ダッシュボード・グラフ・操作・イベント）。完了条件：要求の時刻の単体テスト、契約 retransmission・ack\_tracking・lease\_renewal と共通4チェックが合格
4. **P4 スケジュール**（v0.4.0）：schedules の CRUD（画面・API）、ScheduleLoop（pulse・window）、skip\_if、二重実行防止、再起動。完了条件：第7章の3つの単体テストと、`iotspec-contract --role app-01` の全チェックが合格
5. **P5 分析・レポート・通知**（v0.5.0）：/analytics と CSV、日次・週次レポート、Notifier（Discord・SMTP）、/settings・/reports。完了条件：抑制と復旧通知・再送、レポートの日付境界のテストが合格
6. **P6 品質ゲートと書類**（v0.9.0）：カバレッジ85%、性能試験（NFR-01〜03を README に載せる）、Playwright、systemd のユニット、README・書類の仕上げ。完了条件：受け入れ基準（MVP）をすべて満たす

P6 のあと、iot-system-integration の P5 で本物の作品04を結合する（D3）。そこで作品04に直しが出たら v0.9.x、結合がそろったら iot-system-integration を v1.0.0 にする。

## 13. 未決事項

リポジトリの docs/open-questions.md に同じ番号で記録し、決まるまでその部分の実装を止める。

| # | 論点 | 推奨 | 状態 |
| --- | --- | --- | --- |
| OQ-1 | CLOCK\_SKEW の発行元 | 04 は MQTT に出さない | 決定（共通仕様 v0.2.8 #65） |
| OQ-2 | 週次レポートの PDF | 実機フェーズで決める | 実機フェーズ |
| OQ-3 | 画面の SSE | ポーリングのまま | 実機フェーズ |
| OQ-4 | 作品03の CLOCK\_SKEW の detail | v0.2.9 で {device\_id, ts} と定める | 決定（v0.2.9 #66〜#69） |
| OQ-5 | reset\_reason の判定表 | 作品03 の6行を採る | 決定（2026-12-12） |
| OQ-6 | あふれたときの DATA\_DROPPED | 共通仕様どおり出す | 決定（2026-12-12） |
| OQ-7 | 停止中の集約漏れ | 起動時に集計し直す | 決定（2026-12-12） |
| OQ-8 | auto の粒度 | 届く粒度まで上げる | 決定（2026-12-12） |
| OQ-9 | iotspec-sim の開始時刻 | 共通仕様に --start now | 決定（v0.2.9 #66〜#69） |
| OQ-10 | 移行忘れの次が watchdog | 版の確認を先に | 決定（2026-12-12） |
| OQ-11 | DATA\_DROPPED の detail | v0.2.9 で {source, count} と定める | 決定（v0.2.9 #66〜#69） |
| OQ-12 | request/ack の limited・applied | v0.2.9 で足し、作品03が cmd/ack から写す | 決定（v0.2.9 #66〜#69） |
| OQ-13 | 保持終了後の再送 | やめる | 決定（2026-12-12） |
| OQ-14 | 保持中の単発・release | 断る（409） | 決定（2026-12-12） |
| OQ-15 | 理由の文言 | 第6章の表 | 決定（2026-12-12） |
| OQ-16 | skip\_if が複数 | どれか1つで見送る、判定できない条件は不成立、4つまで | 決定（2026-12-13） |
| OQ-17 | 実行中の window の編集 | E より後の予定から新しい内容 | 決定（2026-12-13） |
| OQ-18 | 途中で止める release の planned\_at | 次の送り直しの時刻 | 決定（2026-12-13） |
| OQ-19 | window の途中開始、停止中に過ぎた区間 | 次の開始まで待つ、過ぎた区間は skipped（missed） | 決定（2026-12-13） |
| OQ-20 | window 終了後の再送 | OQ-13 と同じくやめる | 決定（2026-12-13） |
| OQ-21 | スケジュール画面の細部 | いまの案 | 決定（2026-12-13） |

| # | 論点 | 推奨 | 状態 |
| --- | --- | --- | --- |
| OQ-22 | 30分の通知抑制で再発や別の異常を見落とす | (1) 明けたとき続いていれば知らせる、(2) key に channel と対象の機器を足す | 決定（2026-12-16） |
| OQ-23 | 分析・レポート・通知の細部13件 | いまの案 | 決定（2026-12-16） |
| OQ-24 | 通知・設定・トークンの REST API | 通知の履歴の参照だけ足す | 決定（2026-12-16） |
| OQ-25 | DEVICE\_OFFLINE・DEVICE\_ONLINE の detail（対象の機器）が共通仕様にない。P6 は detail.device\_id を通知の重複判定に使う（無ければ省く） | v0.2.9 で作品03 の現行の形を定める（OQ-4・OQ-11 と一緒に、event の detail をまとめて定める） | 決定（v0.2.9 #66〜#69） |
| OQ-26 | limited が true で applied が無い done の文言 | 「安全制約により制限して実行しました」 | 決定（2026-12-20） |

共通仕様 v0.2.9（2026-12-18）で、OQ-4・11・25 は #66、OQ-12 は #67、OQ-9 は #68 として決まった。DATA\_DROPPED の count は source ごとの「前回知らせてからの増分」（#69）で、作品04 の db\_writer は今のまま合う。作品04 v0.9.1 で追随する。
