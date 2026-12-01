#!/bin/bash
# Make Tailscale + GNOME Remote Desktop ready on every boot.
# Run once on the Jetson as the desktop user (sudo used only for system services).
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REAL_USER="${SUDO_USER:-$(id -un)}"
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
  REAL_USER="$SUDO_USER"
fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
UID_NUM="$(id -u "$REAL_USER")"
RUNTIME="/run/user/${UID_NUM}"

as_user() {
  if [ "$(id -u)" -eq 0 ]; then
    sudo -u "$REAL_USER" \
      XDG_RUNTIME_DIR="$RUNTIME" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=${RUNTIME}/bus" \
      "$@"
  else
    "$@"
  fi
}

if ! command -v tailscale >/dev/null 2>&1; then
  echo "Tailscale is not installed. Install it first, then re-run this script." >&2
  exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
  systemctl enable --now tailscaled.service
  loginctl enable-linger "$REAL_USER" || true
else
  if ! systemctl is-enabled tailscaled >/dev/null 2>&1; then
    echo "Enabling Tailscale (needs sudo)..."
    sudo systemctl enable --now tailscaled.service
  fi
  if [ "$(loginctl show-user "$REAL_USER" -p Linger --value 2>/dev/null || true)" != "yes" ]; then
    echo "Enabling linger for $REAL_USER (needs sudo)..."
    sudo loginctl enable-linger "$REAL_USER" || true
  fi
fi

# Keep the logged-in Tailscale node wanting to run after reboot.
if ! as_user tailscale status >/dev/null 2>&1; then
  echo "Tailscale is installed but not logged in. On the Jetson run:" >&2
  echo "  tailscale up" >&2
  echo "Then approve the device in the Tailscale admin console and re-run this script." >&2
  exit 1
fi

as_user systemctl --user enable --now gnome-remote-desktop.service

# RDP credentials are set once by the operator. Optional override:
#   RDP_USER=spot RDP_PASS='...' bash scripts/setup_remote_access.sh
if [ -n "${RDP_USER:-}" ] && [ -n "${RDP_PASS:-}" ]; then
  as_user grdctl rdp set-credentials "$RDP_USER" "$RDP_PASS"
fi

as_user gsettings set org.gnome.desktop.remote-desktop.rdp enable true
as_user gsettings set org.gnome.desktop.remote-desktop.rdp view-only false
as_user gsettings set org.gnome.desktop.remote-desktop.rdp screen-share-mode mirror-primary
as_user grdctl rdp enable || true

install -d -o "$REAL_USER" -g "$REAL_USER" -m 0755 "$REAL_HOME/.config/autostart"
sed "s|REPLACE_WITH_APP_DIR|${APP_DIR}|g" \
  "$APP_DIR/deploy/spot-tailscale-rdp.desktop" \
  > "$REAL_HOME/.config/autostart/spot-tailscale-rdp.desktop"
chown "$REAL_USER:$REAL_USER" "$REAL_HOME/.config/autostart/spot-tailscale-rdp.desktop"
chmod 0644 "$REAL_HOME/.config/autostart/spot-tailscale-rdp.desktop"
chmod 0755 "$APP_DIR/scripts/ensure_remote_access.sh"

as_user "$APP_DIR/scripts/ensure_remote_access.sh" || true

TS_IP="$(as_user tailscale ip -4 2>/dev/null | head -n1 || true)"
HOST_NAME="$(hostname)"

echo
echo "Remote access is configured for boot."
echo "  Jetson hostname : $HOST_NAME"
echo "  Tailscale IPv4  : ${TS_IP:-unknown}"
echo "  RDP port        : 3389"
echo "  Operator page   : http://${TS_IP:-<tailscale-ip>}:8000"
echo
echo "From a phone or laptop on the same Tailscale account:"
echo "  1. Open Tailscale and confirm ${HOST_NAME} is online."
echo "  2. Remote Desktop to ${TS_IP:-<tailscale-ip>} (port 3389)."
echo "  3. Sign in with the GNOME Remote Desktop username/password set on this Jetson."
echo
if ! as_user grdctl status 2>/dev/null | grep -q 'Status: enabled'; then
  echo "WARNING: RDP does not look enabled. Set credentials once:" >&2
  echo "  grdctl rdp set-credentials YOUR_USER YOUR_PASS" >&2
  echo "  grdctl rdp enable" >&2
fi
