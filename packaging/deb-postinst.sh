#!/bin/sh
# Debian postinst for Pushnote (best effort; never fail package install).
set -e
if command -v systemctl >/dev/null 2>&1; then
    systemctl --global-enable pushnote.service pushnote-tray.service >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d /usr/share/icons/hicolor ]; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v kbuildsycoca5 >/dev/null 2>&1; then
    kbuildsycoca5 --noincremental >/dev/null 2>&1 || true
fi
cat <<'EOF'
Pushnote is installed. To start it in your session, run:
  systemctl --user daemon-reload
  systemctl --user enable --now pushnote.service pushnote-tray.service
(or log out and back in). The hotkey is configurable in Settings -> Hotkey.
EOF
exit 0
