# 作品04 要件定義・基本設計書：スマート環境管理・自動化システム（Python × Raspberry Pi）

Dec 11, 2026 · @io

## 0. 共通仕様 v0.2.7 との対応（第1〜7章より優先）

作品04は共通仕様 v0.2.7 に従う。この章と第1〜7章が食い違うときは、この章を優先する。正は iot-common-spec リポジトリの docs/spec.md・schemas/・CHANGELOG・open-questions で、この章はその要点を作品04の側から並べたもの。

### 作品04に掛かる決定

| 項目 | 共通仕様の定め（根拠） | 作品04で行うこと | 関わる章 |
| --- | --- | --- | --- |
| 起動時の BOOT | MQTT で直接送る機器は、起動ごとに自分の state(online) のあとに BOOT を1回送る（第6章、#58） | 接続後に state(online) → BOOT の順で1回だけ送る。再接続では送らない。reset\_reason は #51 の原則（software は意図した再起動だけ、異常は watchdog）に従う | 4・6 |
| request の再送 | 04→03 は5秒ごとに3回、同じ request\_id で再送。03 は request\_id を1時間覚えて重複を弾く（第4章） | 再送は同じ request\_id。応答がまったくなければ最初の送信から20秒（5秒×4回）、受理のあと最終結果が来なければ受理から60秒で failed（gateway\_timeout） | 6・7 |
| リースの更新 | 要求元が lease\_s/3 ごとに、新しい request\_id で request を送り直して更新する。03 は request から作った指令を更新しない（#59） | 画面の「保持」操作とスケジュールの保持区間の間、lease\_s/3 ごとに送り直す。やめると機器側のリース（既定60秒、上限600秒）が切れて戻る。04 が止まれば制御も手放される | 5・6 |
| スケジュールの更新の request\_id | request\_id は (schedule\_id, planned\_at) から決定的に作る（第4章、#59） | 更新の送信時刻を「予定の開始時刻＋k×(lease\_s/3)」と計算で決め、それを planned\_at として request\_id を作る。今の時刻からは作らない。04 が再起動しても同じ ID になり、重複として弾かれる | 6 |
| failed の意味 | 03 は cmd に expires\_at（最初の送信＋10秒）を付け、TIMED\_OUT は最初の送信＋12秒以後。failed は「期限までに実行を確認できなかった」（#60・#62） | 画面では「実行を確認できませんでした」と表示し、実際の出力を telemetry で確かめて並べて示す。理由 target\_offline（#55）はそのまま記録する | 5・7 |
| 出力の値 | 出力の値は telemetry の actuators\[\]（id・level・owner）にだけ載る。state には min・max・max\_on\_s だけ（第3章） | 出力の現在値と、誰が握っているか（owner）を telemetry から表示する | 5・6 |
| 安全制約による変更 | cmd/ack の limited・applied は、安全制約で値や時間が変えられたことを示す。リースより安全制約が常に優先（第4章） | limited のときは「安全制約により applied の値で実行」と表示する。値が要求と違っても失敗扱いにしない | 5 |
| offline の機器への要求 | offline の機器宛ての request は rejected（target\_offline）。UART の機器は回線断のあと STATE を受けるまで offline（#55・#56） | 対象が offline の間は操作ボタンを無効にする。rejected は理由を表示する | 5・7 |
| bridged\_by | 中継する機器（gw-01）が offline なら、その配下の機器は「不明」として扱う（第5章） | gw-01 が offline の間、mcu-c-01 の状態を「不明」と表示し、判定に使わない | 5・6 |
| 回線断の記録 | 01 は断の間の UPSTREAM\_LOST を回線が戻ってから送り直し、そのあと RESTORED を送る。LOST が2件届くことがある（#54） | 次の RESTORED までの LOST は1回の断としてまとめる | 6 |
| データ品質 | 重複は (device\_id, boot\_id, kind, seq) の直近1,024件、stale は周期の3倍超、時刻ずれは±5分超、offline の state は判定から外す（第5章） | 取り込み時にこの規則で判定し、結果を記録する | 6・7 |
| 送信の上限 | kind ごとに平均10件/秒・瞬間50件/秒、QoS1 の確認待ちは32件まで（第2章） | request の送信をこの上限の内に抑える | 6 |
| 契約テスト | iotspec-contract --role app-01（boot\_after\_online、lease\_renewal ほか）（#58・#64） | フェーズの完了条件に入れる | 7 |

### 第1〜7章の読み替え

- 第6章「要求の流れ」：手順3の done／failed に、limited（安全制約で変更）を加える。保持中は lease\_s/3 ごとの送り直しが続く。
- 第6章「スケジュールの二重実行防止」：4つ目の決定的な request\_id を、保持区間の更新にも当てる（上の表）。
- 第7章「異常系の扱い」：作品03が応答しないときの failed は「実行を確認できなかった」として表示し、telemetry の実際の出力を並べて示す。

### 結合テスト

作品01〜03 は iot-system-integration v0.4.0 でホスト版を結合済み（共通仕様 v0.2.7、作品01 v0.2.1、作品02 v0.1.4、作品03 v0.9.6）。作品04ができたら、app-01 の代役を本物に置き換えて確かめる（同リポジトリの P5）。4作品がそろった時点で v1.0.0 とする。

### この章で生じた未決事項（2026-12-11 に決定。詳細は詳細設計書 第1章）

- [ ] 画面の「保持」操作の形 → 決定（D1）：作品04のサーバー側で保持し、画面を閉じても続く。保持時間は必ず指定（上限24時間）。lease\_s は60秒固定で20秒ごとに新しい request\_id で送り直す。解除は送り直しの停止＋release。作品04の再起動では再開しない
- [ ] 作品04自身の reset\_reason の判定 → 決定（D2）：作品03と同じ方式（正常停止の印と OS の boot\_id。根拠は platform\_reason）
- [ ] 結合テスト P5 の範囲 → 決定（D3）：S1・S3・S5・S6・S7 の app-01 を本物にし、S9（取り込み）と S10（作品04の再起動）を足す。要求は作品04の REST API から出す

## 1. 概要とスコープ

室内や小規模温室の環境データを集め、可視化・分析・通知・レポートと、手動操作・スケジュールによる自動化を利用者に提供するWebアプリケーションをPythonで開発する。IoTシステムの中で「人との接点」を担う。

ポートフォリオとして示すことは3つ。非同期処理で取り込みとAPIを両立させられること。時系列データを限られた資源（microSDのRaspberry Pi）で長期運用できる形で保存できること。データを利用者にとって意味のある画面・レポートに変えられること。

### 前提

- プログラム先行で開発する。PC上で実行し、データは同梱のデバイスシミュレータが生成する。Raspberry Piでの実行は実機フェーズで行う
- Python 3.12、FastAPI、SQLAlchemy 2（非同期）＋SQLite、aiomqtt、APScheduler、pandas、Plotly、Jinja2＋htmx、pytest。依存管理はuv
- 通信は共通仕様 v0.2 に従い、自身のデバイスIDは `app-01`。`request/ack` トピック（共通仕様 v0.2で追加）を使う
- 役割の境界：アクチュエーターを直接動かさない。手動操作とスケジュールはすべて作品03への「要求」として送り、可否の判断は03に任せる
- 利用者は同じLAN内の少人数（1〜3人）を想定する

### 対象外（本版）

- インターネットからのアクセス、複数ユーザーの権限管理、スマートフォンアプリ
- 機械学習による予測（拡張では移動平均からの乖離による簡易的な異常検知まで）
- ルールによる自動制御（作品03の責任）

## 2. 機能要件

| ID | 機能 | 要件 | 優先度 |
| --- | --- | --- | --- |
| FR-01 | データ収集 | 全デバイスのtelemetry・event・stateを購読し、スキーマで検証して保存する。対象は温度・湿度・照度・土壌水分・気圧とRaspberry Pi本体の状態 | Must |
| FR-02 | 保存と集約 | 生データを7日、1分集約（平均・最小・最大・件数）を90日、1時間集約を2年保持する | Must |
| FR-03 | ダッシュボード | 最新値（値・単位・更新時刻・品質）、デバイスの生存状態、システムモード、直近のイベントを5秒ごとに更新して表示する | Must |
| FR-04 | 時系列表示 | デバイス・チャネル・期間（1時間／24時間／7日／30日／任意）を選んでグラフ表示する。期間に応じて粒度を自動選択し、複数チャネルを重ねられる | Must |
| FR-05 | 分析 | 期間ごとの平均・最大・最小・標準偏差、しきい値超過時間、前日・前週との比較を表示する。CSVで書き出せる | Must |
| FR-06 | 手動操作 | 画面からアクチュエーターの操作を要求し、受理・拒否（理由）・完了の経過を表示する | Must |
| FR-07 | スケジュール | 時刻・曜日を指定した操作（例：毎朝7時に給水20秒、平日18〜22時に照明）を登録・編集・無効化できる。実行は作品03への要求として送り、結果を履歴に残す | Must |
| FR-08 | 異常通知 | severityがwarning以上のイベント、デバイスのofflineが5分継続、要求の失敗をDiscordのWebhookまたはメールで通知する。同一内容は30分抑制し、復旧も通知する | Must |
| FR-09 | REST API | 画面で使う機能をすべてREST APIとして提供し、OpenAPIの仕様を公開する | Must |
| FR-10 | 日次レポート | 毎朝6時に前日分の統計・グラフ・イベント一覧をHTMLで生成し、保存と通知を行う | Must |
| FR-11 | 週次レポート | 毎週月曜6時に前週分を生成する。日別の推移と前週比を含む | Should |
| FR-12 | 認証 | 画面はログイン（セッション）、APIはトークンで保護する。参照系と操作系で権限を分ける | Must |
| FR-13 | デバイスシミュレータ | 共通仕様に沿って温度の日周変動、照度の昼夜、給水後の土壌水分の上昇などを再現するデータを生成し、過去分の一括生成もできる | Must |

## 3. 非機能要件と制約

| ID | 分類 | 要件 | 確認方法 |
| --- | --- | --- | --- |
| NFR-01 | 応答性 | ダッシュボードの表示1秒以内、30日分のグラフ表示2秒以内。APIの参照系は95パーセンタイルで300ms以内 | 1年分の模擬データで計測 |
| NFR-02 | 取り込み性能 | 毎秒200メッセージを取りこぼしなく保存できる。APIの応答が取り込みで遅くならない | シミュレータで負荷をかけながらAPIを計測 |
| NFR-03 | ストレージ | 書き込みは1秒単位の一括トランザクション。想定構成（約10チャネル）でDBは2年運用で2GB以内 | 保持ルールを適用した模擬データで実測 |
| NFR-04 | 型と静的解析 | 全コードに型ヒント。mypy（strict）とruffで警告ゼロ | CI |
| NFR-05 | テスト品質 | 行カバレッジ85%以上 | pytest-covをCIで集計 |
| NFR-06 | 時刻 | 保存はUTC、表示とレポートの日付区切りは日本時間（Asia/Tokyo） | 日付境界の単体テスト |
| NFR-07 | セキュリティ | パスワードはArgon2でハッシュ化。秘密情報は環境変数とsystemdの資格情報機能で渡し、リポジトリに含めない。操作系APIはCSRF対策を行う | コードレビュー、テスト |
| NFR-08 | 運用 | systemdのサービスとしてroot以外のユーザーで動く。設定はpydantic-settingsで検証し、誤りがあれば起動しない | 結合テスト |
| NFR-09 | 可用性 | MQTT切断中も画面とAPIは保存済みデータで動き、「データ更新停止中」を表示する | ブローカー停止試験 |
| NFR-10 | 使いやすさ | スマートフォンのブラウザでも崩れずに操作できる（幅360px以上） | 画面確認 |

制約：開発段階では実機を使わない。Raspberry Pi上でのNFR-01・02の実測は実機フェーズで行う。

## 4. アーキテクチャ

1つのFastAPIプロセスの中で、取り込み・画面とAPI・定期処理を非同期タスクとして並べる。Raspberry Piでの運用を単純にしつつ、書き込み経路を絞ってSQLiteの競合を避ける。

&#91;embedded content: プロセス内の構成とデータの流れ\]

層は router（画面・REST）→ service（業務ロジック）→ repository（DBアクセス）と adapter（MQTT・通知）に分ける。手動操作はサービス層が要求を登録し、RequestTrackerが作品03へ送って結果を追う。serviceとrepositoryはインターフェース（Protocol）でつなぎ、テストではインメモリ実装に差し替える。

## 5. 画面とREST API設計

画面はサーバー側でHTMLを生成し（Jinja2）、部分更新だけhtmxで行う。グラフはPlotly。フロントエンドのビルド工程を持たず、Raspberry Piでの運用を軽くする。画面とAPIは同じサービス層を呼ぶ。

### 画面一覧

| 画面 | URL | 主な内容 | 関連要件 |
| --- | --- | --- | --- |
| ダッシュボード | `/` | チャネルごとの最新値カード（値・更新時刻・品質、直近24時間の小グラフ）、デバイス状態、システムモード、最新イベント10件 | FR-03 |
| グラフ | `/charts` | チャネルと期間の選択、重ね表示、しきい値の参照線 | FR-04 |
| 分析 | `/analytics` | 期間統計の表、しきい値超過時間、前日／前週比、CSV書き出し | FR-05 |
| 操作 | `/control` | アクチュエーターごとの操作ボタンと現在の所有者、要求の経過 | FR-06 |
| スケジュール | `/schedules` | 一覧・登録・編集・有効／無効、次回実行時刻、実行履歴 | FR-07 |
| イベント | `/events` | イベントと通知の履歴。デバイス・重大度・期間で絞り込み | FR-08 |
| レポート | `/reports` | 生成済みレポートの一覧と表示 | FR-10・11 |
| 設定 | `/settings` | 通知先、しきい値（表示用）、APIトークン | FR-08・12 |

### REST API（`/api/v1`）

| メソッド | パス | 内容 | 権限 |
| --- | --- | --- | --- |
| GET | `/devices` | デバイスとチャネルの一覧、生存状態 | 参照 |
| GET | `/readings/latest` | 全チャネルの最新値 | 参照 |
| GET | `/readings?device=&channel=&from=&to=&resolution=` | 時系列。`resolution` は raw／1m／1h／auto | 参照 |
| GET | `/stats?device=&channel=&from=&to=` | 平均・最大・最小・標準偏差・しきい値超過時間 | 参照 |
| GET | `/readings/export?...` | CSV書き出し | 参照 |
| GET | `/events?device=&severity=&from=&to=` | イベント履歴（ページ分割） | 参照 |
| POST | `/requests` | 手動操作の要求。`request_id` を返す（202 Accepted） | 操作 |
| GET | `/requests/{id}` | 要求の状態（pending／accepted／rejected／done／failed）と理由 | 参照 |
| GET・POST | `/schedules` | 一覧・登録 | 参照／操作 |
| GET・PUT・DELETE | `/schedules/{id}` | 参照・更新・削除 | 参照／操作 |
| GET | `/schedules/{id}/runs` | 実行履歴 | 参照 |
| GET | `/reports`、`/reports/{id}` | レポートの一覧と本体 | 参照 |
| GET | `/health` | 自身の稼働状態（DB・MQTT接続・最終受信時刻）。認証不要 | — |

エラーはRFC 9457（Problem Details）形式で返す。時刻はすべてISO 8601（タイムゾーン付き）。一覧系はカーソル方式のページ分割とする。

### スケジュールの定義例

```json
{
  "name": "朝の給水",
  "enabled": true,
  "trigger": { "type": "cron", "expr": "0 7 * * *", "timezone": "Asia/Tokyo" },
  "action": {
    "device": "mcu-cpp-01", "op": "set_actuator",
    "args": { "id": "pump", "level": 100 }, "lease_s": 20
  },
  "skip_if": { "channel": "mcu-cpp-01/soil", "op": ">=", "value": 60 }
}
```

`skip_if` は実行直前の最新値で判定し、土が湿っていれば給水を見送る。実行するかどうかの最終判断（EMERGENCY中など）は作品03が行う。

## 6. データ設計とバックグラウンド処理

### テーブル

SQLite（WALモード）。時系列は「生データ・1分集約・1時間集約」の3段で持ち、期間が長いほど粗いテーブルを読む。定義はSQLAlchemyのモデル、移行はAlembicで管理する。

| テーブル | 主な列 | 保持 |
| --- | --- | --- |
| `readings_raw` | device\_id, channel, ts, value, quality（主キー：device\_id, channel, ts） | 7日 |
| `readings_1m` | device\_id, channel, bucket\_ts, avg, min, max, count | 90日 |
| `readings_1h` | device\_id, channel, bucket\_ts, avg, min, max, count | 2年 |
| `latest_readings` | device\_id, channel, ts, value, quality | 常に最新のみ（ダッシュボード用） |
| `devices` | device\_id, kind, channels（JSON）, status, last\_seen | 無期限 |
| `events` | msg\_id, device\_id, code, severity, payload（JSON）, ts | 1年 |
| `requests` | request\_id, kind, origin（manual／schedule）, body（JSON）, status, reason, cmd\_id, created\_at, updated\_at | 1年 |
| `schedules` | id, name, enabled, trigger（JSON）, action（JSON）, skip\_if（JSON） | 無期限 |
| `schedule_runs` | id, schedule\_id, planned\_at, result（sent／skipped／rejected／done／failed）, request\_id | 1年 |
| `notifications` | id, channel, dedupe\_key, title, body, sent\_at, status | 1年 |
| `reports` | id, kind（daily／weekly）, period\_start, period\_end, path, created\_at | 2年 |
| `users`, `api_tokens` | 認証情報（ハッシュのみ） | 無期限 |

### バックグラウンド処理

FastAPIのライフスパンで起動する非同期タスクと、APSchedulerのジョブで構成する。別プロセスには分けず、計測値の書き込みは1つのタスクに集めてSQLiteのロック競合を避ける。

| 処理 | 実行形態 | 内容 |
| --- | --- | --- |
| `MqttIngestor` | 常駐タスク | 購読・検証し、有界の書き込みキューへ。切断時は指数バックオフで再接続 |
| `WriteBatcher` | 常駐タスク | 1秒または500件ごとに一括で書き込み。`latest_readings` も同じトランザクションで更新 |
| `RequestTracker` | 常駐タスク | `request/ack` を受けて要求の状態を更新。最初の応答が5秒なければ同じrequest\_idで再送（最大3回）。受理から60秒以内に最終結果がなければfailed（理由：gateway\_timeout） |
| `Notifier` | 常駐タスク | 通知条件の判定、抑制、送信と再送（3回） |
| 集約 | 1分ごと・毎正05分 | 直前の1分／1時間を集計して集約テーブルへ（再実行しても結果が変わらないupsert） |
| 保持期間の削除 | 毎日3時 | 期限切れの行を削除し、週次でVACUUM |
| スケジュール実行 | APScheduler（cron） | `skip_if` を判定し、要求を送信して `schedule_runs` に記録 |
| レポート生成 | 毎朝6時、月曜6時 | pandasで集計、Plotlyでグラフ、Jinja2でHTML化して保存・通知 |

pandasは分析とレポートだけに使い、取り込み経路では使わない。重い集計はスレッドプールで実行し、APIの応答を待たせない。

### スケジュールの二重実行防止

同じ予定が2回実行されると、給水が2回になるなど実害がある。次の4重で防ぐ。

1. **プロセスを一つに限る**：uvicornは1ワーカーで動かす。複数ワーカーだとスケジューラも複数動くため。起動時にDBのロック行で別プロセスの存在を検出したらスケジューラを起動しない
2. **APSchedulerの設定**：`max_instances=1`、`coalesce=True`（たまった実行は1回にまとめる）、`misfire_grace_time=60`秒。停止中などで予定時刻を60秒以上過ぎたものは実行せず、`schedule_runs` に skipped（missed）として記録する
3. **記録を先に書く**：`schedule_runs` に（schedule\_id, planned\_at）の一意制約を付け、要求を送る前に行を挿入する。挿入が一意制約で失敗したら、既に実行済みとして何もしない
4. **要求IDを決定的に作る**：`request_id` を（schedule\_id, planned\_at）から作る。万一同じ予定を再送しても、作品03が重複として弾く（共通仕様 第4章）

スケジュールを編集したときはジョブを置き換える。実行中の編集は次回から反映し、実行中の1回には影響させない。単体テストで「同じ予定を並行で2回発火させても要求は1回だけ」「停止中に過ぎた予定は実行されない」を確かめる。

### 要求の流れ

1. 画面またはスケジュールが `requests` にpendingで登録し、`iot/v1/{site}/app-01/request` に発行する
2. 作品03が調停し、`request/ack` でaccepted（cmd\_id付き）またはrejected（理由付き）を返す
3. 指令の完了／失敗も `request/ack` で届き、状態をdone／failedにする
4. 画面はhtmxで状態を表示し、終端状態で更新を止める

## 7. 異常系・テスト方針・未決事項

### 異常系の扱い

| 異常 | 検知 | 対応 |
| --- | --- | --- |
| MQTT切断 | aiomqttの例外 | 再接続を続ける。画面に「データ更新停止中（最終受信：時刻）」を表示し、操作ボタンを無効化 |
| 作品03が応答しない | `gw-01/state` がoffline、または要求を3回再送しても応答なし | 要求はfailed。スケジュールは「未実行」として記録し、後からまとめて実行しない |
| 不正メッセージ | スキーマ検証の失敗 | 破棄してカウントし、`/health` に表示 |
| 書き込みキュー満杯 | 投入失敗 | telemetryを古いものから破棄し、eventは残す。破棄数を記録 |
| DBロック・書き込み失敗 | SQLAlchemyの例外 | バッチ単位で再試行。続く場合は通知 |
| 通知の送信失敗 | HTTP／SMTPのエラー | 間隔を空けて3回再送し、失敗を記録して画面に表示 |
| 時刻のずれ | 受信時刻と`ts`の差が5分超 | 受信時刻で保存し、差を記録して警告イベント |
| データの欠損 | seqの欠番 | 件数を集約に残し、グラフでは欠損区間を線でつながない |

### テスト方針

| レベル | 対象 | 手段 | 主な観点 |
| --- | --- | --- | --- |
| 単体 | サービス層・集約・通知判定・スケジュール判定 | pytest、pytest-asyncio、時刻の固定（time-machine） | 集約の正確さ、日付境界（JST）、抑制と復旧通知、`skip_if` |
| API | 全エンドポイント | httpxのAsyncClient、一時DB | 正常系・入力検証・認証と権限・Problem Details |
| 結合 | MQTTを含む全体 | DockerのMosquitto、デバイスシミュレータ、作品03のモック（request/ackを返す） | 取り込み→画面、要求→ack→状態更新、スケジュール実行 |
| 性能 | 取り込みとAPI | シミュレータで毎秒200件、1年分の過去データ | NFR-01〜03 |
| 契約 | 送受信メッセージ | `iot-common-spec` のJSON Schema | 作品03との解釈一致 |
| 画面 | 主要画面 | Playwrightで少数のE2Eシナリオ | 表示・操作・スマートフォン幅 |

### 受け入れ基準（MVP）

- [ ] FR-01〜10・12・13がテスト仕様書に紐付き、結合テストで合格している
- [ ] シミュレータの1年分のデータでNFR-01〜03を満たし、結果をREADMEに載せている
- [ ] `docker compose up` でシミュレータ・ブローカー・本アプリが立ち上がり、デモできる

### 未決事項

- [ ] 通知先 → 決定（D4）：Discord とメールを両方実装し、チャネルごとに on/off（既定は両方 off）
- [ ] 週次レポートの PDF → 決定（D5）：本版では作らず、印刷用 CSS でブラウザから PDF にできるようにする。WeasyPrint は実機フェーズで再検討
- [ ] 画面の更新 → 決定（D6）：htmx のポーリング（ダッシュボード5秒、要求の経過は終端まで1秒）。SSE は拡張
