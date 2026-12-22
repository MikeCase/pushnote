# pushnote icons

Everything here is drawn by `generate.py` (numpy + Pillow) from one 24-unit geometry, so the SVG
sources and the PNG renders are the same mark. Re-run it after changing the geometry or
colours:

```sh
python3 generate.py
```

The mark: a warm-charcoal rounded note tile with one tighter corner (like a page) holding three
amber voice bars; recording swaps the bars for one lit amber dot.

| Path | What |
|---|---|
| `hicolor/scalable/apps/pushnote.svg` | full-colour app icon (24-unit viewBox, scale freely) |
| `hicolor/png/<N>x<N>/apps/pushnote.png` | full-colour renders: 16, 22, 24, 32, 48, 64, 128, 256, 512 |
| `hicolor/scalable/apps/pushnote-symbolic.svg` | monochrome tray glyph, idle (note outline + bars, `currentColor`) |
| `hicolor/scalable/apps/pushnote-recording-symbolic.svg` | monochrome tray glyph, recording (note outline + dot) |
| `tray/pushnote-tray-idle-{22,44}.png` | coloured tray pixmaps embedded in `pushnote-tray` (idle) |
| `tray/pushnote-tray-recording-{22,44}.png` | coloured tray pixmaps embedded in `pushnote-tray` (recording) |
| `preview/tray-and-sizes-{dark,light}.png` | review panels: 22/44 px tray marks and symbolic glyphs on dark and light KDE panels, plus the app icon at 64…16 px |
| `preview/app-256-on-{dark,light}.png` | the 256 px app icon on panel-coloured backgrounds |

Install: copy `hicolor/` into `~/.local/share/icons/` (or `/usr/share/icons/`). The tray asks for
`pushnote-symbolic` / `pushnote-recording-symbolic` by name and falls back to the embedded
coloured pixmaps when the theme doesn't have them. The desktop entry is
`../pushnote.desktop` (`Icon=pushnote`, `Exec=pushnote-tray --settings`).

Palette: tile `oklch(0.305 0.012 70)` → `oklch(0.185 0.008 70)`, amber bars
`oklch(0.82 0.145 78)` (middle bar `oklch(0.875 0.14 83)`) — the same warm charcoal + tungsten
amber as the overlay and the Settings window (`src/theme.rs`).
