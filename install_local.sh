#!/usr/bin/env bash
# Installs the local review server (http://localhost:8765) as a systemd user service that starts with your session.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/job-agent-review.service <<UNIT
[Unit]
Description=Job agent local review server (opens autofilled applications)
After=graphical-session.target

[Service]
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/review_server.py
Restart=on-failure

[Install]
WantedBy=default.target
UNIT
systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XAUTHORITY XDG_RUNTIME_DIR 2>/dev/null || true
systemctl --user daemon-reload
systemctl --user enable --now job-agent-review.service
systemctl --user restart job-agent-review.service
echo "Review server running: http://localhost:8765"
