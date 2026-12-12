# Phase 3：要求・保持・画面・認証（v0.3.0）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の P3 です。手動の要求（request）の送信・再送・期限、保持（リースの更新）、
EMERGENCY 解除の承認、操作 API、画面のログインと CSRF、画面（ダッシュボード・グラフ・操作・イベント）を作ります。
契約テストに `retransmission`・`ack_tracking`・`lease_renewal` を加えます。スケジュールは P4 です。

## 着手の前に
1. **P2 のタグ v0.2.0 を付ける**（io の依頼）：
   - `git fetch --tags origin` のあと main を最新にし、PR #2 のマージコミットが main にあること、main の pyproject の version が `0.2.0` であること、
     タグ v0.2.0 がまだ無いことを確かめる。どれかが違えば止めて報告する（PR #2 が未マージ、または squash・rebase でマージされていたら止める）
   - PR #2 のマージコミットに注釈付きタグ：`git tag -a v0.2.0 -m "v0.2.0: P2 保存とデータ品質"`、`git push origin v0.2.0`。
     付けたら `git rev-parse v0.2.0^{commit}` がマージコミットと一致することを確かめてから次へ進む
2. マージ済みの `phase-2/*` ブランチをローカルとリモートから消す
3. main から `phase-3/requests-ui` を切り、pyproject の version を `0.3.0.dev1` にする
4. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-3.md`（未追跡）は io が置いた新しい版。消さずに手順1でコミットする

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `external/iot-common-spec`（v0.2.8）の `docs/spec.md` 第4章（request・リース・承認）と第6章、`schemas/request*.schema.json`、
   `docs/contract-tests.md` の app-01、`src/iotspec/constants.py`（REQUEST_*・LEASE_*）、`src/iotspec/ids.py`、`src/iotspec/sim/devices/gw_01_lite.py`
3. `docs/design/02-detailed-design.md` の第3章（停止の順序）・第5章（書き込み経路）・第6章・第8章・第11章
4. `docs/open-questions.md`

## 手順
1. **書類のコミット**（書類だけ）：`docs/design/02-detailed-design.md`（OQ-5〜11 の決定を反映した版）と `docs/prompts/phase-3.md`
2. **停止時の DATA_DROPPED**（独立したコミット。PR #2 の申し送りへの io の決定）：停止の順序で、DbWriter を書き切ったあと、
   未通知の捨てた件数があれば DATA_DROPPED を1件出してから state(offline) を出す（詳細設計 第3章「停止の順序」5）。テスト付き
3. 以下を実装する（意味のある単位でコミット）

## 実装する範囲

### 3.1 依存と静的ファイル
- jinja2、argon2-cffi、python-multipart、itsdangerous を足す。P5 のもの（pandas・httpx 以外の通知まわり）はまだ入れない
- htmx（2.x）と plotly.min.js（2.x）を `src/envmgr/web/static/vendor/` に置く。版と SHA-256 とライセンスを `static/vendor/README.md` に書く。CDN は使わない

### 3.2 DB（Alembic の移行を1つ足す）
- requests、holds、users（詳細設計 第5章の表の列）。api_tokens は P2 のまま

### 3.3 RequestTracker（詳細設計 第6章）
- 時刻の判定は `domain/requests.py` の純粋な関数 `next_action(state, now)`。値は `iotspec.constants`（REQUEST_RESPONSE_TIMEOUT_S・REQUEST_MAX_RETRIES・REQUEST_FINAL_RESULT_TIMEOUT_S）から読む
- pending：5秒ごとに同じ request_id・同じ payload で再送（最大3回、エンベロープは毎回新しく）。最初の送信から20秒で failed（gateway_timeout）
- accepted：受理から60秒で failed（gateway_timeout）。request/ack を一度でも受けたらその request_id は再送しない
- 最初の応答が done／failed／rejected でもそのまま終端。自分が gateway_timeout にしたあとで結果が届いたら status は変えず `late_status` に残す
- gw-01 が state で offline と分かっているとき、または MQTT に未接続のときは送らずに failed（gateway_timeout、detail に理由）。gw-01 が不明（state 未受信）なら送る
- 対象の機器が offline・不明でも API からは送る（判断は作品03）
- request_id は `iotspec.ids.new_ulid(clock)`。送る前に payload を `iotspec.schema` で検証し、通らなければ送らずに 422
- 状態の書き込みは DbWriter の `submit` を通す。起動時に pending・accepted のまま残った行は failed（gateway_timeout、detail: restarted）
- 送信は kind ごとの上限（P1 の RateLimiter）を通す

### 3.4 HoldManager（第6章「保持」、D1）
- 開始：holds に active で登録し、t0 に最初の request（kind manual、set_actuator、args.lease_s 60、新しい ULID）
- 更新：t0 + k×20秒ごとに新しい ULID で同じ内容を送る（時刻は t0 から計算し、前の更新の応答は待たない）
- 終了：第6章の表どおり（released は release を送る、expired・restarted は送らない、更新が rejected・failed なら終了して記録。通知は P5 なので口だけ用意）
- 同じ出力に新しい保持を始めたら古い保持は ended（superseded）。保持時間は 15分／1時間／指定時刻まで（上限24時間）
- lease_s と更新の間隔は引数で受け、本番は60秒／20秒、契約シナリオだけ9秒／3秒にする

### 3.5 EMERGENCY 解除の承認（第6章、D8）
- gw-01 の mode が EMERGENCY のときだけ受け付ける。request：kind manual、target gw-01、op set_mode、args.mode NORMAL
- done なら SYSTEM_MODE_CHANGED を待って表示を更新、rejected（unsafe）なら「条件が回復していません」

### 3.6 操作 API（第8章、/api/v1）
- `POST /requests`（202、request_id、Location）、`GET /requests/{id}`、`GET /requests`（カーソル）、`GET /actuators`、
  `POST /holds`・`GET /holds`・`DELETE /holds/{id}`、`POST /system/approve-normal`
- 変更系は operator 以上、参照は viewer 以上。エラーは RFC 9457

### 3.7 認証と CSRF（第8章「認証と権限」）
- users（Argon2id）、`app04 user create --role <viewer|operator|admin> --name <名前>`（パスワードは標準入力から）
- 画面はセッション（署名付き Cookie、HttpOnly、SameSite=Lax、12時間。Secure は設定 `APP04_COOKIE_SECURE`、既定 false）。`APP04_SESSION_SECRET`（32バイト以上）は必須
- API は Bearer かセッション。セッションでの変更系は `X-CSRF-Token` とセッションのトークンの一致を検査（htmx は `hx-headers`）。Bearer は CSRF の対象外
- 同じユーザー名で5回失敗したら15分拒否

### 3.8 画面（第8章「画面の更新」）
- Jinja2 のテンプレートと htmx。`/login`、`/`（ダッシュボード）、`/charts`、`/control`、`/events`
- ダッシュボード：最新値カード・機器の状態（online／offline／不明）・モード・直近のイベントを5秒ごとに更新。MQTT 切断中の帯、stale・fault・不明の印、
  直近24時間の時刻ずれ（gw-01 を含む）
- `/charts`：Plotly。粒度は第8章の規則（P2 の auto と同じ）、周期の3倍を超える間隔で線を切る、fault の点は別の色
- `/control`：出力ごとに「単発」「保持」「解除」、保持中は残り時間。要求の経過は終端まで1秒ごとに更新し、終端では HTTP 286 でポーリングを止める。
  結果の文言は第6章の表（limited は失敗扱いにしない、failed は「実行を確認できませんでした」と出力の level・owner を並べる、rejected の理由は日本語）。
  対象が offline・不明、MQTT 切断中はボタンを無効にする。EMERGENCY のときは承認ボタン（確認ダイアログ付き）
- `/events`：UPSTREAM_LOST から次の UPSTREAM_RESTORED までを1回の断にまとめて表示（P2 の問い合わせを使う）。CLOCK_SKEW は detail を生の JSON のまま（OQ-4）
- 幅360px で崩れない（カードは1列に折り返す）

### 3.9 契約シナリオ（第11章の表）
- 手動 request A（1秒）・B（2秒）と、保持（4〜19秒、lease_s 9、3秒ごと）を足す。スケジュール（3秒）は P4
- 本番と同じ RequestTracker・HoldManager を通す

## テスト（決定的に。固定の sleep を使わない。落ちたテストを xfail にしない）
- `next_action`：応答なしで 5・10・15秒に再送し20秒で failed、受理後60秒で failed、ack 後は再送しない、遅れて届いた結果は late_status、gw-01 offline・MQTT 切断で送らずに failed
- HoldManager：更新の時刻が t0+k×20秒からずれない（VirtualClock）、毎回新しい request_id、rejected・failed で終了、解除で release、superseded、再起動で restarted、契約用の9秒／3秒
- 承認：EMERGENCY 以外は受け付けない、unsafe の文言
- API：各エンドポイントの正常系・検証（schema に通らない args は 422）・401・403・Problem Details
- 認証：ログイン、Argon2id、5回失敗で拒否、CSRF なし・不一致で 403、Bearer は CSRF 不要、Cookie の属性
- 画面：主要ページの HTML（ログインが要る、結果の文言、ボタンの無効化、286 で止まる、断のまとめ）
- 停止時の DATA_DROPPED：未通知の件数があれば state(offline) の前に1件、なければ出さない
- MQTT 結合（`-m mqtt`）：iotspec-sim の gw_01_lite 相手に request が accepted → done になる、保持で lease_s/3 ごとに新しい request_id が出る

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt` がすべて合格
- `make contract`：`--only` で schema・seq_and_boot_id・publish_rate・boot_after_online・no_clock_skew_event・retransmission・ack_tracking・lease_renewal が合格。
  **lease_renewal は「省略」でなく「合格」であること**。手元では `MQTT_HOST_PORT=11883` を渡す（ほかのプロジェクトのコンテナには触らない）
- CI の全ジョブが緑。カバレッジ（行）80% 以上
- `docs/test-spec.md` に P3 のテストを足す。README（動かし方に初期ユーザーの作り方、進み具合）を更新

## 仕上げ
- 最後のコミットで pyproject の version を `0.3.0` にする（マージ後のタグは、次のフェーズの最初に付ける）
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ）、設計から変えた点と理由、足した open-questions、次のフェーズへの申し送り
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに `docs/open-questions.md` に書いて止め、報告する
