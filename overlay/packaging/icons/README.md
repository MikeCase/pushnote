# pushnote icons

Everything here is drawn by `generate.py` (numpy + Pillow) from one 24-unit geometry, so the SVG
sources and the PNG renders are the same marks. Re-run it after changing the geometry or colours:

```sh
python3 generate.py
```

The app mark: a warm-charcoal rounded note tile with one tighter corner (like a page) holding
three amber voice bars; recording swaps the bars for one lit amber dot.

The **tray mark** is a dedicated tray-size variant of that mark, built for 22 px: the same note
tile and voice bars, framed so it reads on dark and light panels alike. Idle is a charcoal tile
inside a bright tungsten-amber frame with amber bars; recording lights the whole tile amber
(charcoal frame) with one charcoal dot. The silhouette is identical in both states and the fill
flips, so idle vs recording is unmistakable at 22 px.

| Path | What |
|---|---|
| `hicolor/scalable/apps/pushnote.svg` | full-colour app icon (24-unit viewBox, scale freely) |
| `hicolor/scalable/apps/pushnote-tray.svg` | full-colour tray icon, idle (themed name `pushnote-tray`) |
| `hicolor/scalable/apps/pushnote-tray-recording.svg` | full-colour tray icon, recording (themed name `pushnote-tray-recording`) |
| `hicolor/png/<N>x<N>/apps/pushnote.png` | full-colour app renders: 16, 22, 24, 32, 48, 64, 128, 256, 512 |
| `tray/pushnote-tray-idle-{22,44}.png` | idle tray pixmaps embedded in `pushnote-tray` |
| `tray/pushnote-tray-recording-{22,44}.png` | recording tray pixmaps embedded in `pushnote-tray` |
| `preview/tray-and-sizes-{dark,light}.png` | review panels: tray marks at 22/24/44 px on dark and light KDE panels, plus the app icon at 22 px and 64…16 px |
| `preview/app-256-on-{dark,light}.png` | the 256 px app icon on panel-coloured backgrounds |

Install: copy `hicolor/` into `~/.local/share/icons/` (or `/usr/share/icons/`). The tray asks for
`pushnote-tray` / `pushnote-tray-recording` by name and also publishes the same artwork as SNI
`IconPixmap`s (embedded from `tray/`), so a host that draws either path shows the coloured mark.
Neither name is `-symbolic`, so Plasma (Breeze) keeps their amber + charcoal colours instead of
recolouring them to the panel text colour. The desktop entry is `../pushnote.desktop`
(`Icon=pushnote`, `Exec=pushnote-tray --settings`).

Palette — the same warm charcoal + tungsten amber as the overlay and the Settings window
(`src/theme.rs`):

- App mark: tile `oklch(0.305 0.012 70)` → `oklch(0.185 0.008 70)`, bars `oklch(0.82 0.145 78)`
  (middle bar `oklch(0.875 0.14 83)`).
- Tray mark, idle: tile `oklch(0.315 0.014 70)` → `oklch(0.195 0.01 70)`, frame and outer bars
  `oklch(0.845 0.155 80)` (middle bar `oklch(0.89 0.145 84)`).
- Tray mark, recording: tile `oklch(0.89 0.145 84)` → `oklch(0.805 0.155 76)`, frame and dot
  `oklch(0.225 0.02 65)` (dot radius 4.7 units).
