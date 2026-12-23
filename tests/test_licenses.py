"""License metadata and third-party notices checks."""

from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_declares_mit_and_license_files():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]

    assert project["license"] == "MIT"
    assert "LICENSE" in project["license-files"]
    assert "THIRD_PARTY_NOTICES.md" in project["license-files"]
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / "THIRD_PARTY_NOTICES.md").is_file()
    assert (ROOT / "scripts" / "generate_notices.py").is_file()


def test_third_party_notices_mentions_key_components():
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    expected = [
        "faster-whisper",
        "FFmpeg",
        "GPLv3",
        "PyAV",
        "x264",
        "x265",
        "Rune",
        "Inter",
        "IBM Plex Mono",
        "SIL Open Font License",
        "Silero VAD",
        "NVIDIA",
        "python-xlib",
        "LGPL-2.1-or-later",
        "onnxruntime",
        "MPL-2.0",
        "psutil",
        "sounddevice",
        "PortAudio",
        "Steinberg ASIO",
    ]
    missing = [item for item in expected if item not in text]
    assert not missing, f"missing entries in THIRD_PARTY_NOTICES.md: {missing}"
