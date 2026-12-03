"""The canary's polling: it stops at the wanted event, and any error event fails it with Sherlog's own reason."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("canary", Path(__file__).resolve().parents[1] / "scripts" / "canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)


def pages(*batches):
    """A reader that hands out the batches in turn, as the polled endpoints do."""
    def read(start):
        events = batches[min(read.calls, len(batches) - 1)]
        read.calls += 1
        return {"events": events, "next": start + len(events)}
    read.calls = 0
    return read


def test_polling_stops_at_the_wanted_event_and_says_where_to_read_next(monkeypatch):
    monkeypatch.setattr(canary.time, "sleep", lambda s: None)
    read = pages([{"type": "lab", "phase": "recording"}], [{"type": "lab", "phase": "window"}])
    nxt, seen = canary.poll_until(read, 0, canary.is_phase("window"))
    assert nxt == 2 and [e["phase"] for e in seen] == ["recording", "window"]


def test_an_error_event_fails_the_canary_with_sherlogs_reason(monkeypatch):
    monkeypatch.setattr(canary.time, "sleep", lambda s: None)
    read = pages([{"type": "error", "message": "Today's live runs are used up."}])
    with pytest.raises(canary.CanaryFailed, match="used up"):
        canary.poll_until(read, 0, lambda e: False)
