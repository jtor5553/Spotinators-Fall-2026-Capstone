#!/bin/bash
# Runs at desktop login. Waits for Tailscale, keeps GNOME RDP enabled, writes
# connection info for the operator. Safe to run repeatedly.
set -euo pipefail

STATUS_DIR="${XDG_RUNTIME_DIR:-/tmp}/spot-cone"
STATUS_FILE="${STATUS_DIR}/remote-access.txt"
mkdir -p "$STATUS_DIR"

wait_for_tailscale() {
  local i
  for i in $(seq 1 60); do
    if tailscale status >/dev/null 2>&1; then
      if tailscale ip -4 >/dev/null 2>&1; then
        return 0
      fi
    fi
    sleep 2
  done
  return 1
}

ensure_rdp() {
  systemctl --user start gnome-remote-desktop.service 2>/dev/null || true
  gsettings set org.gnome.desktop.remote-desktop.rdp enable true 2>/dev/null || true
  gsettings set org.gnome.desktop.remote-desktop.rdp view-only false 2>/dev/null || true
  gsettings set org.gnome.desktop.remote-desktop.rdp screen-share-mode mirror-primary 2>/dev/null || true
  grdctl rdp enable >/dev/null 2>&1 || true
}

TS_OK=0
TS_IP=""
if wait_for_tailscale; then
  TS_OK=1
  TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
fi

ensure_rdp

RDP_ENABLED=0
if grdctl status 2>/dev/null | grep -q 'Status: enabled'; then
  RDP_ENABLED=1
fi

{
  echo "Jetson remote access"
  echo "time=$(date -Is)"
  echo "hostname=$(hostname)"
  echo "tailscale_ok=${TS_OK}"
  echo "tailscale_ip=${TS_IP}"
  echo "rdp_enabled=${RDP_ENABLED}"
  echo "rdp_port=3389"
  echo "operator_page=http://${TS_IP:-127.0.0.1}:8000"
  if [ "$TS_OK" -eq 1 ] && [ "$RDP_ENABLED" -eq 1 ]; then
    echo "ready=1"
    echo "connect=Remote Desktop to ${TS_IP}:3389 over Tailscale"
  else
    echo "ready=0"
  fi
} > "$STATUS_FILE"

if command -v notify-send >/dev/null 2>&1; then
  if [ "$TS_OK" -eq 1 ] && [ "$RDP_ENABLED" -eq 1 ]; then
    notify-send -a "Spot Cone" "Remote desktop ready" \
      "Tailscale ${TS_IP} — RDP port 3389"
  elif [ "$TS_OK" -eq 0 ]; then
    notify-send -a "Spot Cone" "Tailscale not ready" \
      "Remote desktop will work after Tailscale connects."
  else
    notify-send -a "Spot Cone" "RDP not enabled" \
      "Run: grdctl rdp set-credentials USER PASS && grdctl rdp enable"
  fi
fi

exit 0
