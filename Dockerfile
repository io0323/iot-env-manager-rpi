# 作品04（app04）のデモ用イメージ（docker compose の app04 と sim が使う）。README の「デモ」を参照。
# 実機（Raspberry Pi）には使わない。実機は deploy/systemd/app04.service で動かす。
FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/app04/.venv/bin:$PATH
WORKDIR /opt/app04
# 依存（submodule の iotspec を含む）を先に入れ、ソースだけの変更で入れ直さない
COPY pyproject.toml uv.lock README.md ./
COPY external/iot-common-spec external/iot-common-spec
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev \
    && useradd --system --home-dir /var/lib/app04 --shell /usr/sbin/nologin app04 \
    && mkdir -p /var/lib/app04 && chown app04:app04 /var/lib/app04
USER app04
ENV APP04_DB_PATH=/var/lib/app04/app04.db \
    APP04_STATE_DIR=/var/lib/app04/state \
    APP04_DATA_DIR=/var/lib/app04/data
EXPOSE 8000
CMD ["app04", "serve", "--host", "0.0.0.0", "--port", "8000"]
