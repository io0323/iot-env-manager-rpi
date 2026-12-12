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
| 単体・DB・API（既定） | `uv run pytest` | なし |
| MQTT 結合 | `make test-mqtt`（`uv run pytest -m mqtt`） | Docker の Mosquitto |
| 契約 | `make contract` | Docker の Mosquitto、`iotspec-contract --role app-01` |

時刻は VirtualClock で進め、待ちは `wait_until(pred, timeout)`（上限付きの条件待ち）で書く。固定の sleep は使わない。

## P1（v0.1.0）

### 単体（tests/unit）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_boot.py::test_table | `decide_reset_reason` の表の6行（印あり→software、記録が読めない→unknown・record_unreadable、記録なし→power_on・no_previous_record、いまの OS の boot_id が読めない→unknown・os_boot_id_unreadable、同じ→watchdog・same_os_boot、違う→power_on・new_os_boot） | 詳細 第3章、OQ-5、D2、共通 第6章（#51） |
| test_boot.py::test_rows_apply_from_the_top・test_default_evidence_is_first_boot | 表は上から順に当てはめる。既定の入力は初回起動 | 詳細 第3章、OQ-5 |
| test_boot_record.py::test_first_boot_writes_os_boot_id | 初回起動で OS の boot_id を記録する | 詳細 第3章 |
| test_boot_record.py::test_clean_shutdown_is_software_and_marker_is_consumed | 正常停止の印→software、印は読んだら消え、次の異常終了は watchdog | 詳細 第3章 |
| test_boot_record.py::test_crash_then_new_os_boot_is_power_on | 印なし・OS の起動が違う → power_on | 詳細 第3章 |
| test_boot_record.py::test_os_boot_id_unavailable_is_unknown | OS の boot_id が取れない → unknown・os_boot_id_unreadable | 詳細 第3章、OQ-5 |
| test_boot_record.py::test_corrupt_record_is_unknown・test_record_that_is_not_a_regular_file_is_unknown | 壊れた os-boot-id（空・空白・不正な UTF-8・長すぎる・通常ファイルでない）→ warning、unknown・record_unreadable。起動は止めない | 詳細 第3章、OQ-5 |
| test_boot_record.py::test_marker_is_judged_by_existence | 印は有無だけで判定する（中身は見ない） | 詳細 第3章、OQ-5 |
| test_boot_record.py::test_unusable_state_dir_does_not_raise | 状態ディレクトリを使えなくても例外を出さない（warning） | 詳細 第3章 |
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
| test_lifecycle.py::test_contract_scenario_* | 契約シナリオは停止まで動き続け、P1・P2 は 0秒の行だけ | 詳細 第11章 |

### API（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_health.py::test_health_shape | /health の形（DB の状態と移行の版、MQTT の接続状態・最終受信時刻、件数、boot_id、reset_reason、版） | 詳細 第4章・第8章 |
| test_health.py::test_health_reflects_link_and_counts | 切断・最終受信時刻・品質の件数（stale_transitions・queue_dropped を含む）・機器ごとの時刻ずれの最終検知が /health に出る | 詳細 第4章、NFR-09 |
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

## P2（v0.2.0）

### 単体（tests/unit）

repository は `tests/memory.py` のインメモリ実装を使う。

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_quality_records.py::test_telemetry_becomes_readings_and_actuators・test_event_and_state_are_stored | telemetry → 計測値（quality・unit・received_at・boot_id）と出力、event → events、state → devices | 詳細 第4章、FR-01・FR-02 |
| test_ingestor.py::test_1_numbers_that_cannot_be_stored_are_json_invalid | NaN・Infinity・倍精度に収まらない数を含む電文は json_invalid（1件のために同じバッチの計測値が書けなくなるのを防ぐ） | 詳細 第4章、共通 第5章 |
| test_quality_records.py::test_dropped_and_own_messages_are_not_stored | 捨てた電文と自分の電文は保存しない | 詳細 第4章 |
| test_quality_records.py::test_late_reading_does_not_update_latest | 遅延到着は時系列に残し、最新値を更新しない | 詳細 第4章、共通 第5章 |
| test_quality_records.py::test_clock_skew_is_recorded_once_an_hour | 時刻ずれは件数を毎回数え、clock_skew_findings は同一機器1時間に1行。orig_ts を残す | 詳細 第4章・第5章、共通 v0.2.8 #65 |
| test_quality_records.py::test_gateway_skew_is_recorded_too | gw-01 の電文の時刻ずれも記録する。機器ごとに別に数える | 詳細 第4章、OQ-1 |
| test_quality_records.py::test_restored_finding_keeps_the_hour_across_a_restart | 再起動をまたいでも1時間に1行 | 詳細 第5章 |
| test_quality_records.py::test_stale_transitions_are_counted・test_unknown_period_is_not_judged | 周期の3倍を超えたら stale（ちょうどは違う）。変わった回数だけ数える。周期は state → プロファイル、分からなければ判定しない | 詳細 第4章、共通 第5章 |
| test_quality_records.py::test_restored_state_and_already_stale_channels | 起動時に保存済みの状態を読み戻す。すでに止まっていたチャネルは数えない | 詳細 第4章、NFR-09 |
| test_data_dropped.py | 捨てた件数（前回からの分）をまとめて1件の DATA_DROPPED（warning、detail は {source, count}）で出す。捨てていない間は出さない。切断中・BOOT の前の分は持ち越す。Schema に適合 | 共通 第6章、OQ-6 |
| test_stats.py | auto の粒度（6時間・48時間の境界）、集約の対象期間、標準偏差の丸め、役割の強弱、naive な時刻を断る | 詳細 第5章・第8章 |
| test_cli.py::test_db_upgrade_then_token_create | `db upgrade`、`token create`（平文は一度だけ、DB はハッシュだけ）。MQTT のパスワードは要らない | 詳細 第8章・第10章、NFR-07 |
| test_cli.py::test_serve_refuses_a_pending_migration・test_upgrade_reports_a_broken_db | 未適用の移行・壊れた DB は終了コード 2 | 詳細 第3章 |
| test_cli.py::test_seed_history_command・test_bad_arguments・test_bad_storage_settings | seed-history の実行、引数と設定の誤り | 詳細 第10章、NFR-08 |
| test_lifecycle.py::test_stop_writes_out_the_queue_and_start_restores_it | 停止時に待ち行列を書き切り、次の起動で読み戻す | 詳細 第3章「停止の順序」4 |
| test_lifecycle.py::test_pending_migration_stops_the_start | 未適用の移行があれば起動せず、ロックも残さない | 詳細 第3章 |
| test_lifecycle.py::test_pending_migration_keeps_the_clean_shutdown_marker | 移行の不足で止まっても正常停止の印と OS の boot_id の記録は変わらず、移行したあとの起動は software | OQ-10 |

### DB（tests/db、一時ディレクトリの SQLite）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_migrate.py | 移行の適用と取り消し、モデルとの一致、P2 のテーブルだけがある、auto_vacuum、接続時の PRAGMA、無い・壊れた DB の扱い、参照用の接続は書けない | 詳細 第5章 |
| test_repository.py（SQLite とインメモリの両方に同じテスト） | 主キーが重なれば先着、遅延到着、最新値・出力・機器の更新、event の重複とページ、時刻ずれの最後の記録、fault を除いた統計、UPSTREAM_LOST を次の RESTORED までの1回にまとめる | 詳細 第4章・第5章、共通 #54 |
| test_repository.py::test_time_conversion_is_exact | UTC ミリ秒との変換 | 詳細 第5章 |
| test_repository.py::test_token_is_stored_as_a_hash・test_failed_batch_leaves_nothing | トークンはハッシュだけ。バッチは1トランザクション | 詳細 第5章・第8章 |
| test_writer.py::test_writes_after_one_second・test_writes_at_500_without_waiting・test_running_task_wakes_up_by_itself | 1秒または500件ごとに書く | 詳細 第5章「書き込み経路」 |
| test_writer.py::test_overflow_* | 20,000件を超えたら古い telemetry から捨て、event・state は残す（queue_dropped） | 詳細 第5章 |
| test_writer.py::test_retries_three_times_then_gives_up・test_duplicates_are_counted | 3回まで再試行、だめなら error と件数。重なった計測値を数える | 詳細 第5章 |
| test_writer.py::test_submit_returns_result_error_and_retries・test_one_task_writes_everything_in_series | submit の結果・例外・再試行・取り消し。書き手は1つ | 詳細 第5章 |
| test_writer.py::test_stop_drains_the_queue | 停止時は書き切る。その後の submit は断る | 詳細 第3章「停止の順序」4 |
| test_maintenance.py::test_aggregates_match_raw（hypothesis） | 任意の列で、1m・1h から出した平均・標準偏差・最大・最小・件数が raw から直接求めた値と一致 | 詳細 第5章「集約と保持」、FR-05 |
| test_maintenance.py::test_fault_is_not_in_count | fault は count に入れず fault_count に数える | 詳細 第5章 |
| test_maintenance.py::test_late_arrival_within_ten_minutes_is_picked_up・test_current_minute_and_hour_are_left_for_the_next_run | 10分前までの遅延到着を拾う。途中の分・時は次の回に回す | 詳細 第5章 |
| test_maintenance.py::test_running_twice_changes_nothing | 何度実行しても同じ結果 | 詳細 第5章 |
| test_maintenance.py::test_jst_and_utc_day_boundaries | JST の0時・UTC の0時をまたぐ日の統計 | 詳細 第5章 |
| test_maintenance.py::test_catch_up_*・test_stats.py::test_catch_up_starts_before_the_last_bucket | 起動時に、1m は最後の区間の10分前から raw で、1h は2時間前から 1m で集計し直す。raw の保持期間より前の区間は作り直さない。集約がまだないとき | OQ-7 |
| test_lifecycle.py::test_aggregates_span_a_stop・test_failed_catch_up_does_not_stop_the_start | 停止をまたいでも、停止の直前の値が 1m・1h に入る。集計し直しに失敗しても起動は続ける | OQ-7 |
| test_maintenance.py::test_retention_boundaries・test_expire_returns_free_pages | 7日・90日・2年・1年の境界。空いたページを返す | 詳細 第5章、NFR-03 |
| test_lifecycle.py::test_stop_reports_remaining_drops_before_offline・test_stop_without_drops_reports_nothing・test_stop_continues_when_the_report_fails | 停止：待ち行列を書き切る → 未通知の DATA_DROPPED（あれば1件）→ state(offline)。出せなくても止まる（P3 手順2） | 詳細 第3章「停止の順序」5 |
| test_maintenance.py::test_schedule_in_asia_tokyo・test_series_of_lists_every_pair | 定期処理の時刻と間隔（Asia/Tokyo、stale 5秒、DATA_DROPPED 60秒）、系列の一覧 | 詳細 第4章・第5章 |
| test_seed_history.py | 同じ種で同じデータ、実行した時刻によらない値、保持の形どおりのテーブル、日周・昼夜・給水の形、実際の値を上書きしない、系列の一覧、自前のシナリオ | 詳細 第10章、FR-13、共通 #53 |

### API（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_reference_api.py::test_token_is_required・test_every_role_can_read・test_insufficient_role_is_403 | トークンなし・不明は 401、役割不足は 403、viewer 以上は参照できる | 詳細 第8章 |
| test_reference_api.py::test_*_validation・test_unexpected_error_is_problem_details・test_default_docs_are_not_served | 入力の誤り（タイムゾーンなし・空の期間・上限超え・壊れたカーソルなど）と 404・500 は Problem Details。CDN を使う既定の画面は出さない | 詳細 第8章 |
| test_reference_api.py::test_devices・test_latest_readings | online・offline・不明、最後の時刻ずれ、更新停止 | 詳細 第4章・第8章 |
| test_reference_api.py::test_readings_raw_and_stats・test_aggregated_readings・test_no_data_is_empty | raw・1m・1h・auto、fault を除いた統計、データなし | 詳細 第8章、FR-04・FR-05 |
| test_reference_api.py::test_auto_uses_what_is_retained・test_stats.py::test_auto_resolution_steps_up_to_what_is_retained | auto は、期間の始まりが粒度の保持期間（7日・90日）より前なら残っている粒度まで上げ、使った粒度を応答に入れる。指定した粒度は変えない | 詳細 第8章、OQ-8 |
| test_reference_api.py::test_events_filter_and_cursor | device・severity・期間の絞り込み、同じ時刻があっても抜け・重複のないカーソル | 詳細 第8章、FR-08 |
| test_reference_api.py::test_openapi_describes_the_api | /api/v1/openapi.json | 詳細 第8章 |
| test_health.py::test_health_reports_unusable_db | DB を開けなくても /health は応答する | 詳細 第8章、NFR-09 |

### MQTT 結合（tests/integration、`-m mqtt`）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_mqtt_storage.py::test_simulated_devices_reach_db_and_api | iotspec-sim の代役（mcu-cpp-01・gw-01 簡易版）の telemetry が DB・/readings/latest・/readings・/devices に入る | 詳細 第11章、FR-01・FR-02 |
| test_mqtt_storage.py::test_remaining_drops_are_published_before_offline | 停止のとき、未通知の分が state(offline) の前に1件出る（P3 手順2） | 詳細 第3章「停止の順序」5 |
| test_mqtt_storage.py::test_data_dropped_is_published | あふれたら app-01 の event DATA_DROPPED が1件出る。捨てていなければ出ない | 共通 第6章、OQ-6 |
| test_mqtt_storage.py::test_skewed_telemetry_is_recorded_but_not_published | ts を10分ずらした telemetry：件数2・記録1行、/devices と /health に出る。MQTT に CLOCK_SKEW が出ない | 詳細 第4章、共通 v0.2.8 #65 |

契約（`make contract`）は P1 と同じ5チェック。
