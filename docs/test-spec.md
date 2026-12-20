# テスト仕様：テストと要件・仕様の対応

作品04（app-01）のテストが、どの要件（要件定義書 第2・3章の FR・NFR）・詳細設計・共通仕様（iot-common-spec v0.2.9）を
確かめているかの対応表。テストを足したら、この表も直す。

| 記号 | 意味 |
|---|---|
| 要件 | `docs/design/01-requirements-basic-design.md` の FR・NFR |
| 詳細 | `docs/design/02-detailed-design.md` の章 |
| 共通 | iot-common-spec v0.2.9 の `docs/spec.md` の章・open-questions の番号 |

## 実行のしかた

| レベル | コマンド | 外部 |
|---|---|---|
| 単体・DB・API（既定） | `uv run pytest` | なし |
| MQTT 結合 | `make test-mqtt`（`uv run pytest -m mqtt`） | Docker の Mosquitto |
| 契約 | `make contract`（10チェック、省略なし） | Docker の Mosquitto、`iotspec-contract --role app-01` |
| E2E | `make test-e2e`（`uv run pytest -m e2e`） | Docker の Mosquitto、Chromium（初回は `uv run playwright install chromium`） |
| 性能 | `make test-perf`（`uv run pytest -m perf -s`、10分ほど） | Docker の Mosquitto |
| デモ | `make demo-init` → `docker compose up -d` | Docker |

手元で 1883 番が使われていれば `MQTT_HOST_PORT=11883 make …` のように別の番号を渡す。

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

## P3（v0.3.0）

### 単体（tests/unit）

RequestTracker・HoldManager は VirtualClock と偽の MqttLink（`tests/helpers.py` の FakeLink）で、`tick(now)` を直接呼んで確かめる。

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_requests.py::test_unanswered_request_is_resent_at_5_10_15_and_fails_at_20・test_next_action | `next_action`：応答なしで 5・10・15秒に再送、20秒で failed。受理から60秒で failed。応答を受けたら再送しない | 詳細 第6章、共通 第4章 |
| test_requests.py::test_accepted_then_done・test_first_reply_can_be_final | accepted → done。最初の応答が done・failed・rejected でも終端 | 詳細 第6章、FR-06 |
| test_requests.py::test_resend_keeps_the_id_and_payload | 再送は同じ request_id・同じ payload、エンベロープは新しい | 共通 第4章 |
| test_requests.py::test_no_final_result_fails_60s_after_acceptance・test_late_result_is_kept_apart | 受理のあと60秒で failed。後から届いた結果は late_status に残し、status は変えない | 詳細 第6章 |
| test_requests.py::test_not_sent_when_disconnected_or_gateway_offline・test_target_state_is_left_to_the_gateway | MQTT 切断・gw-01 offline は送らずに failed。gw-01 が不明・対象が offline なら送る | 詳細 第6章 |
| test_requests.py::test_disconnect_before_the_first_send・test_failed_send_is_retried・test_deadline_counts_from_the_actual_send | 送信の失敗と待ち。期限は実際に送った時刻から数える | 詳細 第6章 |
| test_requests.py::test_invalid_payload_is_not_stored_or_sent・test_restart_fails_what_was_left・test_running_tracker_wakes_up_by_itself | Schema に通らない要求は残さず送らない。再起動で restarted。常駐タスクが自分で起きる | 詳細 第6章 |
| test_holds.py::test_rules・test_renews_every_20s_from_the_start_with_new_ids・test_does_not_wait_for_the_previous_reply | 更新は t0+k×20秒からずれず、毎回新しい request_id。前の応答を待たない | 詳細 第6章、D1、共通 #59 |
| test_holds.py::test_bad_renewal_ends_the_hold・test_release_sends_one_release・test_new_hold_supersedes_only_the_same_output・test_restart_does_not_resume | 終了の表（rejected・failed・released・superseded・restarted）と release の有無 | 詳細 第6章 |
| test_holds.py::test_cannot_send_at_the_start・test_bad_input_changes_nothing・test_contract_lease | 始められない保持、入力の誤り、契約用の9秒／3秒 | 詳細 第6章・第11章 |
| test_login.py::test_five_failures_lock_the_name_for_15_minutes・test_success_resets_the_count・test_tracked_names_are_bounded | 同じ名前で5回失敗したら15分拒否 | 詳細 第8章 |
| test_login.py::test_line_is_cut_beyond_three_periods・test_fault_points_are_taken_out_of_the_line | グラフの線の切れ目と故障の点 | 詳細 第8章、FR-04 |
| test_static.py | 同梱した htmx・Plotly が README の SHA-256 と一致する。画面は同梱のファイルだけを読む（CDN なし） | 詳細 第8章 |
| test_cli.py::test_user_create | パスワードは標準入力から。DB には Argon2id のハッシュだけ | 詳細 第8章、NFR-07 |
| test_config.py::test_session_secret_is_required_and_counted_in_bytes | `APP04_SESSION_SECRET` は必須、32バイト以上 | 詳細 第10章 |
| test_lifecycle.py::test_restart_ends_holds_and_requests | 残った保持と要求は次の起動で restarted。更新は送らない | 詳細 第3章・第6章、D1 |
| test_lifecycle.py::test_contract_scenario_table | 契約シナリオの表の時刻。0秒の行は MqttLink の起動が兼ねる | 詳細 第11章 |

### DB（tests/db）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_migrate.py | 移行 0002 を含む適用と取り消し、モデルとの一致 | 詳細 第5章 |
| test_repository.py の要求・保持（SQLite とインメモリの両方に同じテスト） | 要求の保存と経過、ページ、late_status は自分で failed にした要求だけ、再起動で終えるもの、保持は一度だけ終わる、event のコードの除外 | 詳細 第5章・第6章 |
| test_repository.py::test_user | 名前は重ねられない。大文字と小文字は別 | 詳細 第8章 |
| test_maintenance.py::test_retention_boundaries | requests・holds の保持期間 | 詳細 第5章 |

### API と画面（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_operations_api.py::test_request_lifecycle・test_late_result・test_request_is_202_even_if_it_cannot_be_sent | 202・Location・経過。送れないときも 202 で状態は failed | 詳細 第8章、FR-06 |
| test_operations_api.py::test_request_validation・test_hold_validation・test_lists_are_paged | Schema に通らない入力は 422 で、残さず送らない。カーソル | 詳細 第8章 |
| test_operations_api.py::test_hold_start_list_release・test_hold_that_cannot_start | 保持の開始・一覧・/actuators・解除 | 詳細 第6章・第8章、D1 |
| test_operations_api.py::test_approve_normal_only_in_emergency | EMERGENCY のときだけ受け付け、gw-01 に set_mode NORMAL を送る | 詳細 第6章、D8、共通 #46 |
| test_operations_api.py::test_stopping_refuses_changes | 停止中は 503 | 詳細 第3章「停止の順序」1 |
| test_operations_api.py::test_authentication_is_required・test_changes_need_operator・test_viewer_can_read | 401・403、参照は viewer 以上 | 詳細 第8章 |
| test_auth.py::test_login_sets_a_signed_cookie・test_secure_cookie・test_session_ends_after_12_hours・test_logout | Cookie の属性、改ざんの拒否、12時間、ログアウト | 詳細 第8章 |
| test_auth.py::test_wrong_credentials・test_five_failures_lock_for_15_minutes・test_next_stays_on_this_site | ログインの失敗と15分の拒否。ログイン後の行き先はこのサイトだけ | 詳細 第8章 |
| test_auth.py::test_csrf_*・test_bearer_needs_no_csrf・test_role_is_read_on_every_request | セッションの変更系は CSRF のトークンがなければ 403、Bearer は対象外。役割は毎回読む | 詳細 第8章 |
| test_pages.py::test_pages_need_login・test_partials_send_the_whole_page_to_login・test_static_files_are_bundled | ログインが要る。部分の更新ではページごとログインへ | 詳細 第8章 |
| test_pages.py::test_dashboard・test_dashboard_marks_disconnection_and_unknown・test_mode_follows_system_mode_changed | 更新停止・センサー故障・状態不明の印、切断中の帯、24時間以内の時刻ずれ（gw-01 を含む）、モード | 詳細 第8章、FR-03、OQ-1 |
| test_pages.py::test_once_is_polled_until_the_end・test_rejected_shows_the_reason・test_failed_is_unconfirmed_and_shows_the_output | 経過は終端で HTTP 286。結果の文言。failed は「実行を確認できませんでした」と現在の出力 | 詳細 第6章・第8章、共通 #62 |
| test_pages.py::test_hold_and_release・test_hold_until_a_local_time・test_form_errors_are_shown_in_place | 残り時間、解除、指定時刻（Asia/Tokyo）、入力の誤り | 詳細 第6章 |
| test_pages.py::test_buttons_are_disabled_when_it_cannot_work・test_viewer_cannot_operate・test_stopping_is_explained | offline・不明・切断・権限なし・停止中 | 詳細 第8章 |
| test_pages.py::test_approval | 承認ボタンは EMERGENCY のときだけ。「解除しました」「条件が回復していません」 | 詳細 第6章、D8 |
| test_pages.py::test_events_group_outages・test_events_are_paged | UPSTREAM_LOST から RESTORED までを1回の断にまとめる。カーソルで続きを出す | 詳細 第8章、共通 #54、OQ-4 |
| test_pages.py::test_chart_data・test_chart_resolution_and_range | 粒度、線の切れ目、故障の点、期間の指定 | 詳細 第8章、FR-04 |

### MQTT 結合（tests/integration、`-m mqtt`）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_mqtt_requests.py::test_request_is_accepted_then_done | gw-01 簡易版を相手に accepted → done、rejected（unsafe）。cmd は出さない | 詳細 第11章、共通 第4章 |
| test_mqtt_requests.py::test_hold_renews_with_new_request_ids | lease_s/3 ごとに新しい request_id の更新が出て、解除で release が出る | 詳細 第6章、共通 #59 |

### 契約（`make contract`）

P1 の5チェックに `retransmission`・`ack_tracking`・`lease_renewal` を加えた8チェック。`schedule_request_id` は P4 で加える。

## P4（v0.4.0）

### 単体（tests/unit）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_schedules.py::test_same_occurrence_fired_twice_sends_once | 同じ予定を並行で2回発火させても request は1回 | 詳細 第7章、FR-07 |
| test_schedules.py::test_pulse_missed_while_stopped・test_missed_pulses_are_not_run_together | 停止中に過ぎた pulse：60秒以内（ちょうどを含む）は実行、過ぎたら skipped（missed）。たまった分をまとめて実行しない | 詳細 第7章「停止中に過ぎた予定と再起動」 |
| test_schedules.py::test_window_continues_after_a_restart・test_restart_exactly_on_the_grid_sends_that_renewal_once | 再起動しても window の request_id は、止めなかったときと同じ。次の送り直しの時刻（S＋k×20秒 ≥ 現在）から続ける | 詳細 第7章 |
| test_schedules.py::test_pulse_fires_at_the_planned_time | request の中身、request_id が `schedule_request_id(schedule_id, planned_at)` と一致、planned_at は予定時刻ちょうど | 詳細 第7章、共通 第4章 |
| test_schedules.py::test_window_renews_on_the_grid_and_releases_at_the_end | 送り直しは S＋k×20秒からずれない。E に release | 詳細 第7章「window の送り直し」、共通 #59 |
| test_schedules.py::test_window_goes_on_after_rejected_and_failed・test_window_goes_on_while_disconnected | 途中の rejected・failed・切断でも送り直しを続け、結果を行ごとに残す | 詳細 第7章 |
| test_schedules.py::test_window_without_a_run_is_resumed・test_long_pause_resumes_the_window・test_window_that_ended_while_stopped・test_unfinished_results_are_failed_after_a_restart | 区間の途中からの再開（resumed）、停止中に終わった window の release、残った結果の restarted | 詳細 第3章・第7章 |
| test_schedules.py::test_skip_if_met・test_skipped_window_is_not_resumed・test_skip_if_uses_the_latest_value・test_skip_if_that_cannot_be_judged_is_sent・test_operators | 条件の成立で skipped（skip_if）。stale・fault・値なし・状態不明なら送る | 詳細 第7章「定義」 |
| test_schedules.py::test_day_boundaries_are_in_jst・test_occurrences_and_grid・test_json_round_trip | 曜日・日付の区切りは Asia/Tokyo、区間の終わりは含まない、保存の形 | 詳細 第7章 |
| test_schedules.py::test_edit_recomputes_the_next_time・test_running_window_keeps_its_content_when_edited・test_disabling_or_deleting_stops_the_window・test_deleted_id_is_not_reused・test_bad_definition_is_refused | 編集は次の予定から。実行中の window は、編集なら元の内容で続け、無効化・削除ならその場で止めて release を送る | 詳細 第7章、OQ-17・18 |
| test_schedules.py::test_stop_sends_no_release・test_one_failure_does_not_stop_the_others・test_failed_registration_is_recorded・test_other_requests_are_ignored・test_running_loop_wakes_up_by_itself | 停止では release を送らない。1つの失敗でほかの予定を止めない。常駐タスクが自分で起きる | 詳細 第3章・第7章 |
| test_holds.py・test_requests.py の OQ-13 のテスト | 解除・置き換え・時間切れのあとに古い更新を再送しない。結果は期限まで待つ | 詳細 第6章、OQ-13 |
| test_texts.py | 理由の文言が詳細設計 第6章の表と一致する。スケジュールの文言 | 詳細 第6章、OQ-15・21 |
| test_lifecycle.py::test_window_continues_over_a_restart・test_schedules_wait_for_the_first_connection | 実物の DB で再起動をまたぐ。ScheduleLoop は最初の接続のあとに動く | 詳細 第3章・第7章 |
| test_lifecycle.py::test_contract_scenario_fires_schedule_1 | 契約シナリオの3秒の行：schedule_id 1、planned_at はその時刻 | 詳細 第11章 |
| test_static.py | 同梱した Swagger UI の SHA-256。画面は CDN を読まない | 詳細 第8章 |

### DB（tests/db）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_migrate.py | 移行 0003 を含む適用と取り消し、モデルとの一致 | 詳細 第5章 |
| test_repository.py::test_schedules・test_schedule_runs_are_unique_per_occurrence（SQLite とインメモリ） | 定義の保存、消した ID を使い回さない、(schedule_id, planned_at) の一意制約、送り直しの件数と失敗数 | 詳細 第5章・第7章 |
| test_maintenance.py::test_retention_boundaries | schedule_runs・schedule_run_renewals は1年 | 詳細 第5章 |

### API と画面（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_schedules_api.py::test_crud・test_validation・test_duration_limits_are_accepted | CRUD、422（時刻・曜日・start < end・level・duration_s 1〜600・skip_if）、404 | 詳細 第7章・第8章、FR-07、OQ-16 |
| test_schedules_api.py::test_roles・test_stopping | 変更は operator 以上（403・401）、停止中は 503 | 詳細 第8章 |
| test_schedules_api.py::test_runs・test_runs_are_paged | 実行履歴、送り直しの件数と失敗数、カーソル、消したあとも読める | 詳細 第8章 |
| test_operations_api.py::test_held_output_refuses_manual_requests、test_schedules_api.py::test_held_output_does_not_stop_a_schedule | 保持中の出力への手動の request は 409（hold-active）。スケジュールは対象にしない | 詳細 第6章、OQ-14 |
| test_schedule_pages.py | 一覧と次回の予定時刻、登録・編集・有効／無効・削除、入力の誤り、実行履歴、viewer は参照だけ | 詳細 第8章、FR-07 |
| test_pages.py::test_sparklines | 最新値カードの小グラフ：直近24時間の1分集約。カードの更新では描き直さない（hx-preserve） | 基本 第5章 |
| test_pages.py::test_api_docs_use_the_bundled_swagger_ui | /api/docs は viewer 以上、同梱のファイルだけを使う | 詳細 第8章 |

### MQTT 結合（tests/integration、`-m mqtt`）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_mqtt_requests.py::test_schedule_pulse_is_done | gw-01 簡易版を相手に pulse の request が done になる。request_id は決定的で、並行の発火でも1回 | 詳細 第7章・第11章、共通 第4章 |

### 契約（`make contract`）

`--only` なしで app-01 の全10チェック。省略もない（request_schema と schedule_request_id はスケジュールの request を観測して合格する）。

## P5（v0.5.0）

### 単体（tests/unit）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_schedules.py::test_ended_window_is_not_resent | E・無効化・削除のあとに、その回の古い送り直しを再送しない。結果は期限まで待ち、release はいつもどおり再送する | 詳細 第7章、OQ-20 |
| test_schedules.py::test_any_one_condition_skips | 条件が複数：1つ成立で見送り、すべて不成立なら送る、判定できない条件が混ざっても残りで決まる | 詳細 第7章、OQ-16 |
| test_schedules.py::test_windows_missed_while_stopped_are_recorded・test_missed_windows_before_the_current_one・test_window_created_midway_waits_for_the_next_start | 停止中に丸ごと過ぎた window は、直近7日の分だけ skipped（missed）を残し、送信しない。途中で作ったものは次の開始まで待つ | 詳細 第7章、OQ-19 |
| test_schedules.py::test_edited_window_that_overlaps_the_old_run_leaves_no_record | 編集のあとで起動し直しても、元の回と重なる予定は始めず、missed にもしない | 詳細 第7章、OQ-17 |
| test_config.py::test_notification_settings・test_bad_notification_settings・test_empty_optional_settings_are_unset | 通知の設定：既定は両方なし、https の URL だけ、メールは一部だけの設定を断る。誤りの文言に秘密を出さない | 詳細 第10章、FR-08 |
| test_thresholds.py | しきい値の YAML：片方だけでもよい、形の誤りは項目の名前付きで断る。超過時間を数える粒度の境界（90日） | 詳細 第9章「分析」・第10章 |
| test_reports.py | レポートの期間：日本時間の0時、週は月曜から、作るのは翌朝6:00ちょうどから、直近7日分 | 詳細 第9章「レポート」、NFR-06 |
| test_notifier.py（event） | warning 以上だけ、復旧コードの対、30分の抑制の境界、送った異常の復旧だけ、UPSTREAM_LOST は1回の断で1件 | 詳細 第9章「通知」、共通 #54 |
| test_notifier.py::test_recurrence_is_notified_when_the_suppression_ends・test_recurrence_that_recovered_while_suppressed_is_not_notified・test_repeats_of_a_notified_problem_are_not_notified_again | 復旧のあと30分以内の再発は、抑制が明けたときに続いていればもう一度知らせる。抑制中に復旧したもの、知らせ済みの異常の繰り返しは知らせない | 詳細 第9章「通知」、OQ-22 (1) |
| test_notifier.py::test_event_target・test_each_channel_is_a_separate_notification・test_each_device_offline_from_the_gateway_is_separate | dedupe_key に対象を足す：temp_air と soil のしきい値超過、gw-01 が出す別々の機器の DEVICE_OFFLINE は別の通知 | 詳細 第9章「通知」、OQ-22 (2) |
| test_notifier.py（offline） | 5分続いたら1件（接続し直しても数え直さない）、5分未満は出さない、online で復旧。不明の機器は出さず gw-01 の1件にまとめる | 詳細 第9章「通知」、FR-08 |
| test_notifier.py（要求・保持・DB・レポート） | failed と保持の異常終了は1件にまとめる、rejected・解除は出さない。DB に書けないときは記録できなくても送る | 詳細 第9章「通知」 |
| test_notifier.py（送信） | 10・60・300秒で再送し、尽きたら failed。復旧は異常が届いてから。送り先ごとに独立。送り先がなければ記録だけ。例外の文言の URL をログに出さない | 詳細 第9章「通知」、D4 |
| test_notifier.py（再起動） | 抑制・復旧・送りかけの通知を、起動し直しても引き継ぐ | 詳細 第9章「通知」 |
| test_senders.py | Discord（respx）：本文の上限、@everyone を呼び出さない、URL をログ・例外に出さない。メール（aiosmtpd）：STARTTLS とログイン、暗号化できない・証明書の不正では送らない | 詳細 第9章「通知」、FR-08 |
| test_lifecycle.py::test_notifications_are_wired_and_survive_a_restart | 受信 → 通知 → 記録がつながっている。次の起動でも続く | 詳細 第3章・第9章 |
| test_lifecycle.py::test_missed_reports_are_made_after_a_start | 2日止まったあとの起動で、集約をそろえてから日次・週次を作り、知らせる | 詳細 第9章「レポート」 |
| test_tasks.py | 裏のタスクが終わった直後に停止しても回り続けない（停止処理の無限ループ） | 詳細 第3章「停止の順序」 |
| test_cli.py::test_report_command | `app04 report`：作り直しても行は増えない、作る時刻の前の期間は断る | 詳細 第9章 |

### DB（tests/db）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_analytics.py | しきい値超過時間（ちょうどは数えない、fault を除く、1時間平均）、直前の期間との比較、CSV を分けて読んでも同じ中身 | 詳細 第9章「分析」、FR-05 |
| test_reports.py（日次） | 0時の境界、統計・超過時間・線の切れ目・故障、warning 以上のイベントすべて、断のまとめ、要求とスケジュールの件数 | 詳細 第9章「レポート」、FR-10、共通 #54 |
| test_reports.py（週次） | 日別の平均・最小・最大、前週比、イベントの件数 | 詳細 第9章「レポート」、FR-11 |
| test_reports.py（HTML） | 同じ期間なら1バイトも変わらない、Plotly を埋め込まない、印刷用 CSS（A4 縦、図の途中で改ページしない）、文字列のエスケープ | 詳細 第9章「レポート」、D5 |
| test_reports.py（作り直し） | 直近7日分まで、あるものは作らない、ファイルが消えたら作る、使い始める前は作らない、1つの失敗で止まらない | 詳細 第9章「レポート」 |
| test_reports.py（定期処理） | 毎朝6:00（日本時間）、保持期間を過ぎたら行とファイルを消す | 詳細 第5章・第9章 |
| test_repository.py::test_notifications・test_reports・test_tokens_are_listed_and_revoked | 通知・レポート・トークンの読み書き（SQLite とインメモリで同じ） | 詳細 第5章 |
| test_maintenance.py::test_retention_boundaries | 通知1年・レポート2年の境界（表に追加） | 詳細 第5章 |

### API・画面（tests/api）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_analytics.py | /stats の超過時間と比較、CSV（BOM、日本時間、ストリーミング、ファイル名）、/analytics の表示と入力の誤り | 詳細 第8章・第9章、FR-05 |
| test_reports.py | 一覧（ページ送り）と本体、ログインが要る、ファイルがなければ 404 | 詳細 第8章・第9章、FR-10・11 |
| test_reports.py::test_notifications_api・test_there_is_no_api_for_settings_or_tokens | 通知の履歴の API（viewer 以上、新しい順、カーソル、上限100件）。設定とトークンの API はない | 詳細 第9章「通知」、FR-09、OQ-24 |
| test_settings.py（設定） | admin だけ、CSRF、秘密を出さない、しきい値の表示、テスト送信 | 詳細 第8章「認証と権限」 |
| test_settings.py（トークン） | 平文は発行の応答に一度だけ（no-store、ログにも出さない）、発行したら使える、失効したら使えない | 詳細 第8章「認証と権限」 |
| test_settings.py（通知の履歴） | 送り先が落ちていても /events に再送待ち・failed が出る、ページ送り | 詳細 第9章「通知」、D4 |

## P6（v0.9.0）

### 単体（tests/unit）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_cli.py::test_db_check | `app04 db check`（systemd の ExecStartPre）：DB を作らず、移行が最新でなければ終了コード 2 | 詳細 第10章、NFR-08 |

### MQTT 結合（tests/integration、`-m mqtt`）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_mqtt_notify.py::test_event_from_the_broker_is_notified_and_recovered | ブローカーから受けた warning の event が通知の行（dedupe_key にチャネル）になり、復旧のコードで閉じる | 詳細 第9章「通知」、FR-08、OQ-22 |
| test_mqtt_notify.py::test_received_values_are_aggregated_per_minute | ブローカーから受けた値が1分集約（平均・最小・最大・件数）になる | 詳細 第5章、FR-02 |

### E2E（tests/e2e、`-m e2e`、Playwright・Chromium）

app04 を別のプロセスで起動し（30日分の過去データ、`iotspec-sim run --start now` の模擬デバイス）、ブラウザで操作する。
`E2E_SCREENSHOT_DIR=docs/images` で README の画面写真を撮り直せる。

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_screens.py::test_login_is_required_and_wrong_passwords_are_refused | ログインしていなければ /login?next=… に回す。パスワードの誤りを断る | FR-12、詳細 第8章 |
| test_screens.py::test_dashboard_shows_the_latest_values | 模擬デバイスの最新値が出る。接続中は「データ更新停止中」を出さない | FR-01・FR-03 |
| test_screens.py::test_30_day_chart | 30日・複数チャネルのグラフ、粒度は1時間平均 | FR-04 |
| test_screens.py::test_single_operation_shows_progress_until_the_end | 単発の操作が作品03（gw_01_lite）まで届き、「実行しました」で問い合わせをやめる | FR-06、D6 |
| test_screens.py::test_hold_and_release | 保持すると「保持中」、単発は押せない。解除で戻る | FR-06、OQ-14 |
| test_screens.py::test_create_a_schedule | 画面からスケジュールを登録し、一覧に出る | FR-07 |
| test_screens.py::test_csv_download | /analytics の統計の表、CSV（BOM、先頭の列は ts） | FR-05 |
| test_screens.py::test_daily_and_weekly_reports | 起動のときに作った日次・週次レポートを一覧から開ける（図つき） | FR-10・FR-11 |
| test_screens.py::test_phone_width | 幅360px で7画面とも横にはみ出さない | NFR-10 |
| test_screens.py::test_screens_and_api_work_while_the_broker_is_down | Mosquitto を止めると帯「データ更新停止中（最終受信：…）」、操作のボタンを止める、グラフと API は保存済みのデータで動く。起こすとつなぎ直す | NFR-09、FR-09 |

### 性能（tests/perf、`-m perf`）

結果は `var/perf/results.json` に書き、[perf-results.md](perf-results.md) に転記する。

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_nfr01_response.py::test_dashboard_within_one_second | 1年分の模擬データ＋動いている模擬デバイスで、ダッシュボードが1秒以内（50回の最大） | NFR-01 |
| test_nfr01_response.py::test_30_day_chart_within_two_seconds | 30日・8系列のグラフ（ページ＋データ）が2秒以内、全系列に点がある | NFR-01、FR-04 |
| test_nfr01_response.py::test_reference_api_p95_within_300ms | 参照系の API 17種類（30日・365日の集約を含む）がそれぞれ p95 300ms 以内 | NFR-01、FR-09 |
| test_nfr02_ingest.py::test_200_messages_per_second_for_5_minutes | 毎秒200件を5分、送った数と保存した行が一致、拒否・キューあふれ・書き込みの失敗が0、その間の API も p95 300ms 以内 | NFR-02・NFR-03（1秒単位の一括） |
| test_nfr03_storage.py::test_two_years_fit_in_2gb | 2年分（11チャネル）に保持の規則を当てたあとの DB が 2GB 以内、auto_vacuum incremental | NFR-03、FR-02 |

### 配備（CI）

| ジョブ | 確かめること | 根拠 |
|---|---|---|
| demo | `.env` を作って `make demo-init` → `docker compose up -d` で、ブローカー・模擬デバイス・app04 が立ち上がり、ログイン・最新値11チャネル・時刻ずれ0 | 受け入れ基準3、詳細 第11章 |
| systemd | `systemd-analyze verify deploy/systemd/app04.service` | NFR-08、詳細 第10章 |

## P7（v0.9.1、共通仕様 v0.2.9 への追随）

| テスト | 確かめること | 根拠 |
|---|---|---|
| test_notifier.py::test_clock_skew_is_separate_for_each_device・test_event_target | CLOCK_SKEW は対象の機器ごとに知らせ、同じ機器の繰り返しは抑制する。本文にずれた機器・元の時刻・受信時刻との差 | 共通 #66、OQ-4 |
| test_pages.py::test_event_details_of_the_gateway | /events とダッシュボードに、CLOCK_SKEW のずれた機器と元の時刻、DEVICE_OFFLINE・ONLINE の対象の機器。形の違う古い行は生の JSON | 共通 #66、OQ-4・25 |
| test_repository.py::test_dropped_counts_are_summed_by_source（SQLite とインメモリ） | DATA_DROPPED の count を発行元と source ごとに足す（上書きしない）。未知の source、期間の外、形の違う古い行 | 共通 #69、OQ-11 |
| test_pages.py::test_dropped_data_is_shown_by_source | 「少なくとも N 件」と出す。知らない source は名前のまま | 共通 #69、OQ-11 |
| test_data_dropped.py::test_event_is_schema_valid | 作品04が出す DATA_DROPPED（db_writer）が v0.2.9 の必須の形に合う | 共通 #66 |
| test_texts.py::test_limited_is_not_a_failure | limited の文言（%、知らない項目、applied なし、false、無い） | 詳細 第6章、共通 #67、OQ-12・26 |
| test_requests.py::test_limits_of_done_are_kept・test_holds.py::test_limited_follows_the_last_done | limited・applied を残す。保持は続き、最後の done の値に従う | 共通 #67 |
| test_migrate.py::test_existing_requests_have_no_limits_after_the_upgrade・test_repository.py::test_request_round_trip_and_progress | 移行 0005：前からある要求は NULL のまま残る | 詳細 第5章 |
| test_operations_api.py::test_limited_result・test_pages.py::test_limited_is_shown_but_not_as_a_failure | API・要求の経過・直近の要求・保持のカード | 共通 #67、OQ-12 |
| test_mqtt_requests.py::test_limited_comes_back_from_the_device | mcu-cpp-01 の代役が丸めた結果が、gw-01 簡易版の request/ack を通って届く（`-m mqtt`） | 共通 #67 |
| test_mqtt_storage.py::test_simulated_devices_reach_db_and_api | `iotspec-sim run --start now` で流した電文が、時刻ずれと判定されない（`-m mqtt`。CI の demo も同じことを見る） | 共通 #68、OQ-9 |

## 要件との対応（FR-01〜13・NFR-01〜10）

結合は MQTT 結合（`-m mqtt`）・E2E（`-m e2e`）・契約（`make contract`）・性能（`-m perf`）を指す。

| 要件 | 単体・DB・API | 結合 |
|---|---|---|
| FR-01 データ収集 | test_ingestor.py（判定の1〜9）、test_quality_records.py | test_mqtt_storage.py::test_simulated_devices_reach_db_and_api、test_mqtt_boot.py::test_ingest_and_clock_skew_without_clock_skew_event、e2e test_dashboard_shows_the_latest_values、契約 |
| FR-02 保存と集約 | test_maintenance.py（保持の境界、集約と生データの一致） | test_mqtt_notify.py::test_received_values_are_aggregated_per_minute、perf test_two_years_fit_in_2gb |
| FR-03 ダッシュボード | test_pages.py::test_dashboard ほか | e2e test_dashboard_shows_the_latest_values・test_screens_and_api_work_while_the_broker_is_down |
| FR-04 時系列表示 | test_pages.py::test_chart_data・test_chart_resolution_and_range、test_reference_api.py | e2e test_30_day_chart、perf test_30_day_chart_within_two_seconds |
| FR-05 分析 | test_analytics.py（DB・API） | e2e test_csv_download |
| FR-06 手動操作 | test_requests.py、test_operations_api.py | test_mqtt_requests.py::test_request_is_accepted_then_done・test_hold_renews_with_new_request_ids、e2e test_single_operation_shows_progress_until_the_end・test_hold_and_release、契約 |
| FR-07 スケジュール | test_schedules.py | test_mqtt_requests.py::test_schedule_pulse_is_done、e2e test_create_a_schedule |
| FR-08 異常通知 | test_notifier.py、test_senders.py、test_lifecycle.py | test_mqtt_notify.py::test_event_from_the_broker_is_notified_and_recovered |
| FR-09 REST API | test_reference_api.py、test_operations_api.py、test_reports.py::test_notifications_api | perf test_reference_api_p95_within_300ms、e2e test_screens_and_api_work_while_the_broker_is_down |
| FR-10 日次レポート | test_reports.py（単体・DB） | e2e test_daily_and_weekly_reports |
| FR-11 週次レポート | test_reports.py（週次） | e2e test_daily_and_weekly_reports |
| FR-12 認証 | test_auth.py（セッション、CSRF、権限）、test_login.py（ロック）、test_settings.py（トークン） | e2e test_login_is_required_and_wrong_passwords_are_refused、perf・e2e の API はトークンで呼ぶ |
| FR-13 デバイスシミュレータ | test_seed_history.py | test_mqtt_storage.py::test_simulated_devices_reach_db_and_api、e2e・perf・demo の模擬デバイス |
| NFR-01 応答性 | — | perf test_nfr01_response.py（3件） |
| NFR-02 取り込み性能 | test_writer.py（DB、1秒単位のバッチ） | perf test_200_messages_per_second_for_5_minutes |
| NFR-03 ストレージ | test_maintenance.py | perf test_two_years_fit_in_2gb |
| NFR-04 型と静的解析 | CI の lint・typecheck（ruff、mypy strict） | — |
| NFR-05 テスト品質 | CI の test（`pytest --cov`、85%以上） | — |
| NFR-06 時刻 | test_reports.py（日本時間の0時）、test_analytics.py（CSV の日本時間） | — |
| NFR-07 セキュリティ | test_config.py（秘密）、test_cli.py（Argon2 のハッシュ）、test_auth.py（CSRF）、test_settings.py・test_senders.py（秘密を出さない） | — |
| NFR-08 運用 | test_config.py、test_process_lock.py、test_cli.py::test_db_check | CI の systemd |
| NFR-09 可用性 | test_health.py、test_pages.py（切断の帯） | e2e test_screens_and_api_work_while_the_broker_is_down、test_mqtt_boot.py::test_reconnect_after_broker_restart_does_not_repeat_boot |
| NFR-10 使いやすさ | — | e2e test_phone_width |

## 受け入れ基準（MVP）の根拠

要件定義書「受け入れ基準（MVP）」の3つ。

1. **FR-01〜10・12・13 がテスト仕様書に紐付き、結合テストで合格している** — 上の表のとおり、どの要件にも結合の列のテストがある。
   `uv run pytest -m mqtt`・`uv run pytest -m e2e`・`make contract`（10チェック、省略なし）が CI の mqtt・e2e・contract ジョブで合格。
2. **シミュレータの1年分のデータで NFR-01〜03 を満たし、結果を README に載せている** — `uv run pytest -m perf`（1年分の過去データ、
   NFR-03 は2年分）の値を [perf-results.md](perf-results.md) に記録し、README の「品質」に要約を載せた。
3. **`docker compose up` でシミュレータ・ブローカー・本アプリが立ち上がり、デモできる** — CI の demo ジョブ（上の「配備」）。
   手順は README の「デモ」。
