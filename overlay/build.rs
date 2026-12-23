//! Embeds Pushnote's Windows icon resource in `pushnote-overlay.exe` and `pushnote-tray.exe`.
//!
//! Windows shows an executable's own icon resource on its taskbar button and in shortcuts that
//! point at the exe; without one, `pushnote-tray.exe` gets the generic blank-page icon (Start
//! Menu shortcuts use `IconLocation = <install>\bin\pushnote-tray.exe,0`). The same multi-size
//! `packaging/windows/pushnote.ico` is the installer's `SetupIconFile`.
//!
//! The script does nothing on non-Windows targets, so Linux builds are unaffected.

use std::path::PathBuf;

fn main() {
    // The resource ID `winresource` embeds `set_icon` under; the tray loads it at runtime with
    // `rune::set_app_icon_resource(ICON_RESOURCE_ID)`.
    const ICON_RESOURCE_ID: u16 = 1;

    let manifest_dir = PathBuf::from(
        std::env::var_os("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR"),
    );
    let icon = manifest_dir.join("../packaging/windows/pushnote.ico");
    // Watch the icon on every platform so a changed icon rebuilds the resource on Windows.
    println!("cargo:rerun-if-changed={}", icon.display());

    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    if !icon.is_file() {
        println!(
            "cargo:warning=packaging/windows/pushnote.ico is missing; Windows binaries will have no icon resource"
        );
        return;
    }

    let mut res = winresource::WindowsResource::new();
    res.set_icon_with_id(&icon.to_string_lossy(), &ICON_RESOURCE_ID.to_string());
    res.set("ProductName", "Pushnote");
    res.set("FileDescription", "Pushnote");
    res.set("ProductVersion", env!("CARGO_PKG_VERSION"));
    if let Err(err) = res.compile() {
        panic!("could not compile the Windows icon resource: {err}");
    }
}
