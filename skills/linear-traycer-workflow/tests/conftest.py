import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import resolve


@pytest.fixture(autouse=True)
def isolate_policy_files(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAYCER_POLICY_SNAPSHOTS", str(tmp_path / "snapshots"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(resolve, "LOCAL_OVERRIDE", str(tmp_path / "override.json"))
