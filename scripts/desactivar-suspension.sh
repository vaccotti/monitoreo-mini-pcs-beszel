#!/usr/bin/env bash
# Evita que un mini PC Debian o Ubuntu se duerma.
# Un equipo en suspension parece caido en Beszel.
#
# Enmascara sleep, suspend, hibernate y hybrid-sleep, y deja logind
# sin acciones de suspension. El cambio de logind se aplica al reiniciar.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Hay que ejecutarlo como root: sudo $0" >&2
  exit 1
fi

echo "Enmascarando suspensión, hibernación y suspensión híbrida..."
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

directorio="/etc/systemd/logind.conf.d"
archivo="${directorio}/sin-suspension.conf"
mkdir -p "${directorio}"
cat > "${archivo}" <<'EOF'
[Login]
HandleSuspendKey=ignore
HandleHibernateKey=ignore
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
IdleAction=ignore
EOF
chmod 644 "${archivo}"

echo "Listo. ${archivo} queda aplicado al reiniciar el equipo."
echo "No reinicies systemd-logind en caliente: cierra las sesiones abiertas."
echo
echo "Unidades systemd en fallo ahora mismo:"
systemctl --failed --no-pager || true
