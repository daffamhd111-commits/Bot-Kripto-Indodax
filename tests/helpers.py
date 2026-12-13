import copy
import numpy as np
import pandas as pd
import yaml
from pathlib import Path

CFG = yaml.safe_load((Path(__file__).parents[1] / "config" / "bot.yaml").read_text())


def cfg():
    c = copy.deepcopy(CFG)
    c.setdefault("parliament", {})["enabled"] = False  # tes jalur lama; tes parlemen mengaktifkannya sendiri
    c["entry_engine"] = "legacy"                       # tes v2 mengaktifkan sendiri
    c.setdefault("analysis", {})["enabled"] = False   # tes konsensus mengaktifkannya secara eksplisit
    c["heartbeat_path"] = None
    c["kill_path"] = None
    return c


def synth(n=900, seed=1, drift=0.0006, vol=0.012, start=1_000_000_000.0, hours=4):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, vol, n)
    close = start * np.exp(np.cumsum(r))
    open_ = np.concatenate([[start], close[:-1]])
    spread = np.abs(rng.normal(0, vol / 2, n))
    high = np.maximum(open_, close) * (1 + spread)
    low = np.minimum(open_, close) * (1 - spread)
    idx = pd.date_range("2025-01-01", periods=n, freq=f"{hours}h", tz="UTC")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": 10.0}, index=idx)
