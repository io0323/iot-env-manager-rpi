"""作品04（app-01）の数値・上限・既定値。

共通仕様で決まる値（トピック・QoS・送信の上限・品質の判定のしきい値など）は
`iotspec.constants` から読み、ここには作品04で決めた値だけを置く（CLAUDE.md「規約」）。
"""

from __future__ import annotations

from typing import Final

from iotspec.constants import DEVICE_APP_01

# --- 名前 ---
DEVICE_ID: Final = DEVICE_APP_01
"""作品04の device_id。MQTT のユーザー名とクライアント ID も同じ（詳細設計 第10章）。"""
PACKAGE_NAME: Final = "envmgr"
"""fw_version と /health の版を読むパッケージ名。"""
DATA_DROPPED: Final = "DATA_DROPPED"
"""件数を捨てたことを知らせる event の code（共通仕様 第6章）。"""
SETTINGS_ENV_PREFIX: Final = "APP04_"
CREDENTIALS_DIRECTORY_ENV: Final = "CREDENTIALS_DIRECTORY"
"""systemd の LoadCredential が渡すディレクトリ。あれば pydantic-settings の secrets_dir にする。"""

# --- state の payload（作品04は計測値と出力を持たない） ---
STATE_MODE: Final = "normal"
"""state の mode。代役 iotspec.sim.devices.app_01 と同じ値。"""

# --- 既定の設定（詳細設計 第10章） ---
DEFAULT_MQTT_URL: Final = "mqtt://localhost:1883"
DEFAULT_STATE_DIR: Final = "./var/state"
DEFAULT_DATA_DIR: Final = "./var/data"
"""レポートの HTML を置くディレクトリ。"""
DEFAULT_SMTP_PORT: Final = 587
"""メールの送信（STARTTLS）の既定のポート。"""
DEFAULT_HTTP_HOST: Final = "127.0.0.1"
DEFAULT_HTTP_PORT: Final = 8000

# --- 状態ディレクトリのファイル（詳細設計 第3章） ---
LOCK_FILE_NAME: Final = "app04.lock"
CLEAN_SHUTDOWN_MARKER_NAME: Final = "clean-shutdown"
OS_BOOT_ID_FILE_NAME: Final = "os-boot-id"
CLEAN_SHUTDOWN_MARKER_CONTENT: Final = "clean\n"
"""正常停止の印の中身。判定には使わない（有無だけを見る）。"""
OS_BOOT_ID_MAX_LENGTH: Final = 256
"""os-boot-id の1行の長さの上限。超えるもの・空のものは「壊れている」とみなす。"""
LINUX_OS_BOOT_ID_PATH: Final = "/proc/sys/kernel/random/boot_id"
MACOS_OS_BOOT_ID_COMMAND: Final[tuple[str, ...]] = ("sysctl", "-n", "kern.boottime")
OS_BOOT_ID_COMMAND_TIMEOUT_S: Final = 5.0

# --- 終了コード ---
EXIT_OK: Final = 0
EXIT_LOCKED: Final = 1
"""別の app04 が同じ状態ディレクトリで動いている（詳細設計 第3章）。"""
EXIT_CONFIG_ERROR: Final = 2
"""設定の誤り（NFR-08）、未適用の移行。"""

# --- MQTT の再接続（詳細設計 第2章：指数バックオフ 1→30秒） ---
RECONNECT_INITIAL_S: Final = 1.0
RECONNECT_MAX_S: Final = 30.0
RECONNECT_FACTOR: Final = 2.0
MQTT_KEEPALIVE_S: Final = 30
SUBSCRIBE_QOS: Final = 1
"""購読の QoS（詳細設計 第4章）。"""

# --- 送信の上限の待ち ---
PUBLISH_RETRY_INTERVAL_S: Final = 0.05
"""送信の上限に掛かったとき、次に試すまでの間隔。"""

# --- 停止 ---
SHUTDOWN_PUBLISH_TIMEOUT_S: Final = 5.0
"""停止時の発行（DATA_DROPPED、state(offline)）を待つ上限。それぞれに当てる。"""

# --- DB（詳細設計 第5章） ---
DEFAULT_DB_PATH: Final = "./var/app04.db"
DEFAULT_TIMEZONE: Final = "Asia/Tokyo"
"""表示と日付の区切り、定期処理の時刻。保存は UTC。"""
SQLITE_BUSY_TIMEOUT_MS: Final = 5000
MS_PER_S: Final = 1000
MINUTE_MS: Final = 60 * MS_PER_S
HOUR_MS: Final = 60 * MINUTE_MS
DAY_MS: Final = 24 * HOUR_MS

# --- 書き込み経路（第5章） ---
WRITER_QUEUE_CAPACITY: Final = 20_000
WRITER_BATCH_SIZE: Final = 500
WRITER_BATCH_INTERVAL_S: Final = 1.0
WRITER_MAX_RETRIES: Final = 3
"""バッチの再試行の最大回数（初回を含まない）。"""

# --- 集約と保持（第5章） ---
AGGREGATE_1M_LOOKBACK_MIN: Final = 10
AGGREGATE_1H_LOOKBACK_H: Final = 2
RETENTION_RAW_DAYS: Final = 7
RETENTION_1M_DAYS: Final = 90
RETENTION_1H_DAYS: Final = 2 * 365
RETENTION_EVENTS_DAYS: Final = 365
RETENTION_CLOCK_SKEW_DAYS: Final = 365
RETENTION_REQUESTS_DAYS: Final = 365
RETENTION_HOLDS_DAYS: Final = 365
RETENTION_SCHEDULE_RUNS_DAYS: Final = 365
RETENTION_NOTIFICATIONS_DAYS: Final = 365
RETENTION_REPORTS_DAYS: Final = 2 * 365
AGGREGATE_1M_AT_SECOND: Final = 5
AGGREGATE_1H_AT_MINUTE: Final = 5
RETENTION_AT_HOUR: Final = 3
STALE_CHECK_INTERVAL_S: Final = 5
DATA_DROPPED_INTERVAL_S: Final = 60
"""DATA_DROPPED をまとめて出す間隔（OQ-6）。"""

# --- 参照 API（第8章） ---
AUTO_RAW_MAX_H: Final = 6
"""resolution=auto：この時間以下の期間は raw。"""
AUTO_1M_MAX_H: Final = 48
"""resolution=auto：この時間以下の期間は 1m、それより長ければ 1h。"""
PAGE_LIMIT_MAX: Final = 100
EXPORT_CHUNK_ROWS: Final = 10_000
"""CSV の書き出しで一度に読む行数。"""
API_PREFIX: Final = "/api/v1"
API_TOKEN_PREFIX: Final = "app04_"
API_TOKEN_BYTES: Final = 32

# --- 常駐タスクの待ち（第6章） ---
TICKER_MAX_WAIT_S: Final = 5.0
"""次の期限までの待ちの上限。時計が進められたときに気付くため。"""
TICKER_RETRY_S: Final = 1.0
"""処理が例外で終わったとき、次に試すまでの間隔。"""

# --- 保持（第6章「保持」、D1） ---
HOLD_LEASE_S: Final = 60
"""保持の lease_s（固定）。更新はこの3分の1（iotspec の LEASE_RENEW_DIVISOR）ごと。"""
HOLD_MAX_HOURS: Final = 24
HOLD_PRESETS_MIN: Final[tuple[int, ...]] = (15, 60)
"""画面で選ぶ保持時間（分）。ほかに「指定時刻まで」。"""
CONTRACT_LEASE_S: Final = 9
"""契約シナリオだけの lease_s（第11章）。"""

# --- スケジュール（第7章） ---
SCHEDULE_LEASE_S: Final = 60
"""window の lease_s。送り直しはこの3分の1（iotspec の LEASE_RENEW_DIVISOR）ごと。"""
PULSE_DURATION_MAX_S: Final = 600
PULSE_GRACE_S: Final = 60
"""pulse を予定時刻からこの秒数以内に拾えば実行し、過ぎていたら skipped（missed）にする。"""
MISSED_WINDOW_DAYS: Final = 7
"""丸ごと過ぎた window を skipped（missed）として残す日数（OQ-19）。"""
SCHEDULE_NAME_MAX: Final = 64
SCHEDULE_SKIP_IF_MAX: Final = 4
"""skip_if の条件の数。どれか1つが当てはまれば見送る（OQ-16）。"""

# --- レポート（第9章「レポート」、D5） ---
REPORT_AT_HOUR: Final = 6
REPORT_CATCH_UP_DAYS: Final = 7
"""作り損ねたレポートを、起動時に何日前の分まで作り直すか。"""
REPORTS_DIR_NAME: Final = "reports"
"""APP04_DATA_DIR の下の、レポートを置くディレクトリ。"""

# --- 通知（第9章「通知」） ---
NOTIFY_SUPPRESS_MIN: Final = 30
"""同じ dedupe_key の通知を抑制する時間（分）。"""
NOTIFY_OFFLINE_AFTER_S: Final = 5 * 60
NOTIFY_RETRY_S: Final[tuple[int, ...]] = (10, 60, 300)
"""送信に失敗したあと、次に送るまでの秒数。尽きたら failed にする。"""
NOTIFY_CHECK_INTERVAL_S: Final = 5
"""機器の状態（offline の継続・復旧）を見る間隔。stale の判定と同じ。"""
NOTIFY_TIMEOUT_S: Final = 10.0
"""送信1回の上限（OQ-23）。"""
DISCORD_CONTENT_MAX: Final = 2000
"""Discord の本文の上限（Webhook の仕様）。超える分は切る。"""
NOTIFICATIONS_SHOWN: Final = 10
"""/events に出す直近の通知の件数。"""

# --- 認証（第8章「認証と権限」） ---
SESSION_SECRET_MIN_BYTES: Final = 32
SESSION_COOKIE_NAME: Final = "app04_session"
SESSION_MAX_AGE_S: Final = 12 * 60 * 60
CSRF_HEADER: Final = "X-CSRF-Token"
CSRF_TOKEN_BYTES: Final = 32
LOGIN_MAX_FAILURES: Final = 5
LOGIN_LOCK_S: Final = 15 * 60
LOGIN_TRACKED_NAMES_MAX: Final = 10_000
"""失敗を数えるユーザー名の数の上限（知らない名前を送り続けられてもメモリを使い切らない）。"""
USER_NAME_MAX: Final = 64

# --- 画面（第8章「画面の更新」） ---
DASHBOARD_EVENTS: Final = 10
"""ダッシュボードの直近のイベントの件数（基本設計 第5章）。"""
CONTROL_REQUESTS: Final = 10
"""/control に並べる直近の要求の件数。"""
CLOCK_SKEW_SHOWN_H: Final = 24
"""ダッシュボードの機器欄に時刻ずれを出す時間。"""
LINE_GAP_FACTOR: Final = 3
"""点の間隔が周期のこの倍を超えたら線を切る（第5章・第8章）。"""

# --- 過去データの生成（第10章「模擬データ」） ---
SEED_HISTORY_MAX_DAYS: Final = RETENTION_1H_DAYS
"""これより前は保持期間の削除で消えるので作らない。"""
SEED_HISTORY_DEFAULT_SEED: Final = 0
