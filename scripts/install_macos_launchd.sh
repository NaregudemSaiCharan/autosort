#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLIST_DIR="${HOME}/Library/LaunchAgents"
PLIST_FILE="${PLIST_DIR}/com.downloadsorter.agent.plist"
LOG_DIR="${HOME}/Library/Application Support/download-sorter"
PYTHON_BIN="$(command -v python3)"

mkdir -p "${PLIST_DIR}" "${LOG_DIR}"

cat > "${PLIST_FILE}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.downloadsorter.agent</string>

  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>-m</string>
    <string>download_sorter</string>
    <string>start</string>
    <string>--interval</string>
    <string>3600</string>
    <string>--no-console</string>
  </array>

  <key>WorkingDirectory</key>
  <string>${PROJECT_DIR}</string>

  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key>
    <string>${PROJECT_DIR}/src</string>
  </dict>

  <key>RunAtLoad</key>
  <true/>

  <key>KeepAlive</key>
  <true/>

  <key>StandardOutPath</key>
  <string>${LOG_DIR}/launchd.out.log</string>

  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/launchd.err.log</string>
</dict>
</plist>
EOF

echo "Created macOS LaunchAgent at: ${PLIST_FILE}"
echo "To enable and start it now, run:"
echo "  launchctl load -w \"${PLIST_FILE}\""
echo "To stop and remove it:"
echo "  launchctl unload -w \"${PLIST_FILE}\""
