#!/usr/bin/env bash
# Первичная настройка / обновление Energo Bot на сервере (Ubuntu 24.04, host Nginx).
# Запускать из каталога /opt/energo-bot:
#   ./deploy/deploy.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/energo-bot}"
cd "$APP_DIR"

if [ ! -f .env ]; then
  echo "ОШИБКА: $APP_DIR/.env не найден. Скопируйте .env.example и заполните секреты." >&2
  exit 1
fi

echo "→ Проверка .env"
chmod 600 .env

echo "→ Каталоги данных"
mkdir -p data backups/db backups/files
sudo chown -R 10001:10001 data backups

echo "→ Сборка и запуск контейнера"
docker compose -p energo-bot up -d --build

echo "→ Ожидание healthcheck"
for attempt in $(seq 1 40); do
  if curl -fsS http://127.0.0.1:8020/healthz >/dev/null 2>&1; then
    echo "✓ Приложение отвечает"
    break
  fi
  if [ "$attempt" -eq 40 ]; then
    echo "✗ Приложение не поднялось за 80 секунд" >&2
    docker compose -p energo-bot logs --tail=120
    exit 1
  fi
  sleep 2
done

echo "→ Статус"
docker compose -p energo-bot ps
echo "✓ Готово"
