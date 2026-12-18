#!/usr/bin/env bash
# Дымовой тест: заполняет базу, поднимает сервер, проверяет контрольные цифры по HTTP.
# Использование: bash scripts/smoke.sh   (порт: PORT=8001 bash scripts/smoke.sh)
set -euo pipefail

PORT="${PORT:-8000}"
BASE="http://127.0.0.1:${PORT}"
OUT="$(mktemp)"

python seed.py
uvicorn app.main:app --port "${PORT}" --log-level warning &
SERVER_PID=$!
trap 'kill "${SERVER_PID}" 2>/dev/null || true; rm -f "${OUT}"' EXIT

# ждём готовности сервера до 30 секунд
for _ in $(seq 1 30); do
  if curl -sf "${BASE}/api/summary" -o "${OUT}"; then break; fi
  sleep 1
done
curl -sf "${BASE}/api/summary" -o "${OUT}"

python - "${OUT}" <<'PY'
import json, sys
s = json.load(open(sys.argv[1], encoding="utf-8"))
expected = {"revenue_kopecks": 690000, "cogs_kopecks": 400000, "expenses_kopecks": 129000,
            "profit_kopecks": 161000, "stock_value_kopecks": 280000, "margin_percent": 23.33}
bad = {k: (s.get(k), v) for k, v in expected.items() if s.get(k) != v}
if bad:
    sys.exit(f"Контрольные цифры не сошлись (получено, ожидалось): {bad}")
print("OK: прибыль 161000 коп. (1610 руб.), остальные контрольные цифры совпали")
PY

curl -sf -o /dev/null -w "GET / -> %{http_code}\n" "${BASE}/"
