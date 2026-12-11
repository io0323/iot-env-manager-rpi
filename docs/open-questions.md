# 未決の論点（open questions）

共通仕様（iot-common-spec v0.2.8）・詳細設計書・要件定義書に書かれていない、または食い違いがあり、
判断が要る点を記録する。番号は詳細設計書 第13章と同じ。決まるまで、その件に関わる実装を止める。
共通仕様の変更が要るものは、作品04で吸収せず iot-common-spec への変更案（v0.2.x）にする。

状態：`未決`（判断待ち）／`仮実装`（推奨案で進めている）／`決定`／`実機フェーズ`（実機フェーズで決める）

| # | 論点 | 選択肢 | 推奨 | 状態 |
|---|---|---|---|---|
| OQ-1 | CLOCK_SKEW の発行元（第6章が「03、04」としていた） | A：04 は MQTT に出さず記録と /health だけ／B：app-01 名義で出す | A | 決定（2026-12-11、io、共通仕様 v0.2.8 #65）：A。gw-01 自身の時刻ずれは作品04の記録と画面で見えるようにする。キットの no_clock_skew_event を P2 以降の完了条件に入れる |
| OQ-2 | 週次レポートの PDF（D5 で本版は作らない） | WeasyPrint／kaleido／作らない | 実機フェーズで Raspberry Pi への導入負荷を見てから決める | 実機フェーズ |
| OQ-3 | 画面の SSE（D6 で本版はポーリング） | SSE／ポーリングのまま | ポーリングのまま。実機で負荷が問題になれば見直す | 実機フェーズ |
| OQ-4 | 作品03が出す CLOCK_SKEW の detail（v0.9.6 は {device_id, ts}）が共通仕様にない。画面で「どの機器がずれたか」を出すには項目の定めが要る | A：v0.2.9 で detail を {device_id, ts}（任意項目）と定め、Schema の CLOCK_SKEW の分岐で検査する／B：定めず、画面は生の JSON を出すだけ | A。作品03の現行の値をそのまま採れば変更は最小。決まるまでは B の表示にとどめる | 未決（v0.2.9 の候補） |
| OQ-5 | BOOT の platform_reason の値（P1 で発見）。詳細設計 第3章は「platform_reason の値は作品03に合わせる」としながら、同じ章の表の値が作品03（iot-control-hub-rpi 詳細設計 第4章「リセット要因の対応表」）と違う。(1) 前回の記録がないとき、03 は `no_previous_record`、04 の表は `first_boot`。(2) 記録が壊れている・読めないとき、03 は unknown（`record_unreadable`）、04 は「warning を出して power_on」と決めているが platform_reason が定まっていない。(3) いまの OS の boot_id が読めないとき、03 は unknown（`os_boot_id_unreadable`）、04 は「前回と違うとみなす」＝ power_on（`new_os_boot`）。結合テスト S4b が見ている `same_os_boot`（watchdog）と `clean_shutdown_marker`（software）は両者で一致している | A：reset_reason は 04 の第3章の決めのまま（読めないときも power_on）とし、platform_reason の名前だけ 03 にそろえる（`first_boot` → `no_previous_record`、壊れているときは `record_unreadable`、いまの OS の boot_id が読めないときは `os_boot_id_unreadable`）／B：04 の表のまま（`first_boot`。壊れているときは記録がないものとして `first_boot`、読めないときは `new_os_boot`）／C：03 と同じ6行の表にする（読めないときは reset_reason も unknown） | A。platform_reason は診断用で制御に使わない（共通仕様 第6章）ので、根拠の名前が 03 とそろい、壊れた記録を `first_boot` と区別できるほうが結合テストや運用で追いやすい。reset_reason の扱い（power_on）は io が第3章で決めたもので、変える理由がない | 未決。P1 は詳細設計 第3章の表の値どおり（B）で実装した。A にする場合の変更は `src/envmgr/domain/boot.py` の定数と、`BootEvidence.decide` で壊れた記録・読めない OS の boot_id を区別することだけ |
