"""Speech recognition gets back to the graphics card by itself, and can be unloaded."""

from __future__ import annotations

import time

import pytest

from skydive.audio import stt


class _Weights:
    def __init__(self, dev: str) -> None:
        self.dev = dev


class _Model(stt._LocalModel):
    room = False
    gpu = True

    def _cache_key(self) -> str:
        return "test"

    def _has_gpu(self) -> bool:
        return self.gpu

    def _load(self, dev: str) -> _Weights:
        if dev == "cuda" and not self.room:
            raise RuntimeError("CUDA out of memory")
        return _Weights(dev)


@pytest.fixture
def told(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(stt, "_MODEL_CACHE", {})
    monkeypatch.setattr(stt, "_preload_nvidia_cuda_libs", lambda: None)
    monkeypatch.setattr(stt, "RETRY_EVERY_S", 0.02)
    monkeypatch.setattr(stt, "on_device_change", seen.append)
    return seen


def _until(cond) -> None:
    end = time.monotonic() + 3
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_moves_to_the_graphics_card_once_there_is_room(told, monkeypatch):
    free = [500]
    monkeypatch.setattr(stt, "gpu_free_mb", lambda: free[0])
    m = _Model()
    assert m._get_model().dev == "cpu" and told == ["cpu"]
    m.room = True
    time.sleep(0.1)
    assert m._get_model().dev == "cpu"  # too little memory is free: not even tried
    free[0] = 3000
    _until(lambda: told == ["cpu", "cuda"])
    assert m._get_model().dev == "cuda" and m.active_device == stt.current_device() == "cuda"


def test_no_warning_without_a_graphics_card(told):
    m = _Model()
    m.gpu = False
    assert m._get_model().dev == "cpu" and told == []
