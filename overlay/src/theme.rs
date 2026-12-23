// Shared by both binaries (pushnote-overlay and pushnote-tray); each uses a subset.
#![allow(dead_code)]

//! The card's look: warm charcoal, one tungsten-amber accent, and a two-family pairing.
//!
//! Fira Sans carries the spoken part (the transcript, buttons, hints); IBM Plex Mono carries the
//! machine-made parts (context chips, keycaps). Both are installed system fonts, named in
//! `AppSpec::families` with platform fallbacks; nothing is bundled.

use rune::{oklch, Color, TextStyle};

/// CSS family lists resolved from the system fonts, with fallbacks for each platform. Fira Sans
/// and IBM Plex Mono are the intended faces; Windows falls back to Segoe UI and Consolas
/// (Cascadia Mono when installed), so text renders even where the pair isn't installed.
pub const SANS: &str = "Fira Sans, Noto Sans, Segoe UI, sans-serif";
pub const MONO: &str = "IBM Plex Mono, Fira Mono, Cascadia Mono, Consolas, ui-monospace, monospace";

// ---------------------------------------------------------------- surface

/// Card fill: warm near-black so the card separates from both light and dark windows behind it.
pub fn card() -> Color {
    oklch(0.205, 0.008, 70.0)
}

/// Hairline around the card, just enough to read as an edge over dark content.
pub fn card_edge() -> Color {
    Color::WHITE.alpha(0.075)
}

/// Large soft shadow under the card.
pub fn shadow() -> Color {
    Color::BLACK.alpha(0.48)
}

/// Tight contact shadow that seats the card.
pub fn contact() -> Color {
    Color::BLACK.alpha(0.32)
}

pub fn separator() -> Color {
    Color::WHITE.alpha(0.06)
}

// ---------------------------------------------------------------- ink

/// Primary ink for the transcript.
pub fn ink() -> Color {
    oklch(0.965, 0.007, 82.0)
}

/// Secondary ink: destination, ghost button, keycap legends.
pub fn ink_soft() -> Color {
    oklch(0.82, 0.011, 78.0)
}

/// Muted ink: eyebrow, chip keys, hint labels.
pub fn ink_muted() -> Color {
    oklch(0.69, 0.014, 76.0)
}

/// Faint ink: empty-field placeholder.
pub fn ink_faint() -> Color {
    oklch(0.54, 0.012, 76.0)
}

// ---------------------------------------------------------------- accent (tungsten amber)

/// The single accent: the tally light, the selection, the Save button.
pub fn amber() -> Color {
    oklch(0.815, 0.142, 76.0)
}

pub fn amber_hover() -> Color {
    oklch(0.87, 0.128, 80.0)
}

pub fn amber_press() -> Color {
    oklch(0.76, 0.138, 73.0)
}

/// Ink on top of amber.
pub fn amber_ink() -> Color {
    oklch(0.235, 0.035, 62.0)
}

/// Highlight behind the preselected transcript.
pub fn selection() -> Color {
    amber().alpha(0.33)
}

// ---------------------------------------------------------------- pieces

/// Context chip pill.
pub fn pill() -> Color {
    Color::WHITE.alpha(0.048)
}

pub fn pill_edge() -> Color {
    Color::WHITE.alpha(0.055)
}

/// Destination picker pill while hovered and pressed (it looks like a chip at rest and lights
/// up under the pointer, so it reads as clickable without shouting).
pub fn picker_fill_hover() -> Color {
    Color::WHITE.alpha(0.10)
}

pub fn picker_edge_hover() -> Color {
    Color::WHITE.alpha(0.17)
}

pub fn picker_fill_press() -> Color {
    Color::WHITE.alpha(0.13)
}

/// Keycap face and edge.
pub fn key_fill() -> Color {
    Color::WHITE.alpha(0.065)
}

pub fn key_edge() -> Color {
    Color::WHITE.alpha(0.075)
}

/// Ghost (Discard) button.
pub fn ghost_edge() -> Color {
    Color::WHITE.alpha(0.125)
}

pub fn ghost_edge_hover() -> Color {
    Color::WHITE.alpha(0.21)
}

pub fn ghost_fill_hover() -> Color {
    Color::WHITE.alpha(0.06)
}

pub fn ghost_fill_press() -> Color {
    Color::WHITE.alpha(0.10)
}

// ---------------------------------------------------------------- settings window

/// Window background: one step deeper than the cards that sit on it.
pub fn window_bg() -> Color {
    oklch(0.160, 0.007, 70.0)
}

/// Inset text field on a card.
pub fn input_fill() -> Color {
    oklch(0.150, 0.007, 70.0)
}

pub fn input_edge() -> Color {
    Color::WHITE.alpha(0.09)
}

/// Something is wrong with this field (border and message).
pub fn error() -> Color {
    oklch(0.72, 0.15, 32.0)
}

pub fn error_fill() -> Color {
    error().alpha(0.10)
}

pub fn error_edge() -> Color {
    error().alpha(0.6)
}

/// A chosen option pill, the focused sidebar item, the "Default" badge.
pub fn chosen_fill() -> Color {
    amber().alpha(0.15)
}

pub fn chosen_fill_hover() -> Color {
    amber().alpha(0.22)
}

pub fn chosen_edge() -> Color {
    amber().alpha(0.55)
}

/// Hover and press washes for rows, nav items, ghost buttons.
pub fn wash_hover() -> Color {
    Color::WHITE.alpha(0.055)
}

pub fn wash_press() -> Color {
    Color::WHITE.alpha(0.095)
}

/// Switch track when off.
pub fn track_off() -> Color {
    Color::WHITE.alpha(0.14)
}

/// Switch knob and other bright little solids.
pub fn knob() -> Color {
    oklch(0.97, 0.006, 80.0)
}

// ---------------------------------------------------------------- type

/// The transcript: sized to be read at a glance from a seated distance.
pub const TRANSCRIPT: TextStyle = TextStyle::new(17.5, 400.0).lh(27.0);
/// Small tracked eyebrow label ("VOICE NOTE").
pub const EYEBROW: TextStyle = TextStyle::new(10.0, 600.0).tracking(1.3);
/// Arrow in front of the destination name.
pub const ARROW: TextStyle = TextStyle::new(13.0, 500.0).lh(14.0);
/// Destination name.
pub const DESTINATION: TextStyle = TextStyle::new(12.5, 500.0);
/// Key half of a context chip.
pub const CHIP_KEY: TextStyle = TextStyle::new(9.5, 600.0).tracking(0.9);
/// Value half of a context chip, or a chip without a key.
pub const CHIP_VALUE: TextStyle = TextStyle::new(11.5, 400.0).mono();
/// Keycap legend.
pub const KEYCAP: TextStyle = TextStyle::new(10.0, 500.0).mono();
/// Hint text beside keycaps.
pub const HINT: TextStyle = TextStyle::new(11.0, 400.0);
/// Button labels.
pub const BUTTON: TextStyle = TextStyle::new(12.5, 600.0);

// Settings window: same two families, one step down in scale.

/// App name in the settings header.
pub const WINDOW_TITLE: TextStyle = TextStyle::new(15.0, 600.0).lh(18.0);
/// Pane heading ("Notes apps").
pub const PANE_TITLE: TextStyle = TextStyle::new(18.0, 600.0).lh(22.0);
/// A notes app's name on its card.
pub const SINK_TITLE: TextStyle = TextStyle::new(13.5, 600.0).lh(18.0);
/// Card heading ("DEFAULT NOTES APP").
pub const SECTION: TextStyle = TextStyle::new(10.5, 600.0).tracking(1.2);
/// Row title.
pub const ROW: TextStyle = TextStyle::new(13.0, 400.0).lh(17.0);
/// Row description and other helper text.
pub const DESC: TextStyle = TextStyle::new(11.5, 400.0).lh(16.0);
/// Sidebar item.
pub const NAV: TextStyle = TextStyle::new(12.5, 500.0);
/// Header status pill.
pub const STATUS: TextStyle = TextStyle::new(11.5, 500.0);
/// Option pill label.
pub const CHOICE: TextStyle = TextStyle::new(12.0, 500.0);
/// Text field (names, words).
pub const INPUT: TextStyle = TextStyle::new(12.5, 400.0).lh(17.0);
/// Text field for paths, URLs, IDs, numbers.
pub const INPUT_MONO: TextStyle = TextStyle::new(12.0, 400.0).lh(17.0).mono();
/// Unit suffix after a number field ("ms", "s").
pub const UNIT: TextStyle = TextStyle::new(11.5, 400.0);
/// Validation message under a field.
pub const ERROR: TextStyle = TextStyle::new(11.5, 400.0).lh(15.0);
/// "DEFAULT" badge.
pub const BADGE: TextStyle = TextStyle::new(9.5, 600.0).tracking(0.9);
/// Version and config path in the sidebar foot.
pub const FOOT_MONO: TextStyle = TextStyle::new(10.0, 400.0).lh(14.0).mono();
/// Small header buttons inside a notes-app card ("Make default", "Remove").
pub const SMALL_BUTTON: TextStyle = TextStyle::new(11.5, 500.0);
/// The full-width "Add notes app" button.
pub const ADD_BUTTON: TextStyle = TextStyle::new(12.5, 500.0);
/// Upper-case type tag beside a notes app's description ("NOTECRAFT").
pub const TYPE_TAG: TextStyle = TextStyle::new(9.5, 600.0).tracking(1.0);
/// A type's name in the "Add notes app" chooser.
pub const CHOOSER_TITLE: TextStyle = TextStyle::new(13.0, 500.0).lh(17.0);
/// dBFS readout beside the speech-threshold slider ("≈ −39 dBFS").
pub const DBFS: TextStyle = TextStyle::new(11.5, 400.0).mono();
/// A Whisper model's cache status under the picker ("Downloaded", "Not downloaded").
pub const MODEL_STATUS: TextStyle = TextStyle::new(12.0, 400.0).lh(16.0);
/// Keycaps in the Hotkey pane ("Ctrl", "Alt", "N").
pub const HOTKEY_KEY: TextStyle = TextStyle::new(12.0, 500.0).mono();
