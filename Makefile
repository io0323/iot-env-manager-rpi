# 作品04（app-01）の開発用コマンド。CLAUDE.md「コマンド」も参照。
#
#   make lint typecheck test      静的検査と既定のテスト（単体・DB・API）
#   make mosquitto                Mosquitto を起こす（パスワードは IOTSPEC_MQTT_PASSWORD）
#   make test-mqtt                MQTT 結合テスト（Mosquitto を起こしてから）
#   make contract                 契約テスト iotspec-contract --role app-01
#   make test-e2e                 画面の E2E（Playwright。初回は uv run playwright install chromium）
#   make test-perf                性能試験 NFR-01〜03（Mosquitto を起こしてから。10分ほど）
#
# 手元で 1883 番が使われていれば MQTT_HOST_PORT=11883 のように別の番号を渡す。

UV ?= uv
MQTT_HOST_PORT ?= 1883
IOTSPEC_MQTT_PASSWORD ?= iotspec-dev
IOTSPEC_MQTT_URL ?= mqtt://localhost:$(MQTT_HOST_PORT)
CONTRACT_DURATION_S ?= 30

export MQTT_HOST_PORT IOTSPEC_MQTT_PASSWORD IOTSPEC_MQTT_URL

.PHONY: lint format typecheck test test-mqtt test-e2e test-perf coverage mosquitto mosquitto-down contract

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .

typecheck:
	$(UV) run mypy

test:
	$(UV) run pytest

coverage:
	$(UV) run pytest --cov --cov-report=term-missing

mosquitto:
	external/iot-common-spec/deploy/mosquitto/gen_passwd.sh
	docker compose up -d --wait mosquitto

mosquitto-down:
	docker compose down

test-mqtt: mosquitto
	$(UV) run pytest -m mqtt

test-e2e: mosquitto
	$(UV) run pytest -m e2e

test-perf: mosquitto
	$(UV) run pytest -m perf -s

contract: mosquitto
	APP04_MQTT_URL=$(IOTSPEC_MQTT_URL) APP04_MQTT_PASSWORD=$(IOTSPEC_MQTT_PASSWORD) \
		$(UV) run iotspec-contract --role app-01 \
		--target-cmd "$(UV) run app04 --contract-scenario" \
		--duration-s $(CONTRACT_DURATION_S) \
		--junit contract-app-01.xml
