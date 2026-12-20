import numpy as np

from ev import voice_id


def test_features_and_pass_through_when_off(tmp_path, monkeypatch):
    one_second = np.random.default_rng(0).normal(0, 0.1, 16000).astype(np.float32)
    assert voice_id.fbank(one_second).shape == (98, 80)
    monkeypatch.setattr(voice_id, "PRINT", tmp_path / "none.npy")
    voice_id._owner.cache_clear()
    assert voice_id.is_owner(one_second)  # nobody enrolled: everyone gets through
    voice_id._owner.cache_clear()


def test_model_download_rejects_wrong_file(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_id, "DIR", tmp_path)
    monkeypatch.setattr(voice_id, "MODEL", tmp_path / "m.onnx")
    junk = type("R", (), {"content": b"junk", "raise_for_status": lambda self: None})
    monkeypatch.setattr("httpx.get", lambda *a, **k: junk())
    assert not voice_id.ensure_model()
    assert not voice_id.MODEL.exists() and not list(tmp_path.iterdir())


def test_voice_routes_and_forget_command(tmp_path, monkeypatch):
    import pytest

    pytest.importorskip("faster_whisper")  # the voice extra; CI's base install lacks it
    import io
    import wave

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ev.server import ev_brain

    monkeypatch.setattr(voice_id, "PRINT", tmp_path / "owner.npy")
    monkeypatch.setattr(voice_id, "ensure_model", lambda: True)
    monkeypatch.setattr(
        voice_id, "enroll", lambda clips: np.save(voice_id.PRINT, [1.0])
    )
    app = FastAPI()
    app.include_router(ev_brain.ev_router)
    c = TestClient(app, base_url="http://127.0.0.1")
    assert c.get("/v1/ev/voice").json() == {
        "enrolled": False,
        "lines": voice_id.LINES,
    }

    def wav(secs):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
            w.writeframes(b"\0\0" * int(16000 * secs))
        return buf.getvalue()

    short = {f"clip{i}": (f"{i}.wav", wav(0.5)) for i in range(3)}
    assert c.post("/v1/ev/voice", files=short).status_code == 400
    good = {f"clip{i}": (f"{i}.wav", wav(2)) for i in range(3)}
    assert c.post("/v1/ev/voice", files=good).json() == {"enrolled": True}
    assert (
        c.post(
            "/v1/ev/voice", files=good, headers={"Origin": "http://evil.com"}
        ).status_code
        == 403
    )
    assert "answer any voice" in ev_brain._instant("t", "EV, forget my voice.")
    assert not voice_id.PRINT.exists()
    assert "nothing to forget" in ev_brain._instant("t", "forget my voice")
    assert "voice setup" in ev_brain._instant("t", "EV, learn my voice.")


def test_voice_check_takes_raw_pcm(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ev.server import ev_brain

    monkeypatch.setattr(voice_id, "PRINT", tmp_path / "owner.npy")
    voice_id._owner.cache_clear()
    app = FastAPI()
    app.include_router(ev_brain.ev_router)
    c = TestClient(app, base_url="http://127.0.0.1")
    pcm = np.zeros(48000 * 2, np.int16).tobytes()  # 2 s at 48 kHz
    url = "/v1/ev/voice/check?rate=48000"
    assert c.post(url, content=pcm).json() == {"owner": True, "score": None}
    monkeypatch.setattr(voice_id, "active", lambda: True)
    got = []
    monkeypatch.setattr(voice_id, "score", lambda clip: got.append(len(clip)) or 0.1)
    assert c.post(url, content=pcm).json()["owner"] is False
    assert got == [32000]  # resampled to 16 kHz
    voice_id._owner.cache_clear()


def test_short_clip_cannot_answer_a_pending_yes(monkeypatch):
    # #81: a "yes" too short to judge passes normally, but not while a send/post/PC
    # action waits for one: then a stranger's "yes" would run it.
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ev.server import ev_brain

    monkeypatch.setattr(voice_id, "active", lambda: True)
    monkeypatch.setattr(voice_id, "score", lambda clip: None)  # too short to judge
    monkeypatch.setattr(ev_brain, "_DRAFTS", {})
    app = FastAPI()
    app.include_router(ev_brain.ev_router)
    c = TestClient(app, base_url="http://127.0.0.1")
    url = "/v1/ev/voice/check?rate=16000"
    yes = np.zeros(16000 // 2, np.int16).tobytes()  # half a second

    assert c.post(url, content=yes).json() == {"owner": True, "score": None}
    ev_brain._DRAFTS["voice"] = {"ts": time.time(), "kind": "pc", "say": "?"}
    got = c.post(url, content=yes).json()
    assert got == {"owner": False, "score": None, "too_short": True}
    assert c.post(url, content=b"").json()["owner"] is False  # nothing to judge at all
    # An expired question no longer holds anything back.
    ev_brain._DRAFTS["voice"]["ts"] = time.time() - ev_brain.PENDING_SECONDS - 1
    assert c.post(url, content=yes).json()["owner"] is True
    # A voice the model can judge still decides on its score.
    ev_brain._DRAFTS["voice"]["ts"] = time.time()
    monkeypatch.setattr(voice_id, "score", lambda clip: 0.5)
    assert c.post(url, content=yes).json()["owner"] is True


def test_voice_check_stops_reading_when_upload_exceeds_limit(monkeypatch):
    import asyncio

    import pytest
    from fastapi import HTTPException

    from ev.server import ev_brain

    monkeypatch.setattr(voice_id, "active", lambda: True)

    class OversizedRequest:
        headers = {"host": "127.0.0.1"}

        async def stream(self):
            # One chunk already exceeds the 30-second limit at 8 kHz.
            yield b"\\0" * (8000 * 2 * 30 + 1)
            raise AssertionError("The endpoint continued reading an oversized body")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(ev_brain.ev_voice_check(OversizedRequest(), rate=8000))

    assert exc_info.value.status_code == 413


def test_cached_model_is_replaced_when_checksum_is_invalid(tmp_path, monkeypatch):
    import hashlib

    payload = b"valid model bytes"
    monkeypatch.setattr(voice_id, "DIR", tmp_path)
    monkeypatch.setattr(voice_id, "MODEL", tmp_path / "model.onnx")
    monkeypatch.setattr(voice_id, "SHA256", hashlib.sha256(payload).hexdigest())
    voice_id.MODEL.write_bytes(b"corrupt cached model")

    response = type(
        "R",
        (),
        {"content": payload, "raise_for_status": lambda self: None},
    )()
    calls = []
    monkeypatch.setattr("httpx.get", lambda *a, **k: calls.append((a, k)) or response)

    assert voice_id.ensure_model()
    assert voice_id.MODEL.read_bytes() == payload
    assert len(calls) == 1
    assert not voice_id.MODEL.with_suffix(".part").exists()


def test_cached_model_with_valid_checksum_is_reused(tmp_path, monkeypatch):
    import hashlib

    payload = b"already verified model"
    monkeypatch.setattr(voice_id, "DIR", tmp_path)
    monkeypatch.setattr(voice_id, "MODEL", tmp_path / "model.onnx")
    monkeypatch.setattr(voice_id, "SHA256", hashlib.sha256(payload).hexdigest())
    voice_id.MODEL.write_bytes(payload)

    def unexpected_download(*args, **kwargs):
        raise AssertionError("A valid cached model should not be downloaded again")

    monkeypatch.setattr("httpx.get", unexpected_download)

    assert voice_id.ensure_model()
    assert voice_id.MODEL.read_bytes() == payload
