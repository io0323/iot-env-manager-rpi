# iot-common-spec v0.2.9：event の detail・request/ack の limited・シミュレータの開始時刻

io0323/iot-common-spec の v0.2.9 です。作品04 の開発と結合テスト v1.0.0 で見つかった空白を、3つの変更案（CR-1〜3）として io が決めました。
変更案の全文は、作業ツリーに io が置いた `docs/design/cr-v0.2.9.md` にあります（この PR で一緒にコミットする）。
**トピックのメジャー版は `v1` のまま**。どれも項目の追加か、書かれていなかった形の明記です。

## 決定（2026-12-18、io）
- **CR-1（#66）event の detail を定める**：CLOCK_SKEW は `{device_id, ts}`、DATA_DROPPED は `{source, count}`、DEVICE_OFFLINE・DEVICE_ONLINE は `{device_id}`。いずれも**必須**で、Schema で検査する
- **CR-2（#67）request/ack の done に `limited`・`applied`**：**任意**の項目。作品03 は、その request から作った指令の cmd/ack（done）に `limited`・`applied` があれば、そのまま写す。
  無ければ付けない。指令を伴わない done（EMERGENCY 解除の承認）にも付けない。done 以外の status には付けない
- **CR-3（#68）`iotspec-sim run --start now|<時刻>`**：シナリオの開始時刻を上書きする。指定しなければ今のまま（シナリオの start）
- open-questions の「v0.2.9 の候補」の候補2（CLOCK_SKEW の detail）は #66 に移す。**候補1（gw-01 が CLOCK_SKEW を出すことのキットでの検査）はこの版では扱わず、候補のまま残す**

## 着手の前に
1. main を最新にし、`phase-14/v0.2.9` を切る。pyproject の version を `0.2.9.dev1` にする（#50）
2. 作業ツリーにある `docs/design/cr-v0.2.9.md`（未追跡）は io が置いた変更案。消さずに手順1でコミットする
3. `CLAUDE.md`、`docs/spec.md` の第3章（request/ack）・第4章（リースと安全制約）・第5章（時刻ずれ）・第6章（event の表）、`docs/contract-tests.md`、
   `docs/open-questions.md`（#59〜#65 と「v0.2.9 の候補」）、`schemas/event.schema.json`・`request_ack.schema.json`・`cmd_ack.schema.json`、
   `src/iotspec/sim/cli.py`・`scenario.py`・`devices/gw_01_lite.py`、`src/iotspec/contract/roles/gw_01.py` を読む

## 手順（それぞれ独立したコミット）
1. **書類**：`docs/design/cr-v0.2.9.md` をコミットし、`docs/open-questions.md` に #66〜#68 を「決定（2026-12-18、io）」で足す（論点・選択肢・決定・理由・変えたもの）。
   「v0.2.9 の候補」の候補2 を #66 に移したと書き、候補1 は残す
2. **CR-1（#66）**
   - `docs/spec.md` 第6章：表の CLOCK_SKEW・DATA_DROPPED・DEVICE_OFFLINE の行に detail を書く。
     CLOCK_SKEW の `device_id` はずれた電文の発信元、`ts` はその電文の元の ts（置き換える前の文字列）。同じ機器について間隔を空けて出してよい（作品03 は1時間1回）。
     DATA_DROPPED の `source` は空でない文字列（値は列挙しない。例：作品03 は `history`、作品04 は `db_writer`）、`count` は1以上の整数で「前回の DATA_DROPPED から捨てた件数」。
     DEVICE_OFFLINE・DEVICE_ONLINE の `device_id` は切れた・戻った機器
   - `schemas/event.schema.json`：BOOT・RULE_FIRED・SYSTEM_MODE_CHANGED と同じ形の if の分岐を足す（DEVICE_OFFLINE と DEVICE_ONLINE は1つにまとめる）。
     device_id は共通定義の device_id、ts は共通定義の時刻の形
   - samples/valid・samples/invalid に正例・負例（detail が無い、項目が欠ける、count が0）を足す。代役（gw_01_lite・app_01 ほか）がこれらのコードを出すなら同じ形にする
3. **CR-2（#67）**
   - `docs/spec.md` 第3章（request/ack の項目の表）と第4章（リース「安全制約が常に優先」の段落）に書く
   - `schemas/request_ack.schema.json`：`limited`（boolean）・`applied`（object）を足し、status が done 以外のときは付けない（if の分岐）
   - 契約キット：gw-01 の役に `request_ack_limited` を足す。キットは mcu-cpp-01 の役で online の state を出し、cmd に cmd/ack done・`limited: true`・`applied` を返す。
     対象の request/ack の done に同じ `limited`・`applied` が載ることを確かめる（`cmd_expires_at` と同じ組み立て）。`docs/contract-tests.md` の表に足す
   - 代役 gw_01_lite が新しいチェックに合格するように直す。自己テストに、壊した代役（limited を写さない）が不合格になることを足す
4. **CR-3（#68）**
   - `iotspec-sim run --start now|<ISO 8601>`：`now` は起動時の現在時刻（UTC、ミリ秒）。時刻は末尾 Z の形。不正な値は終了コード 2。
     指定しなければシナリオの start（`--dump` の出力を再現できる）。等速以外では仮想時刻が現在時刻から離れていくことをヘルプと説明に書く
   - テスト：`now`・時刻の指定・不正な値・指定なしで今と同じ
5. **CHANGELOG と版**：`## v0.2.9（日付）` を足す（決定3件、契約キット、そのほか）。spec.md の「現在は v0.2.x」の記述を v0.2.9 にする

## 完了条件
- `uv run pytest -m "not integration"`、`uv run pytest -m integration`（Mosquitto）、`uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy src tools` がすべて合格
- 契約キットの自己テスト：全 role で代役を対象にした全チェックが合格（`--target-standin`）し、壊した代役が不合格になる
- v0.2.8 のサンプル電文とゴールデンが v0.2.9 でもすべて通る（CR-1 の必須化で落ちるものがあれば、それは止めて報告する）
- CI の全ジョブが緑

## 仕上げ
- 最後のコミットで pyproject の version を `0.2.9` にする（マージ後のタグは io が別に依頼する）
- 整形だけの変更は独立したコミット。コミットの trailer の前には空行
- `gh pr create`。本文に：決定3件、変えたもの、完了条件の結果、各作品への影響
  （作品03 v0.9.7：CR-2 の写し。CR-1 は今の実装で合う／作品04 v0.9.1：CR-1・2 の表示、CR-3 で sim.live を消す／作品01・02：コードの変更なし／結合テスト v1.1.0）
- 仕様外の判断は `docs/open-questions.md` に書いて止める
