#!/bin/sh
# Installs base's services for the current user, started now and at every login, restarted if they stop:
#   deploy/install.sh hub node tunnel     (any of them: the hub's computer runs the three, the others only node)
# macOS: LaunchAgents ~/Library/LaunchAgents/base-<what>.plist, logs in ~/Library/Logs/base/.
# Linux: systemd user units ~/.config/systemd/user/base-<what>.service, logs with `journalctl --user -u base-<what>`.
# The configuration folder found now (BASE_CONFIG_DIR, XDG_CONFIG_HOME/base or ~/.config/base) and the XDG folders set
# now are written into the service, so it does not depend on what a login shell sets: with XDG_CONFIG_HOME set in
# ~/.zshrc only, a service would go without it, herdr would look for its server in the wrong place (no reply box in
# base), and the node would not keep that folder private. Run it again after changing them.
set -eu

REPO=$(cd "$(dirname "$0")/.." && pwd)
UV=$(command -v uv || echo "$HOME/.local/bin/uv")
[ -x "$UV" ] || { echo "uv is not installed (https://docs.astral.sh/uv/)"; exit 1; }
CONF=$("$UV" --directory "$REPO" run python -c 'from base.config import config_dir; print(config_dir())')
PLIST_ENV="<key>BASE_CONFIG_DIR</key><string>$CONF</string>"
UNIT_ENV="Environment=\"BASE_CONFIG_DIR=$CONF\""
for k in XDG_CONFIG_HOME XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME; do
  eval "v=\${$k:-}"
  [ -n "$v" ] || continue
  PLIST_ENV="$PLIST_ENV<key>$k</key><string>$v</string>"
  UNIT_ENV="$UNIT_ENV
Environment=\"$k=$v\""
done
[ $# -gt 0 ] || { echo "usage: $0 hub|node|tunnel ..."; exit 2; }

for what in "$@"; do
  case "$what" in
    hub|node)
      [ -f "$CONF/$what.toml" ] || { echo "missing $CONF/$what.toml (see config/$what.example.toml)"; exit 1; }
      cmd="exec \"$UV\" --directory \"$REPO\" run base $what" ;;
    tunnel)
      CF=$(command -v cloudflared || true)
      [ -n "$CF" ] || { echo "cloudflared is not installed"; exit 1; }
      [ -f "$HOME/.cloudflared/base.yml" ] || { echo "missing ~/.cloudflared/base.yml (see deploy/cloudflared-base.example.yml)"; exit 1; }
      cmd="exec \"$CF\" tunnel --config \"$HOME/.cloudflared/base.yml\" run" ;;
    *) echo "usage: $0 hub|node|tunnel ..."; exit 2 ;;
  esac

  if [ "$(uname)" = Darwin ]; then
    plist="$HOME/Library/LaunchAgents/base-$what.plist"
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/base"
    cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>base-$what</string>
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>-lc</string><string>$cmd</string></array>
  <key>EnvironmentVariables</key><dict>$PLIST_ENV</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/base/$what.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/base/$what.log</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$(id -u)" "$plist" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$plist"
    echo "base-$what: started (log: ~/Library/Logs/base/$what.log)"
  else
    unit="$HOME/.config/systemd/user/base-$what.service"
    mkdir -p "$(dirname "$unit")"
    cat > "$unit" <<EOF
[Unit]
Description=base $what
After=network-online.target

[Service]
$UNIT_ENV
ExecStart=/bin/sh -lc '$cmd'
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "base-$what.service"
    echo "base-$what: started (log: journalctl --user -u base-$what)"
  fi
done

if [ "$(uname)" != Darwin ]; then
  echo "To keep them running while you are logged out: sudo loginctl enable-linger $USER"
fi
