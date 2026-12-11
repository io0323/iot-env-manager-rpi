# テスト仕様：テストと要件・仕様の対応

作品04（app-01）のテストが、どの要件（要件定義書 第2・3章の FR・NFR）・詳細設計・共通仕様（iot-common-spec v0.2.8）を
確かめているかの対応表。テストを足したら、この表も直す。

| 記号 | 意味 |
|---|---|
| 要件 | `docs/design/01-requirements-basic-design.md` の FR・NFR |
| 詳細 | `docs/design/02-detailed-design.md` の章 |
| 共通 | iot-common-spec v0.2.8 の `docs/spec.md` の章・open-questions の番号 |

## 実行のしかた

| レベル | コマンド | 外部 |
|---|---|---|
| 単体・API（既定） | `uv run pytest` | なし |
| MQTT 結合 | `make test-mqtt`（`uv run pytest -m mqtt`） | Docker の Mosquitto |
| 契約 | `make contract` | Docker の Mosquitto、`iotspec-contract --role app-01` |

時刻は VirtualClock で進め、待ちは `wait_until(pred, timeout)`（上限付きの条件待ち）で書く。固定の sleep は使わない。

## P1（v0.1.0）

### 単体（tests/unit）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_boot.py::test_table | `decide_reset_reason` の表の4行（印あり→software、記録なし→power_on・first_boot、前回と違う→power_on・new_os_boot、前回と同じ→watchdog・same_os_boot） | 詳細 第3章、D2、共通 第6章（#51） |
| test_boot.py::test_current_os_boot_id_unavailable_counts_as_different | いまの OS の boot_id が取れなければ「前回と違う」 | 詳細 第3章 |
| test_boot_record.py::test_first_boot_writes_os_boot_id | 初回起動で OS の boot_id を記録する | 詳細 第3章 |
| test_boot_record.py::test_clean_shutdown_then_restart_is_software_and_marker_is_consumed | 正常停止の印→software、印は読んだら消え、次の異常終了は watchdog | 詳細 第3章 |
| test_boot_record.py::test_crash_on_new_os_boot_is_power_on | 印なし・OS の起動が違う → power_on | 詳細 第3章 |
| test_boot_record.py::test_os_boot_id_unavailable | OS の boot_id が取れない → power_on、前回の記録は残す | 詳細 第3章 |
| test_boot_record.py::test_corrupt_os_boot_id_is_power_on | 壊れた os-boot-id（空・空白・不正な UTF-8・長すぎる）→ warning、power_on、起動は止めない | 詳細 第3章 |
| test_boot_record.py::test_corrupt_marker_is_power_on_even_on_same_os_boot | 壊れた印 → warning、power_on、印は消す | 詳細 第3章 |
| test_boot_record.py::test_unreadable_marker_is_power_on | 印が読めない（ディレクトリ）→ power_on | 詳細 第3章 |
| test_boot_record.py::test_unwritable_state_dir_does_not_raise | 状態ディレクトリに書けなくても例外を出さない（warning） | 詳細 第3章 |
| test_boot_record.py::test_read_os_boot_id_on_this_platform | Linux・macOS で OS の boot_id を取れる | 詳細 第3章 |
| test_ingestor.py::test_1_json_invalid | 1. JSON として読めない → json_invalid | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_2_schema_invalid | 2. Schema 違反・未知の schema → schema_invalid | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_3_topic_mismatch | 3. トピックの site・device_id・kind とエンベロープが違う → topic_mismatch | 詳細 第4章、共通 第2章 |
| test_ingestor.py::test_request_ack_topic_names_the_destination | request/ack のトピックは宛先（app-01）。受け口（P3 の RequestTracker）に渡す | 詳細 第4章、共通 第2章 |
| test_ingestor.py::test_own_messages_are_not_judged | 自分の電文は判定しない | 詳細 第4章 |
| test_ingestor.py::test_4_offline_state_is_exempt_from_seq_checks | 4. offline の state は重複・欠損の判定から外し、必ず受け入れる | 詳細 第4章、共通 第5章（#29） |
| test_ingestor.py::test_4_offline_state_with_old_ts_is_accepted | 4. offline の state は時刻ずれ・遅延の判定からも外す | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_5_duplicate_is_dropped ほか2件 | 5. 重複は (device_id, boot_id, kind, seq) で判定。boot_id・kind が違えば重複でない | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_6_gaps_count_missing_seqs_and_keep_the_value ほか3件 | 6. 欠番の数を数え、値は捨てない。順序の入れ替わり・新しい boot_id・seq の一周 | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_7_clock_skew_replaces_ts_and_keeps_orig_ts | 7. ±5分超の時刻ずれは ts を受信時刻に置き換え、元の ts を orig_ts に残す | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_7_exactly_five_minutes_is_not_skew・test_7_gateway_ts_is_not_judged | 7. ちょうど5分はずれでない。ts_source: gateway は判定しない | 共通 第5章 |
| test_ingestor.py::test_7_clock_skew_has_no_side_effect_but_counting | 7. 時刻ずれでも CLOCK_SKEW を発行しない（件数だけ） | 詳細 第4章、共通 v0.2.8 #65、OQ-1 |
| test_ingestor.py::test_8_late_value_does_not_update_latest | 8. 周期の3倍超（5分以内）過去の値は最新値を更新しない | 詳細 第4章、共通 第5章 |
| test_ingestor.py::test_8_period_falls_back_to_profile・test_8_unknown_period_is_not_judged | 8. 周期は state → プロファイルの順。分からなければ判定しない | 詳細 第4章 |
| test_ingestor.py::test_9_* | 9. telemetry の出力（level・owner）と device_state、event の受信を DeviceRegistry に反映 | 詳細 第4章、FR-01 |
| test_registry.py::test_never_received_state_is_unknown | state 未受信は「不明」 | 詳細 第4章 |
| test_registry.py::test_bridged_device_follows_its_gateway | bridged_by の gw-01 が offline・未受信なら配下は「不明」 | 詳細 第4章、共通 第5章（v0.2.1） |
| test_registry.py::test_bridged_device_reported_offline_is_offline・test_bridge_cycle_is_unknown | 作品03が代わりに出した offline は offline。中継の循環は不明 | 詳細 第4章 |
| test_registry.py::test_state_fields_are_kept・test_period_from_profile_until_state | state の boot_id・mode・出力の範囲・period_ms を持つ。周期は state を優先 | 詳細 第4章 |
| test_throttle.py::test_burst_of_50_then_blocked ほか2件 | kind ごとに平均10件/秒・瞬間50件/秒 | 詳細 第2章、共通 第4章 |
| test_throttle.py::test_acquire_waits_instead_of_dropping | 上限を超える分は捨てずに待たせる | 詳細 第2章 |
| test_throttle.py::test_backoff_doubles_up_to_30_seconds_and_resets | 再接続の待ちは 1→2→4…→30秒、接続できたら最初から | 詳細 第2章 |
| test_config.py | 既定値、環境変数、必須の秘密、誤りは項目名つきの ConfigError、CREDENTIALS_DIRECTORY から秘密を読む | 詳細 第10章、NFR-07・NFR-08 |
| test_process_lock.py::test_second_lock_in_same_process_fails | ロックは同時に1つだけ | 詳細 第3章 |
| test_process_lock.py::test_second_app04_exits_with_1 | 2つ目の `app04 serve` は終了コード 1 で止まる | 詳細 第3章 |
| test_process_lock.py::test_config_error_exits_with_2 | 設定の誤りは終了コード 2 と分かりやすいメッセージ | NFR-08 |
| test_lifecycle.py::test_start_and_stop_write_marker_and_release_lock | 停止で正常停止の印を書き、ロックを外す。起動を重ねると software → watchdog | 詳細 第3章 |
| test_lifecycle.py::test_lock_is_released_when_building_fails | 起動の途中で失敗してもロックを残さない | 詳細 第3章 |
| test_lifecycle.py::test_state_payload_from_profile_is_schema_valid | state は profiles/app-01.yaml から作り Schema に適合。LWT は offline・retain・seq は peek。購読するトピック | 詳細 第3章・第4章、共通 第2・3・5章 |
| test_lifecycle.py::test_contract_scenario_* | 契約シナリオは停止まで動き続け、P1 は 0秒の行だけ | 詳細 第11章 |

### API（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_health.py::test_health_shape | /health の形（db は null、MQTT の接続状態・最終受信時刻、件数、boot_id、reset_reason、版） | 詳細 第4章・第8章 |
| test_health.py::test_health_reflects_link_and_counts | 切断・最終受信時刻・品質の件数が /health に出る | 詳細 第4章、NFR-09 |
| test_health.py::test_health_needs_no_auth | /health は認証不要 | 詳細 第8章 |

### MQTT 結合（tests/integration、`-m mqtt`）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_mqtt_boot.py::test_boot_once_after_online | 起動すると state(online) → BOOT（reset_reason・platform_reason 付き）が1回、その順 | 詳細 第3章、共通 第6章（#58） |
| test_mqtt_boot.py::test_reconnect_after_broker_restart_does_not_repeat_boot | ブローカーを再起動すると再接続して state(online) を出し直すが、BOOT は増えない | 詳細 第3章、共通 第6章 |
| test_mqtt_boot.py::test_ingest_and_clock_skew_without_clock_skew_event | 他の機器の電文を取り込み、時刻ずれは件数（/health）にだけ残して CLOCK_SKEW を発行しない | 詳細 第4章、共通 v0.2.8 #65、FR-01 |
| test_mqtt_boot.py::test_contract_scenario_stops_cleanly_on_sigterm | `app04 --contract-scenario` は SIGTERM で state(offline)（seq は peek）を出して終了コード 0 | 詳細 第3章・第11章 |

### 契約（`make contract`）

| チェック | 根拠 |
|---|---|
| schema・seq_and_boot_id・publish_rate・boot_after_online | 共通 第2〜6章、docs/contract-tests.md「共通」 |
| no_clock_skew_event | 共通 v0.2.8 #65、OQ-1 |
