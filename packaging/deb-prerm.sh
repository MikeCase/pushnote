#!/bin/sh
# Debian prerm for Pushnote: stop auto-starting the user services on removal.
set -e
case "${1:-}" in
    remove|deconfigure)
        if command -v systemctl >/dev/null 2>&1; then
            systemctl --global-disable pushnote.service pushnote-tray.service \
                >/dev/null 2>&1 || true
        fi
        ;;
esac
exit 0
