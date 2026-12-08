#!/usr/bin/env bash
# Lista las unidades systemd en fallo y sale con 1 si hay alguna.
# Util despues de un corte de luz o cuando un mini PC vuelve a arrancar.
set -euo pipefail

if ! command -v systemctl >/dev/null 2>&1; then
  echo "No está systemctl. Este script es para Linux con systemd." >&2
  exit 2
fi

systemctl --failed --no-pager

fallidas="$(systemctl list-units --state=failed --no-legend --no-pager || true)"
if printf '%s\n' "${fallidas}" | grep -q '[^[:space:]]'; then
  echo "Hay unidades en fallo."
  exit 1
fi

echo "No hay unidades en fallo."
exit 0
