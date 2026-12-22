from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest

import yomiage.voicevox as voicevox_module
from yomiage.config import Settings
from yomiage.voicevox import VoicevoxSynthesizer

WAV_SIZE = 100


class FakeModel:
    """A model file whose ID and only style ID are both taken from its file name."""

    def __init__(self, path: Path) -> None:
        self.id = int(path.stem)
        self.metas = [SimpleNamespace(styles=[SimpleNamespace(id=self.id)])]

    @staticmethod
    def open(path: Path) -> FakeModel:
        return FakeModel(path)

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


class FakeCore:
    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.events: list[tuple[str, int]] = []
        self.synthesized: list[str] = []

    def load_voice_model(self, model: FakeModel) -> None:
        self.events.append(("load", model.id))

    def unload_voice_model(self, voice_model_id: int) -> None:
        self.events.append(("unload", voice_model_id))

    def create_audio_query(self, text: str, _style_id: int) -> SimpleNamespace:
        return SimpleNamespace(text=text, speed_scale=1.0)

    def synthesis(self, audio_query: SimpleNamespace, _style_id: int) -> bytes:
        self.synthesized.append(audio_query.text)
        return b"x" * WAV_SIZE


@pytest.fixture
def core(monkeypatch: pytest.MonkeyPatch) -> FakeCore:
    fake_core = FakeCore()
    runtime = SimpleNamespace(supported_devices=lambda: "CPU")
    monkeypatch.setattr(
        voicevox_module,
        "Onnxruntime",
        SimpleNamespace(load_once=lambda **_kwargs: runtime),
    )
    monkeypatch.setattr(voicevox_module, "OpenJtalk", lambda _path: None)
    monkeypatch.setattr(voicevox_module, "Synthesizer", lambda *_args, **_kwargs: fake_core)
    monkeypatch.setattr(voicevox_module, "VoiceModelFile", FakeModel)
    return fake_core


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    models_dir = tmp_path / "vvms"
    models_dir.mkdir()
    for model_id in range(3):
        (models_dir / f"{model_id}.vvm").write_bytes(b"model")
    return Settings(
        discord_token="test-token",  # noqa: S106 - test fixture, not a real secret
        bot_id=0,
        database_path=tmp_path / "test.sqlite3",
        max_tokens=400,
        speaker_id=0,
        speed=1.2,
        voicevox_onnxruntime_path=tmp_path / "onnxruntime",
        open_jtalk_dict_dir=tmp_path / "dict",
        voicevox_model_path=models_dir,
        voicevox_model_exclude=(),
        voicevox_acceleration_mode="CPU",
        cache_size=100,
        ffmpeg_path="ffmpeg",
    )


def test_least_recently_used_model_is_unloaded_before_loading(
    core: FakeCore,
    settings: Settings,
) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, max_loaded_models=2))
    synthesizer.generate("a", 0)
    synthesizer.generate("b", 1)
    synthesizer.generate("c", 0)
    synthesizer.generate("d", 2)

    assert core.events == [("load", 0), ("load", 1), ("unload", 1), ("load", 2)]


def test_unloaded_model_is_loaded_again_when_needed(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, max_loaded_models=1))
    synthesizer.generate("a", 0)
    synthesizer.generate("b", 1)
    synthesizer.generate("c", 0)

    assert core.events == [
        ("load", 0),
        ("unload", 0),
        ("load", 1),
        ("unload", 1),
        ("load", 0),
    ]


def test_zero_max_loaded_models_means_unlimited(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, max_loaded_models=0))
    for style_id in range(3):
        synthesizer.generate("a", style_id)

    assert core.events == [("load", 0), ("load", 1), ("load", 2)]


def test_cache_hit_does_not_reload_model(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, max_loaded_models=1))
    synthesizer.generate("a", 0)
    synthesizer.generate("b", 1)
    events = list(core.events)

    synthesizer.generate("a", 0)

    assert core.events == events
    assert core.synthesized == ["a", "b"]


def test_cache_is_limited_by_total_bytes(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, cache_max_bytes=WAV_SIZE * 2))
    for text in ("a", "b", "c", "c", "b", "a"):
        synthesizer.generate(text, 0)

    assert core.synthesized == ["a", "b", "c", "a"]


def test_oversized_wav_is_not_cached(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, cache_max_bytes=WAV_SIZE - 1))
    synthesizer.generate("a", 0)
    synthesizer.generate("a", 0)

    assert core.synthesized == ["a", "a"]


def test_zero_cache_size_disables_cache(core: FakeCore, settings: Settings) -> None:
    synthesizer = VoicevoxSynthesizer(replace(settings, cache_size=0))
    synthesizer.generate("a", 0)
    synthesizer.generate("a", 0)

    assert core.synthesized == ["a", "a"]
