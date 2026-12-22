# Pushnote Browser Bridge

A tiny browser extension that reports the active tab's URL and title to
Pushnote's local daemon so voice notes taken while browsing get a `url` chip
and metadata entry. It talks **only** to `http://127.0.0.1:3947` on this
machine — no network requests, no analytics, no page content. It does not
request incognito access.

The daemon runs a localhost-only bridge (`127.0.0.1:3947`) that accepts
`POST /tab` only with the `X-Pushnote-Bridge: 1` header, and exposes
`GET /health` for checking it is up.

## Install — Brave / Chrome / Chromium

1. Open `brave://extensions` (Brave) or `chrome://extensions` (Chrome/Chromium).
2. Turn on **Developer mode**.
3. Click **Load unpacked** and select this `browser-extension/` folder.
4. Make sure Pushnote is running, then open a tab and check the bridge:

   ```sh
   curl http://127.0.0.1:3947/health
   # {"ok": true}
   ```

The extension reports on tab switches, tab updates, window focus, startup,
install, and once a minute as a safety net. Only `http://`/`https://` tabs are
reported.

## Install — Firefox variant

The main `manifest.json` is Chromium MV3. For Firefox, a `manifest.firefox.json`
is included (MV3 with `background.scripts` and a Gecko id). Firefox's
"Load Temporary Add-on" expects a `manifest.json`, so copy this folder and
replace `manifest.json` with `manifest.firefox.json` before loading it from
`about:debugging#/runtime/this-firefox` → **Load Temporary Add-on**. Chromium
browsers are the primary supported targets.

## Privacy

- The extension sends only the active tab's `url` and `title` to
  `http://127.0.0.1:3947/tab` on localhost.
- The daemon keeps the latest tab in memory and only attaches it to a note
  when the active window is a browser and the report is fresh (under 24 hours).
- No page text, cookies, or browsing history is collected.

## Changing the port

The daemon reads `PUSHNOTE_BRIDGE_PORT` (default `3947`). If you change it,
update `host_permissions` and `BRIDGE_URL` in the extension to match.
