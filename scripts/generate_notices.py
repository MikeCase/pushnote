#!/usr/bin/env python3
"""Generate THIRD_PARTY_NOTICES.md for Pushnote.

Run with the project's Linux virtualenv so the Python dependency metadata and
license files are read from the installed distributions:

    .venv/bin/python scripts/generate_notices.py
    .venv/bin/python scripts/generate_notices.py --check

The output is deterministic: packages and crates are sorted and no timestamps
or machine-specific paths are written. Re-run it after a dependency bump.
"""

from __future__ import annotations

import argparse
import email
import json
import re
import subprocess
import sys
import sysconfig
import tomllib
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
THIRD_PARTY = ROOT / "third_party"
DEFAULT_OUTPUT = ROOT / "THIRD_PARTY_NOTICES.md"

# Packages that are only installed on Windows. They are not present in the
# Linux .venv, so their notices and license texts are maintained here.
WINDOWS_ONLY = ("psutil", "sounddevice")

# Table license strings that are clearer than the raw metadata (or where the
# wheel has no license metadata at all).
PYTHON_LICENSE_OVERRIDES = {
    "ctranslate2": "MIT",
    "flatbuffers": "Apache-2.0",
    "faster-whisper": "MIT",
    "huggingface-hub": "Apache-2.0",
    "numpy": "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
    "onnxruntime": "MIT",
    "python-xlib": "LGPL-2.1-or-later",
    "tokenizers": "Apache-2.0",
    "tomli-w": "MIT",
    "tqdm": "MPL-2.0 AND MIT",
}

MIT_BODY = """Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""

LICENSE_FILE_RE = re.compile(
    r"^(?:LICENSE|LICENCE|COPYING|NOTICE)(?:[._-].*)?$", re.IGNORECASE
)


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n"


def read_text(path: Path) -> str:
    return normalize(path.read_text(encoding="utf-8"))


def supplement(name: str) -> str:
    return read_text(THIRD_PARTY / "licenses" / name)


def fence(text: str, lang: str = "text") -> str:
    text = normalize(text).rstrip("\n")
    runs = [len(r) for r in re.findall(r"`+", text)]
    n = max([3] + [r + 1 for r in runs]) if runs else 3
    ticks = "`" * n
    return f"{ticks}{lang}\n{text}\n{ticks}"


def mit_license(copyright_line: str) -> str:
    return f"MIT License\n\n{copyright_line}\n\n{MIT_BODY}"


def canonicalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def escape_table(text: str) -> str:
    return text.replace("|", "\\|")


# ---------------------------------------------------------------------------
# Python runtime packages
# ---------------------------------------------------------------------------


def find_license_files(dist_info: Path) -> list[Path]:
    found: list[Path] = []
    for path in sorted(dist_info.iterdir()):
        if path.is_file() and LICENSE_FILE_RE.match(path.name):
            found.append(path)
    licenses_dir = dist_info / "licenses"
    if licenses_dir.is_dir():
        for path in sorted(licenses_dir.iterdir()):
            if path.is_file() and LICENSE_FILE_RE.match(path.name):
                found.append(path)
    return found


def load_distributions(site_packages: Path) -> dict[str, dict[str, Any]]:
    infos: dict[str, dict[str, Any]] = {}
    for dist_info in sorted(site_packages.glob("*.dist-info")):
        metadata_path = dist_info / "METADATA"
        if not metadata_path.is_file():
            continue
        meta = email.message_from_string(
            metadata_path.read_text(encoding="utf-8", errors="replace")
        )
        name = meta.get("Name")
        version = meta.get("Version")
        if not name or not version:
            continue
        key = canonicalize(name)
        if key == "pushnote":
            continue
        infos[key] = {
            "name": name,
            "version": version,
            "key": key,
            "dir": dist_info,
            "meta": meta,
            "requires": list(meta.get_all("Requires-Dist") or []),
        }
    return infos


def package_license(info: dict[str, Any]) -> str:
    key = info["key"]
    if key in PYTHON_LICENSE_OVERRIDES:
        return PYTHON_LICENSE_OVERRIDES[key]
    meta = info["meta"]
    expr = (meta.get("License-Expression") or "").strip()
    if expr:
        return expr
    raw = (meta.get("License") or "").strip()
    if raw and "\n" not in raw and len(raw) < 64:
        mapping = {
            "MIT License": "MIT",
            "Apache 2.0": "Apache-2.0",
            "Apache-2.0": "Apache-2.0",
            "LGPLv2+": "LGPL-2.1-or-later",
        }
        return mapping.get(raw, raw)
    for classifier in meta.get_all("Classifier") or []:
        if not classifier.startswith("License ::"):
            continue
        if classifier.endswith("MIT License"):
            return "MIT"
        if classifier.endswith("Apache Software License"):
            return "Apache-2.0"
        if classifier.endswith("BSD License"):
            return "BSD-3-Clause"
    return "Unknown"


def runtime_python_packages(
    site_packages: Path, infos: dict[str, dict[str, Any]]
) -> list[str]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    roots = list(pyproject.get("project", {}).get("dependencies", []))
    seen: set[str] = set()
    queue: list[str] = []
    for dep in roots:
        req = Requirement(dep)
        if req.marker is not None and not req.marker.evaluate():
            continue
        queue.append(canonicalize(req.name))

    while queue:
        key = queue.pop(0)
        if key in seen or key in WINDOWS_ONLY:
            continue
        info = infos.get(key)
        if info is None:
            raise SystemExit(
                f"error: runtime package {key!r} is not installed in {site_packages}; "
                "run this script with .venv/bin/python after `uv sync`"
            )
        seen.add(key)
        for raw_req in info["requires"]:
            req = Requirement(raw_req)
            if req.marker is not None and not req.marker.evaluate():
                continue
            queue.append(canonicalize(req.name))
    return sorted(seen)


def package_license_files_block(info: dict[str, Any]) -> str:
    dist_info = info["dir"]
    files = find_license_files(dist_info)
    if not files:
        return ""
    blocks: list[str] = []
    for path in files:
        rel = path.relative_to(dist_info.parent)
        blocks.append(
            f"License file `{rel.as_posix()}` from the installed distribution:\n\n{fence(read_text(path))}"
        )
    return "\n\n".join(blocks)


def render_python_package(info: dict[str, Any], site_packages: Path) -> str:
    key = info["key"]
    name = info["name"]
    version = info["version"]
    lic = package_license(info)
    info["license"] = lic

    parts: list[str] = [f"#### {name} {version} — {lic}"]

    if key == "ctranslate2":
        parts.append(mit_license("Copyright (c) 2018 SYSTRAN, 2019 OpenNMT Authors"))
        parts.append(
            "CTranslate2 wheels bundle the GCC runtime library `libgomp` for "
            "OpenMP support. `libgomp` is distributed under the GNU General "
            "Public License version 3 with the GCC Runtime Library Exception "
            "version 3.1; it is used as a runtime library and does not change "
            "the license of CTranslate2 or Pushnote. See "
            "https://www.gnu.org/licenses/gcc-exception-3.1.html for the "
            "exception text."
        )
        return "\n\n".join(parts)

    if key == "tokenizers":
        parts.append(
            "Tokenizers is licensed under the Apache License, Version 2.0 "
            "(Copyright Hugging Face, Inc. and contributors). The wheel does "
            "not contain a separate LICENSE file; the Apache-2.0 text follows."
        )
        parts.append(fence(supplement("Apache-2.0.txt")))
        return "\n\n".join(parts)

    if key == "onnxruntime":
        pkg_dir = site_packages / "onnxruntime"
        license_path = pkg_dir / "LICENSE"
        notices_path = pkg_dir / "ThirdPartyNotices.txt"
        if not license_path.is_file() or not notices_path.is_file():
            raise SystemExit(
                f"error: onnxruntime license files not found under {pkg_dir}"
            )
        parts.append(
            "License file `onnxruntime/LICENSE` from the installed distribution:\n\n"
            + fence(read_text(license_path))
        )
        parts.append(
            "The following `onnxruntime/ThirdPartyNotices.txt` is included "
            "verbatim from the installed onnxruntime package:"
        )
        parts.append(fence(read_text(notices_path)))
        return "\n\n".join(parts)

    standard = package_license_files_block(info)
    if standard:
        parts.append(standard)
    else:
        print(
            f"warning: no license file in {info['dir'].name} for {name}",
            file=sys.stderr,
        )
        parts.append("No license file was found in the installed wheel.")

    if key == "av":
        parts.append(
            "**Bundled FFmpeg — GPLv3 notice**\n\n"
            "PyAV wheels bundle FFmpeg shared libraries. The PyAV 19.1.0 wheel "
            "bundles FFmpeg 9.1 built with `--enable-gpl --enable-version3 "
            "--enable-libx264 --enable-libx265`. Because it is built with "
            "`--enable-gpl`, the bundled FFmpeg libraries are distributed "
            "under the GNU General Public License version 3 (GPLv3). This "
            "does not change the MIT license of Pushnote's own source code.\n\n"
            "The exact upstream revisions of FFmpeg, x264 and x265 are not "
            "stated in the wheel metadata or in this repository. Source code "
            "for the corresponding versions is available from the upstream "
            "projects:\n\n"
            "- FFmpeg — https://ffmpeg.org/download.html\n"
            "- x264 — https://code.videolan.org/videolan/x264\n"
            "- x265 — https://bitbucket.org/multicoreware/x265_git"
        )
        parts.append(
            "GNU General Public License version 3 text:\n\n"
            + fence(supplement("GPL-3.0.txt"))
        )
        parts.append(
            "**x264 and x265 notices**\n\n"
            "The bundled FFmpeg is linked against x264 and x265, each "
            "licensed under the GNU General Public License, version 2 or "
            "later (GPL-2.0-or-later)."
        )
        parts.append(
            "GNU General Public License version 2 text:\n\n"
            + fence(supplement("GPL-2.0.txt"))
        )

    if key == "tqdm":
        parts.append(
            "tqdm is licensed under `MPL-2.0 AND MIT`. The full Mozilla "
            "Public License 2.0 text follows:\n\n" + fence(supplement("MPL-2.0.txt"))
        )

    if key == "python-xlib":
        parts.append(
            "python-xlib is licensed under the GNU Lesser General Public "
            "License, version 2.1 or later (upstream metadata declares "
            "`LGPLv2+`)."
        )

    return "\n\n".join(parts)


def render_windows_package(name: str) -> str:
    if name == "psutil":
        return "\n\n".join(
            [
                "#### psutil (Windows only, not installed on Linux) — BSD-3-Clause",
                "psutil is a Windows-only runtime dependency of Pushnote "
                "(installed on Windows, not bundled on Linux).",
                """BSD 3-Clause License

Copyright (c) 2009, Giampaolo Rodola. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of psutil nor the names of its contributors may be used to
   endorse or promote products derived from this software without specific
   prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.""",
            ]
        )

    if name == "sounddevice":
        portaudio = """PortAudio Portable Real-Time Audio Library

Copyright (c) 1999-2016 Ross Bencina and Phil Burk

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""
        return "\n\n".join(
            [
                "#### sounddevice (Windows only, not installed on Linux) — MIT + PortAudio",
                "sounddevice is a Windows-only runtime dependency of Pushnote "
                "(installed on Windows, not bundled on Linux).",
                mit_license("Copyright (c) Matthias Geier"),
                "sounddevice bundles PortAudio; the PortAudio license follows:\n\n"
                + portaudio,
                "**Steinberg ASIO SDK attribution**\n\n"
                "The sounddevice Windows wheel includes PortAudio binaries that "
                "carry Steinberg ASIO SDK components/DLLs. ASIO is a trademark "
                "and software of Steinberg Media Technologies GmbH. ASIO is "
                "not enabled by default by Pushnote and is not required for "
                "Pushnote's audio capture; its inclusion in the sounddevice "
                "wheel is attributed here for completeness.",
            ]
        )

    raise SystemExit(f"unhandled Windows-only package: {name}")


# ---------------------------------------------------------------------------
# Rust / Rune
# ---------------------------------------------------------------------------


def cargo_metadata() -> dict[str, Any]:
    proc = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--offline", "--locked"],
        cwd=ROOT / "overlay",
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise SystemExit(
            "error: cargo metadata failed; run from the repository root with "
            "Cargo.lock present and dependencies cached:\n" + proc.stderr.strip()
        )
    return json.loads(proc.stdout)


def rune_revision(metadata: dict[str, Any]) -> str:
    for package in metadata["packages"]:
        if package["name"] == "rune" and package.get("source"):
            source = package["source"]
            if "#" in source:
                return source.rsplit("#", 1)[1]
    return "unknown"


def render_rust() -> tuple[str, list[tuple[str, str, str]]]:
    metadata = cargo_metadata()
    packages = [
        package
        for package in metadata["packages"]
        if package["name"] != "pushnote-overlay"
    ]
    packages.sort(
        key=lambda p: (
            p["name"].lower(),
            p["version"],
            p.get("source") or "",
        )
    )
    rows: list[tuple[str, str, str]] = []
    table = [
        "### Rust crates (overlay and tray)",
        "",
        "The desktop pieces (`pushnote-overlay` and `pushnote-tray`) are built "
        "from `overlay/` and depend on the crates listed below. The list is "
        "generated from `cargo metadata --manifest-path overlay/Cargo.toml`.",
        "",
        "| Crate | Version | License |",
        "| --- | --- | --- |",
    ]
    for package in packages:
        lic = package.get("license") or "see crate source"
        if package.get("license_file"):
            lic = f"{lic} (license-file: {package['license_file']})"
        rows.append((package["name"], package["version"], lic))
        table.append(
            f"| `{escape_table(package['name'])}` | "
            f"{escape_table(package['version'])} | {escape_table(lic)} |"
        )
    table.append("")

    rev = rune_revision(metadata)
    rune = [
        "### Rune",
        "",
        f"Rune is the desktop UI runtime used by the overlay and tray, pinned "
        f"to revision `{rev}` (`https://github.com/anomalyco/rune`).",
        "",
        "Rune is licensed under the MIT License:",
        "",
        mit_license("Copyright (c) 2026 Anomaly"),
        "",
        "Rune's upstream `THIRD_PARTY_NOTICES.md` (rev "
        f"`{rev}`) is reproduced verbatim below. It covers the bundled KaTeX "
        "math fonts, sandboxed LaTeX typesetter components, Chromium Windows "
        "cursor bitmaps (BSD-3-Clause, Copyright 2015 The Chromium Authors), "
        "and Win32 FFI bindings.",
        "",
        fence(
            (THIRD_PARTY / "rune" / "THIRD_PARTY_NOTICES.md").read_text(
                encoding="utf-8"
            ),
            "markdown",
        ),
        "",
        "### rune-svg",
        "",
        "The `rune-svg` crate is licensed under MIT AND BSD-3-Clause. Its "
        "BSD-3-Clause text is reproduced below:",
        "",
        fence(read_text(THIRD_PARTY / "rune" / "rune-svg-LICENSE-BSD-3-CLAUSE.txt")),
        "",
        "### Embedded fonts (Inter and IBM Plex Mono)",
        "",
        "Rune embeds the Inter and IBM Plex Mono font families. Both are "
        "licensed under the SIL Open Font License, Version 1.1. The upstream "
        "license files (copyright line plus the full OFL-1.1 text) are "
        "reproduced below.",
        "",
        "#### Inter — SIL Open Font License 1.1",
        "",
        "Copyright (c) 2016 The Inter Project Authors (https://github.com/rsms/inter)",
        "",
        fence(read_text(THIRD_PARTY / "rune" / "Inter-LICENSE.txt")),
        "",
        "#### IBM Plex Mono — SIL Open Font License 1.1",
        "",
        'Copyright (c) 2017 IBM Corp., Reserved Font Name "Plex"',
        "",
        fence(read_text(THIRD_PARTY / "rune" / "IBMPlexMono-LICENSE.txt")),
        "",
        "### Other Rust crate license texts",
        "",
        "Crates in the table above use MIT, Apache-2.0, BSD-3-Clause, Zlib, "
        "Unlicense, Unicode-3.0, and Apache-2.0 WITH LLVM-exception. The MIT, "
        "Apache-2.0, and BSD-3-Clause texts are reproduced in the Python "
        "section above (for example under `ctranslate2`, `tokenizers`, and "
        "`psutil`); the remaining texts follow.",
        "",
        "#### MIT License (crate notices are in each crate's source distribution)",
        "",
        MIT_BODY,
        "",
        "#### Zlib License",
        "",
        fence(supplement("Zlib.txt")),
        "",
        "#### The Unlicense",
        "",
        fence(supplement("Unlicense.txt")),
        "",
        "#### Unicode License V3",
        "",
        fence(supplement("Unicode-3.0.txt")),
        "",
        "#### Apache License 2.0 with LLVM Exceptions",
        "",
        fence(supplement("Apache-2.0-WITH-LLVM-exception.txt")),
        "",
    ]
    return "\n".join(table + rune), rows


# ---------------------------------------------------------------------------
# Static sections
# ---------------------------------------------------------------------------


def render_models() -> str:
    return """## Models (downloaded at runtime, not redistributed)

Pushnote does not bundle or redistribute model weights. At runtime,
faster-whisper downloads the selected model from Hugging Face into the local
cache. The models used by Pushnote and their licenses are:

| Model / component | Source | License |
| --- | --- | --- |
| OpenAI Whisper | https://github.com/openai/whisper | MIT, Copyright (c) OpenAI |
| `Systran/faster-whisper-*` (CTranslate2 conversions) | https://huggingface.co/Systran | MIT |
| `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (redirects to `dropbox-dash/faster-whisper-large-v3-turbo`) | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | MIT |
| `Systran/faster-distil-whisper-large-v3` | https://huggingface.co/Systran/faster-distil-whisper-large-v3 | MIT |
| Silero VAD v6 ONNX (bundled inside the faster-whisper wheel) | https://github.com/snakers4/silero-vad | MIT, Copyright (c) 2020-present Silero Team |

The MIT license text applies to these models (with the respective copyright
holders above):

""" + fence(
        mit_license(
            "Copyright notices: OpenAI (Whisper); Hugging Face / SYSTRAN (faster-whisper conversions); Silero Team (Silero VAD)"
        )
    )


def render_nvidia() -> str:
    return """## NVIDIA GPU runtime (optional, not bundled)

Pushnote does not bundle or redistribute NVIDIA software. On Windows, the
optional `pushnote[gpu-win]` extra installs these packages separately from
PyPI if the user chooses to enable GPU transcription:

- `nvidia-cublas-cu12` — NVIDIA cuBLAS
- `nvidia-cudnn-cu12` — NVIDIA cuDNN
- `nvidia-cuda-nvrtc-cu12` — NVIDIA CUDA NVRTC

They are proprietary NVIDIA products governed by NVIDIA's own license terms
(including the NVIDIA CUDA Toolkit EULA and the NVIDIA cuDNN Software License
Agreement), not by Pushnote's MIT license. See:

- NVIDIA CUDA Toolkit EULA: https://docs.nvidia.com/cuda/eula/index.html
- NVIDIA cuDNN Software License Agreement: https://docs.nvidia.com/deeplearning/cudnn/latest/reference/eula.html

Without these packages, faster-whisper/CTranslate2 runs on CPU."""


def render_python_runtime() -> str:
    return """## Python runtime

Pushnote's Python wheel does not bundle CPython. Distributions that bundle a
Python runtime (for example a self-contained Windows build) include Python
under the Python Software Foundation License Version 2 (PSF-2.0), with
additional licenses for incorporated components; see
https://docs.python.org/3/license.html. The Linux `.deb` depends on the system
`python3.12` package rather than bundling an interpreter."""


def build(site_packages: Path) -> str:
    infos = load_distributions(site_packages)
    runtime = runtime_python_packages(site_packages, infos)
    for key in runtime:
        infos[key]["license"] = package_license(infos[key])

    # Summary table rows, including Windows-only manual entries.
    rows: list[tuple[str, str, str]] = []
    for key in runtime:
        info = infos[key]
        rows.append((info["name"], info["version"], info["license"]))
    rows.append(("psutil", "win32 only (not installed on Linux)", "BSD-3-Clause"))
    rows.append(
        (
            "sounddevice",
            "win32 only (not installed on Linux)",
            "MIT + PortAudio (MIT)",
        )
    )
    rows.sort(key=lambda row: row[0].lower())

    rust_section, rust_rows = render_rust()

    out: list[str] = []
    out.append(
        "<!-- Generated by scripts/generate_notices.py; do not edit by hand. -->"
    )
    out.append("# Third-Party Notices")
    out.append(
        "Pushnote is distributed under the MIT License (see `LICENSE`). This "
        "file lists the third-party software and assets that Pushnote depends "
        "on or bundles, with summary tables first and full license texts and "
        "notices below."
    )
    out.append(
        "Regenerate this file with `.venv/bin/python scripts/generate_notices.py` "
        "after changing dependencies; verify it with `--check`."
    )

    out.append("## Pushnote")
    out.append(
        "Pushnote is Copyright (c) 2026 Mike Case and licensed under the MIT "
        "License. The full text is in the repository's `LICENSE` file."
    )

    out.append("## Python runtime packages (summary)")
    out.append(
        "Python packages are installed from PyPI for the Linux `.deb`, Windows, "
        "or a local virtualenv. `psutil` and `sounddevice` are Windows-only "
        "and are not installed on Linux."
    )
    py_table = [
        "| Package | Version | License |",
        "| --- | --- | --- |",
    ]
    for name, version, lic in rows:
        py_table.append(
            f"| `{escape_table(name)}` | {escape_table(version)} | "
            f"{escape_table(lic)} |"
        )
    out.append("\n".join(py_table))

    out.append("## Rust crates (summary)")
    out.append(
        "The `pushnote-overlay` and `pushnote-tray` binaries are Rust binaries "
        "built from `overlay/`; their dependency licenses are listed below."
    )
    rust_table = [
        "| Crate | Version | License |",
        "| --- | --- | --- |",
    ]
    for name, version, lic in rust_rows:
        rust_table.append(
            f"| `{escape_table(name)}` | {escape_table(version)} | "
            f"{escape_table(lic)} |"
        )
    out.append("\n".join(rust_table))

    out.append("# Full license texts and notices")
    out.append("## Pushnote")
    out.append("License file `LICENSE`:\n\n" + fence(read_text(ROOT / "LICENSE")))

    out.append("## Python runtime packages")
    for key in sorted(runtime, key=lambda k: infos[k]["name"].lower()):
        out.append(render_python_package(infos[key], site_packages))
    for name in sorted(WINDOWS_ONLY):
        out.append(render_windows_package(name))

    out.append("# Rust / Rune")
    out.append(rust_section)

    out.append("# Models")
    out.append(render_models())

    out.append("# NVIDIA GPU runtime")
    out.append(render_nvidia())

    out.append("# Python runtime")
    out.append(render_python_runtime())

    return "\n\n".join(out).rstrip("\n") + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify THIRD_PARTY_NOTICES.md is up to date instead of writing it",
    )
    parser.add_argument(
        "--site-packages",
        type=Path,
        default=None,
        help="site-packages directory to read installed distributions from",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="output markdown file (default: repo-root THIRD_PARTY_NOTICES.md)",
    )
    args = parser.parse_args()

    site_packages = args.site_packages or Path(sysconfig.get_path("purelib"))
    if not any(site_packages.glob("*.dist-info")):
        print(
            f"error: no installed distributions found in {site_packages}; "
            "run with .venv/bin/python",
            file=sys.stderr,
        )
        return 2

    try:
        content = build(site_packages)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 1

    output = args.output
    if args.check:
        if not output.is_file():
            print(f"error: {output} does not exist", file=sys.stderr)
            return 1
        existing = output.read_text(encoding="utf-8")
        if existing != content:
            print(
                f"{output} is out of date; run "
                "`.venv/bin/python scripts/generate_notices.py`",
                file=sys.stderr,
            )
            return 1
        print(f"{output} is up to date")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    print(f"wrote {output} ({len(content.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
