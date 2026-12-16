import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import load_config  # noqa: E402


@pytest.fixture(scope="session")
def cfg():
    return load_config(ROOT / "config.yaml")


@pytest.fixture(scope="session")
def runner(cfg):
    from backtest import Runner

    return Runner(cfg)


@pytest.fixture(scope="session")
def legacy_runner(cfg, runner):
    """SS-21 legacy engine (all bug-fix switches off) – the parity reference."""
    import copy

    from backtest import LEGACY_FIXES, Runner

    c = copy.deepcopy(cfg)
    c["fixes"] = dict(LEGACY_FIXES)
    return Runner(c, mkt=runner.mkt)
