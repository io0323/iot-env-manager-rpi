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
SETTINGS_ENV_PREFIX: Final = "APP04_"
CREDENTIALS_DIRECTORY_ENV: Final = "CREDENTIALS_DIRECTORY"
"""systemd の LoadCredential が渡すディレクトリ。あれば pydantic-settings の secrets_dir にする。"""

# --- state の payload（作品04は計測値と出力を持たない） ---
STATE_MODE: Final = "normal"
"""state の mode。代役 iotspec.sim.devices.app_01 と同じ値。"""

# --- 既定の設定（詳細設計 第10章） ---
DEFAULT_MQTT_URL: Final = "mqtt://localhost:1883"
DEFAULT_STATE_DIR: Final = "./var/state"
DEFAULT_HTTP_HOST: Final = "127.0.0.1"
DEFAULT_HTTP_PORT: Final = 8000

# --- 状態ディレクトリのファイル（詳細設計 第3章） ---
LOCK_FILE_NAME: Final = "app04.lock"
CLEAN_SHUTDOWN_MARKER_NAME: Final = "clean-shutdown"
OS_BOOT_ID_FILE_NAME: Final = "os-boot-id"
CLEAN_SHUTDOWN_MARKER_CONTENT: Final = "clean\n"
"""正常停止の印の中身。これ以外の中身は「壊れている」とみなす。"""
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
"""設定の誤り（NFR-08）。"""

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
"""停止時の state(offline) の発行を待つ上限。"""
