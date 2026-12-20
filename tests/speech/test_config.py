"""Tests for speech configuration."""

from ev.core.config import SpeechConfig, EvConfig


def test_speech_config_defaults():
    cfg = SpeechConfig()
    assert cfg.backend == "auto"
    assert cfg.model == "base"
    assert cfg.language == ""
    assert cfg.device == "auto"
    assert cfg.compute_type == "float16"


def test_ev_config_has_speech():
    cfg = EvConfig()
    assert hasattr(cfg, "speech")
    assert isinstance(cfg.speech, SpeechConfig)
    assert cfg.speech.backend == "auto"


def test_ev_system_has_speech_backend():
    """EvSystem has a speech_backend attribute."""
    from ev.system import EvSystem

    assert "speech_backend" in EvSystem.__dataclass_fields__
