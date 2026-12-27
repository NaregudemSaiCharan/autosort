#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_DIR="${HOME}/.config/systemd/user"
SERVICE_FILE="${SERVICE_DIR}/download-sorter.service"
PYTHON_BIN="$(command -v python3)"

mkdir -p "${SERVICE_DIR}"

cat > "${SERVICE_FILE}" <<EOF
[Unit]
Description=Download Sorter Background Daemon (hourly)
After=default.target

[Service]
Type=simple
WorkingDirectory=${PROJECT_DIR}
Environment="PYTHONPATH=${PROJECT_DIR}/src"
ExecStart=${PYTHON_BIN} -m download_sorter start --interval 3600 --no-console
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF

echo "Created user systemd service at: ${SERVICE_FILE}"
echo "To enable and start it now, run:"
echo "  systemctl --user daemon-reload"
echo "  systemctl --user enable --now download-sorter.service"
echo "To check status:"
echo "  systemctl --user status download-sorter.service"
