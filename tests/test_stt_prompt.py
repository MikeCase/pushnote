import math
import struct
import wave

import numpy as np
import pytest

from pushnote.context import Context
from pushnote.stt import build_initial_prompt, decode_wav, load_terms


def test_prompt_from_context():
    ctx = Context(repo="pushnote", branch="main", file="cli.py")
    prompt = build_initial_prompt(ctx, terms=[])
    assert prompt is not None
    assert "repo pushnote" in prompt
    assert "branch main" in prompt
    assert "file cli.py" in prompt


def test_prompt_none_when_empty():
    assert build_initial_prompt(Context(), terms=[]) is None
    assert build_initial_prompt(None, terms=[]) is None


def test_prompt_reads_repo_glossary(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".pushnote.toml").write_text(
        'terms = ["cobra-fang", "kwriteconfig5"]\n', encoding="utf-8"
    )
    ctx = Context(repo="pushnote", cwd=str(tmp_path))
    prompt = build_initial_prompt(ctx)
    assert "cobra-fang" in prompt
    assert "kwriteconfig5" in prompt


def test_glossary_stops_at_git_root(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".pushnote.toml").write_text('terms = ["outer"]\n', encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    assert load_terms(str(sub)) == ["outer"]


def test_glossary_ignores_malformed_and_missing(tmp_path):
    (tmp_path / ".pushnote.toml").write_text("terms = [oops\n", encoding="utf-8")
    assert load_terms(str(tmp_path)) == []
    assert load_terms(None) == []
    assert load_terms(str(tmp_path / "missing")) == []


def test_prompt_caps_words():
    ctx = Context(repo="pushnote", branch="main", file="cli.py")
    terms = [f"term{i}" for i in range(400)]
    prompt = build_initial_prompt(ctx, terms=terms, max_words=50)
    assert prompt is not None
    assert len(prompt.split()) <= 50


def _write_tone(path, frames=1600, rate=16000):
    data = b"".join(
        struct.pack(
            "<h",
            int(500 + 1000 * math.sin(2 * math.pi * 440 * i / rate)),
        )
        for i in range(frames)
    )
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(data)


def test_decode_wav_removes_dc_and_normalizes(tmp_path):
    path = tmp_path / "tone.wav"
    _write_tone(path)
    audio = decode_wav(path)
    assert audio.dtype == np.float32
    assert len(audio) == 1600
    assert abs(float(audio.mean())) < 1e-4
    assert float(np.abs(audio).max()) == pytest.approx(0.9, rel=1e-3)


def test_decode_wav_rejects_non_16bit(tmp_path):
    path = tmp_path / "bad.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 10)
    with pytest.raises(ValueError):
        decode_wav(path)
