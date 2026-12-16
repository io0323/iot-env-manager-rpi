# Phase 6：品質ゲートと書類（v0.9.0）

作品04（io0323/iot-env-manager-rpi、device_id `app-01`）の最後のフェーズです。最初に P5 の open-questions（OQ-22〜24）の決定を反映し、
そのあと性能試験（NFR-01〜03）、画面の E2E（Playwright）、systemd のユニット、`docker compose up` のデモ、書類の仕上げを行い、
基本設計の「受け入れ基準（MVP）」をすべて満たします。これでプログラム先行の段階を終えます。

## 着手の前に
1. **P5 のタグ v0.5.0 を付ける**（io の依頼）：
   - `git fetch --tags --force origin` のあと main を最新にし、PR #5 のマージコミット（`67edb38`）が main にあること、main の pyproject の version が `0.5.0` であること、
     タグ v0.5.0 がまだ無いことを確かめる。どれかが違えば止めて報告する
   - **タグはマージコミットに付ける**（PR の先頭のコミットではない。v0.1.0・v0.4.0 で間違えている）。
     `git tag -a v0.5.0 -m "v0.5.0: P5 分析・レポート・通知" 67edb38` のように対象を明示し、push の前に
     `git rev-parse v0.5.0^{commit}` が main のマージコミットと一致することを確かめてから `git push origin v0.5.0`
2. マージ済みの `phase-5/*` ブランチをローカルとリモートから消す
3. main から `phase-6/quality-docs` を切り、pyproject の version を `0.9.0.dev1` にする
4. 作業ツリーにある `docs/design/02-detailed-design.md`（変更）と `docs/prompts/phase-6.md`（未追跡）は io が置いた新しい版。消さずに手順1でコミットする

## 最初に読むもの（この順で。食い違ったら上を優先）
1. `CLAUDE.md`
2. `docs/design/01-requirements-basic-design.md` の第3章（NFR）・第7章（テスト方針・受け入れ基準）
3. `docs/design/02-detailed-design.md` の第9章（OQ-22〜24 を反映した版）・第10章・第11章・第12章・第13章
4. `docs/open-questions.md`、`docs/test-spec.md`、README

## 手順
1. **書類のコミット**（書類だけ）：`docs/design/02-detailed-design.md` と `docs/prompts/phase-6.md`。
   `docs/open-questions.md` の OQ-22〜24 を「決定（2026-12-16、io）」にする：OQ-22 は (1) C・(2) B、OQ-23 は A（13項目の仮実装を採る）、OQ-24 は A。
   OQ-19 は「P5 で動作中にも missed を残すよう広げた（io 承認）」と書き足す
2. **OQ-22**（独立したコミット）：(1) 抑制が明けたときに異常が続いていれば、もう一度知らせる（復旧を送っても抑制は解かない。機器の offline だけでなく event も同じ）。
   (2) event の dedupe_key を event:{device_id}:{code}:{対象} にする。対象は detail の channel、DEVICE_OFFLINE・DEVICE_ONLINE は対象の機器、無ければ省く。
   テスト：30分以内の再発が明けたときに知らされる、temp_air と soil のしきい値超過が別の通知になる、gw-01 が出す別々の機器の DEVICE_OFFLINE が別の通知になる
3. **OQ-24**（独立したコミット）：`GET /api/v1/notifications`（viewer 以上、カーソル、上限100件）。設定とトークンの API は作らない
4. 以下を行う（意味のある単位でコミット）

## 実施する範囲

### 4.1 性能試験（NFR-01〜03、マーカー `perf`）
- `app04 seed-history --days 365` で1年分の模擬データを作ってから測る。手元（macOS）での値として記録し、Raspberry Pi での実測は実機フェーズで行うと README に書く
- NFR-01：ダッシュボードの HTML 応答が1秒以内、30日分のグラフ（`/charts` のデータ取得と描画用の応答）が2秒以内、参照系 API の95パーセンタイルが300ms以内
- NFR-02：MQTT で毎秒200件の telemetry を5分間送り（負荷の送り手は試験用のスクリプト。iotspec の EnvelopeBuilder を使う）、
  送った件数と保存された件数が一致し、`queue_dropped` が0であること。その間の参照系 API の95パーセンタイルも300ms以内
- NFR-03：保持の形（raw 7日・1m 90日・1h 2年、約10チャネル、実際の周期）でデータを作り、`incremental_vacuum` のあとの DB ファイルの大きさが2GB以内
- 結果（環境・件数・値）を `docs/perf-results.md` に書き、README から要約して載せる。CI では通常は回さず、`workflow_dispatch` で手で回せるジョブにする

### 4.2 画面の E2E（Playwright、マーカー `e2e`）
- アプリを起動し（一時 DB、Mosquitto、iotspec-sim の gw_01_lite と mcu_cpp_01）、少数のシナリオ：ログイン、ダッシュボードの表示、
  /control の単発操作と経過の表示（終端で止まる）、保持の開始と解除、スケジュールの作成、/analytics の CSV ダウンロード、幅360px で崩れない
- ブローカーを止めたときに「データ更新停止中」の帯が出て、画面と API が保存済みのデータで動く（NFR-09）。MQTT 結合テストに無ければここで足す
- 画面のスクリーンショット（ダッシュボード・グラフ・操作・スケジュール・分析・スマートフォン幅）を `docs/images/` に保存し、README に載せる
- CI に e2e のジョブを足す（ubuntu）

### 4.3 運用（NFR-08）
- `deploy/systemd/app04.service`：専用ユーザー app04、`ProtectSystem=strict`、`StateDirectory=app04`、`LoadCredential`（MQTT のパスワード・セッションの鍵・通知の秘密）、
  `Restart=on-failure`、`TimeoutStopSec=15`、`ExecStartPre` で移行の確認。CI で `systemd-analyze verify` を通す
- README に、Raspberry Pi への導入手順（ユーザーの作成、資格情報の置き方、`app04 db upgrade`、初期ユーザー、有効化）を書く。実機での確認は実機フェーズ

### 4.4 デモ（受け入れ基準）
- `docker compose up` で Mosquitto・iotspec-sim（gw_01_lite・mcu_cpp_01）・app04 が立ち上がり、ブラウザでデモできる
- 秘密は `.env.example` を写して作る（リポジトリには入れない）。初回の管理者ユーザーと過去データ（seed-history）は `make demo-init` で作る
- iotspec-sim の開始時刻の件（OQ-9、v0.2.9 待ち）は、結合テストと同じ差し替えでデモ用のシナリオの開始時刻を今にする

### 4.5 書類
- `docs/test-spec.md`：FR-01〜13・NFR-01〜10 とテストの対応表を完成させ、受け入れ基準（MVP）の3項目それぞれに根拠（テスト名・結果）を書く
- `CHANGELOG.md` を作る（v0.1.0〜v0.9.0。v0.5.0 で直した停止時の無限ループは v0.3.0・v0.4.0 にもあったことを書く）
- README を仕上げる：概要、4作品の中での役割、構成図（Mermaid）、機能、動かし方（デモ・開発・導入）、設定、API（`/api/docs`）、品質（テスト・カバレッジ・契約・性能）、
  既知の制約、未決事項（v0.2.9 待ちの OQ-4・9・11・12、実機フェーズの OQ-2・3）
- CLAUDE.md を P6 時点の内容に合わせる（コマンド・マーカー・ポート 11883 の注意など）

## 完了条件
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、`uv run pytest`、`uv run pytest -m mqtt`、`uv run pytest -m e2e` がすべて合格
- `uv run pytest -m perf` で NFR-01〜03 を満たし、`docs/perf-results.md` に記録
- `make contract`（`--only` なし）で app-01 の全10チェックが合格し、省略なし。手元では `MQTT_HOST_PORT=11883` を渡す（ほかのプロジェクトのコンテナには触らない）
- CI の全ジョブが緑。カバレッジ（行）85% 以上（NFR-05）
- 受け入れ基準（MVP）の3項目をすべて満たし、`docs/test-spec.md` に根拠がある

## 仕上げ
- 最後のコミットで pyproject の version を `0.9.0` にする。CI のためにあとからコミットを足す場合も、version は `0.9.0` のまま
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：やったこと、完了条件の結果（コマンドと合否、カバレッジ、性能の値）、設計から変えた点と理由、足した open-questions、
  結合テスト（iot-system-integration P5）と実機フェーズへの申し送り（`APP04_SESSION_SECRET` が必須、移行、初期ユーザーなど）
- 作業で起動した Docker のコンテナは、このリポジトリのものだけを、PR を出したあとに止める（ほかのプロジェクトのものには触らない）
- 仕様・設計にないことで判断が要ったら、推奨案で進めずに `docs/open-questions.md` に書いて止め、報告する
