#!/bin/sh
# Запуск backend.
#   UVICORN_RELOAD=true      — автоперезагрузка при изменении кода (разработка)
#   UVICORN_WORKERS=N        — число процессов (продакшен; несовместимо с reload)
#   FORWARDED_ALLOW_IPS=...  — адреса reverse-proxy, которым доверяем X-Forwarded-For
#                              (нужно для корректных лимитов по IP за nginx/traefik).
#                              Не ставьте "*", если backend доступен напрямую:
#                              клиент сможет подделать свой IP.
set -e

UPLOAD_DIR="${UPLOAD_DIR:-/app/uploads}"
mkdir -p "$UPLOAD_DIR"

# Тома, созданные старыми версиями образа (запуск от root), принадлежат root —
# передаём их пользователю app один раз.
if [ "$(id -u)" = "0" ]; then
    if [ "$(stat -c %U "$UPLOAD_DIR")" != "app" ]; then
        chown -R app:app "$UPLOAD_DIR"
    fi
    RUN_AS="setpriv --reuid=app --regid=app --init-groups"
else
    RUN_AS=""
fi

set -- uvicorn app.main:app --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}"

if [ "${UVICORN_RELOAD:-false}" = "true" ]; then
    set -- "$@" --reload
elif [ -n "${UVICORN_WORKERS:-}" ]; then
    set -- "$@" --workers "$UVICORN_WORKERS"
fi

exec $RUN_AS "$@"
