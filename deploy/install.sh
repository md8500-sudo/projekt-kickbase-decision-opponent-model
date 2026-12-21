#!/usr/bin/env bash
set -euo pipefail

# One-Command Installer für Ubuntu (getestet für Ubuntu 24.04 / 26.04 LTS)
# Ausführung auf dem Server: sudo bash deploy/install.sh

APP_DIR="/opt/kickbase-bot"
SERVICE_USER="kickbase"
SERVICE_NAME="kickbase-bot"
PORT="${PORT:-8080}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Bitte als root ausführen: sudo bash deploy/install.sh"
  exit 1
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> 1/5 Pakete prüfen (python3, git, curl)..."
apt-get update -qq
apt-get install -y -qq python3 git curl

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "    Python ${PY_VER} gefunden."

echo "==> 2/5 System-User '${SERVICE_USER}' und Verzeichnis '${APP_DIR}' einrichten..."
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --create-home --shell /bin/bash "${SERVICE_USER}"
fi

mkdir -p "${APP_DIR}/data"
if [[ "${SRC_DIR}" != "${APP_DIR}" ]]; then
  cp -a "${SRC_DIR}/." "${APP_DIR}/"
fi

echo "==> 3/5 Konfiguration (.env) prüfen..."
ENV_FILE="${APP_DIR}/.env"
if [[ ! -f "${ENV_FILE}" ]]; then
  cp "${APP_DIR}/deploy/.env.example" "${ENV_FILE}"
  # Zufälliges Dashboard-Passwort generieren, damit das UI sofort geschützt ist
  GEN_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(14))')"
  sed -i "s|^DASHBOARD_PASSWORD=.*|DASHBOARD_PASSWORD=${GEN_PW}|" "${ENV_FILE}"
  chmod 600 "${ENV_FILE}"
  echo ""
  echo "    Neue ${ENV_FILE} wurde erstellt!"
  echo "    Dashboard Login: Benutzer 'admin' | Passwort: ${GEN_PW}"
  echo "    (Kickbase-Login & Telegram kannst du gleich bequem im Web-UI unter 'Einstellungen' eintragen.)"
  echo ""
else
  chmod 600 "${ENV_FILE}"
  echo "    Bestehende ${ENV_FILE} bleibt unverändert."
fi

chown -R "${SERVICE_USER}:${SERVICE_USER}" "${APP_DIR}"

echo "==> 4/5 systemd-Service '${SERVICE_NAME}' installieren und starten..."
sed "s|--port 8080|--port ${PORT}|g" "${APP_DIR}/deploy/kickbase-bot.service" \
  > "/etc/systemd/system/${SERVICE_NAME}.service"

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

# Falls UFW aktiv ist, Port freigeben
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  echo "    UFW aktiv — gebe Port ${PORT}/tcp frei..."
  ufw allow "${PORT}/tcp" >/dev/null
fi

echo "==> 5/5 Healthcheck..."
sleep 2
if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null; then
  SERVER_IP="$(hostname -I | awk '{print $1}')"
  echo ""
  echo "============================================================"
  echo " Kickbase Decision Bot läuft erfolgreich!"
  echo " Web-Dashboard: http://${SERVER_IP}:${PORT}"
  echo " Status prüfen: systemctl status ${SERVICE_NAME}"
  echo " Live-Logs:     journalctl -u ${SERVICE_NAME} -f"
  echo "============================================================"
else
  echo "Warnung: Healthcheck fehlgeschlagen. Logs prüfen mit:"
  echo "  journalctl -u ${SERVICE_NAME} -n 50 --no-pager"
  exit 1
fi
