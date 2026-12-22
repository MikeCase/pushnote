from pushnote.audio import AudioRecorder
from pushnote.config import AudioConfig


def test_command_without_source_omits_target(tmp_path):
    rec = AudioRecorder(AudioConfig(source=""), tmp_path)
    cmd = rec.command()
    assert cmd[0] == "pw-record"
    assert not any(arg.startswith("--target") for arg in cmd)
    assert cmd[-1] == "-"
    for flag in ("--rate", "--channels", "--format", "--latency"):
        assert flag in cmd
    assert cmd[cmd.index("--rate") + 1] == "16000"
    assert cmd[cmd.index("--channels") + 1] == "1"
    assert cmd[cmd.index("--format") + 1] == "s16"
    assert cmd[cmd.index("--latency") + 1] == "50ms"
    assert "Capture" in cmd and "Production" in cmd


def test_command_with_source_includes_target(tmp_path):
    rec = AudioRecorder(AudioConfig(source="my-source"), tmp_path)
    cmd = rec.command()
    assert "--target=my-source" in cmd
