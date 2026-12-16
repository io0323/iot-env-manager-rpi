# 作品04（app-01）の開発用コマンド。CLAUDE.md「コマンド」も参照。
#
#   make lint typecheck test      静的検査と既定のテスト（単体・DB・API）
#   make mosquitto                Mosquitto を起こす（パスワードは IOTSPEC_MQTT_PASSWORD）
#   make test-mqtt                MQTT 結合テスト（Mosquitto を起こしてから）
#   make contract                 契約テスト iotspec-contract --role app-01
#   make demo-init                デモの準備（.env を読む。パスワードファイル、移行、過去データ、管理者）
#   make test-e2e                 画面の E2E（Playwright。初回は uv run playwright install chromium）
#   make test-perf                性能試験 NFR-01〜03（Mosquitto を起こしてから。10分ほど）
#
# 手元で 1883 番が使われていれば MQTT_HOST_PORT=11883 のように別の番号を渡す。

UV ?= uv
MQTT_HOST_PORT ?= 1883
IOTSPEC_MQTT_PASSWORD ?= iotspec-dev
IOTSPEC_MQTT_URL ?= mqtt://localhost:$(MQTT_HOST_PORT)
CONTRACT_DURATION_S ?= 30
# デモ（docker compose up）の設定と秘密。cp .env.example .env で作る
ENV_FILE ?= .env
DEMO_HISTORY_DAYS ?= 30
DEMO_ADMIN ?= admin
# make が既定値を export するので、デモのコマンドは ENV_FILE を読み直してから実行する
DEMO := set -a && . $(abspath $(ENV_FILE)) && set +a &&
COMPOSE_DEMO := docker compose --env-file $(ENV_FILE)

export MQTT_HOST_PORT IOTSPEC_MQTT_PASSWORD IOTSPEC_MQTT_URL

.PHONY: lint format typecheck test test-mqtt test-e2e test-perf coverage mosquitto mosquitto-down contract demo-init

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

# デモの準備。管理者のパスワードは端末で聞く（DEMO_ADMIN_PASSWORD があればそれを使う。CI 用）
demo-init:
	@test -f $(ENV_FILE) || { echo "make: $(ENV_FILE) がない。cp .env.example .env で作り、秘密を書き換える" >&2; exit 2; }
	$(DEMO) external/iot-common-spec/deploy/mosquitto/gen_passwd.sh
	$(DEMO) $(COMPOSE_DEMO) build app04
	$(DEMO) $(COMPOSE_DEMO) run --rm --no-deps -T app04 app04 db upgrade
	$(DEMO) $(COMPOSE_DEMO) run --rm --no-deps -T app04 app04 seed-history --days $(DEMO_HISTORY_DAYS)
	@$(DEMO) if [ -n "$$DEMO_ADMIN_PASSWORD" ]; then \
		printf '%s\n' "$$DEMO_ADMIN_PASSWORD" | \
		$(COMPOSE_DEMO) run --rm --no-deps -T app04 app04 user create --role admin --name $(DEMO_ADMIN); \
	else \
		$(COMPOSE_DEMO) run --rm --no-deps app04 app04 user create --role admin --name $(DEMO_ADMIN); \
	fi
	@$(DEMO) echo "準備できた。docker compose up で起動し、http://localhost:$${APP04_HTTP_PORT:-8000} に $(DEMO_ADMIN) でログインする"
