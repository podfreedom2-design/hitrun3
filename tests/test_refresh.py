"""Offline tests for the refresh helpers (parsing, retries, SET fallback wiring)."""
import io
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import data as D


def test_normalize_yf_flattens_multiindex_and_renames():
    idx = pd.date_range("2026-11-28", periods=3, freq="D")
    cols = pd.MultiIndex.from_product([["Adj Close", "Close", "High", "Low", "Open", "Volume"], ["QQQ"]])
    raw = pd.DataFrame([[100, 100, 101, 99, 100, 1],
                        [101, 101, 102, 100, 101, 1],
                        [102, 102, 103, 101, 102, 1]], index=idx, columns=cols)
    d = D._normalize_yf_df(raw)
    assert list(d.columns)[:4] == ["open", "high", "low", "close"] or set(d.columns) >= {"open", "high", "low", "close", "adjclose"}
    assert "adjclose" in d.columns and len(d) == 3
    assert d.index.tz is None


def test_normalize_empty_and_missing_adjclose():
    assert D._normalize_yf_df(pd.DataFrame()).empty
    idx = pd.date_range("2026-01-01", periods=2, freq="D")
    raw = pd.DataFrame({"Open": [1, 2], "High": [1, 2], "Low": [1, 2], "Close": [1, 2], "Volume": [0, 0]}, index=idx)
    d = D._normalize_yf_df(raw)
    assert (d["adjclose"] == d["close"]).all()


def test_yf_download_retries_chart_api():
    """Primary path is the crumb-free chart API; it retries, then succeeds."""
    calls = {"n": 0}
    idx = pd.date_range("2026-01-01", periods=3, freq="D")
    good = pd.DataFrame({"open":[1,2,3],"high":[1,2,3],"low":[1,2,3],"close":[1,2,3],
                         "volume":[0,0,0],"adjclose":[1,2,3]}, index=idx)
    def fake(sym, start=None, range_="max"):
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("down")
        return good
    with patch("data.fetch_yahoo_chart", fake), patch("time.sleep", lambda s: None):
        df = D._yf_download("QQQ", tries=3, pause=0)
    assert len(df) == 3 and calls["n"] == 2



def test_fetch_wsj_parses_sample_csv():
    sample = "Date,Open,High,Low,Close\n12/01/08,400,410,390,405\n" + "\n".join(
        f"01/{d:02d}/12,{1000+d},{1001+d},{999+d},{1000+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"02/{d:02d}/12,{1100+d},{1101+d},{1099+d},{1100+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"03/{d:02d}/12,{1200+d},{1201+d},{1199+d},{1200+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"04/{d:02d}/12,{1300+d},{1301+d},{1299+d},{1300+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"05/{d:02d}/12,{1400+d},{1401+d},{1399+d},{1400+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"06/{d:02d}/12,{1500+d},{1501+d},{1499+d},{1500+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"07/{d:02d}/12,{1600+d},{1601+d},{1599+d},{1600+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"08/{d:02d}/12,{1700+d},{1701+d},{1699+d},{1700+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"09/{d:02d}/12,{1800+d},{1801+d},{1799+d},{1800+d}" for d in range(1, 28)
    ) + "\n" + "\n".join(
        f"10/{d:02d}/12,{1900+d},{1901+d},{1899+d},{1900+d}" for d in range(1, 28)
    )
    # 1 + 10*27 = 271 rows, enough for the 250-bar guard
    with patch("data._http_get", lambda url, timeout=60: sample.encode()):
        df = D.fetch_wsj_set()
    assert len(df) >= 250 and "close" in df.columns and df["close"].iloc[-1] > 0


def test_fetch_set_index_falls_back_wsj_to_cnbc_to_yahoo():
    good = pd.DataFrame({"open": [1], "high": [1], "low": [1], "close": [1], "volume": [0], "adjclose": [1]},
                        index=pd.DatetimeIndex(["2026-12-01"]))
    with patch("data.fetch_wsj_set", side_effect=RuntimeError("blocked")), \
         patch("data.fetch_cnbc_set", side_effect=RuntimeError("blocked")), \
         patch("data._yf_download", return_value=good):
        df, src = D.fetch_set_index()
    assert src.startswith("Yahoo") and len(df) == 1


def test_fetch_set_index_prefers_wsj():
    wsj = pd.DataFrame({"open": [2], "high": [2], "low": [2], "close": [2], "volume": [0], "adjclose": [2]},
                       index=pd.DatetimeIndex(["2026-12-01"]))
    with patch("data.fetch_wsj_set", return_value=wsj), \
         patch("data.fetch_cnbc_set", side_effect=AssertionError("should not be called")):
        df, src = D.fetch_set_index()
    assert src == "WSJ" and float(df["close"].iloc[0]) == 2


def test_refresh_summary_exit_codes(capsys):
    assert D._print_refresh_summary({"QQQ": {"last": "2026-12-01"}}) == 0
    assert D._print_refresh_summary({"QQQ": {"error": "no data"}, "THGOLD": {"last": "2026-12-02"}}) == 1
    out = capsys.readouterr().out
    assert "1 ok, 1 failed" in out and "FAILED" in out and "QQQ" in out


def test_fetch_yahoo_chart_parses_payload():
    payload = {
        "chart": {"result": [{
            "timestamp": [1733011200, 1733097600, 1733184000],
            "indicators": {
                "quote": [{"open": [1, 2, 3], "high": [1.5, 2.5, 3.5], "low": [0.5, 1.5, 2.5],
                           "close": [1.2, 2.2, None], "volume": [10, 11, 12]}],
                "adjclose": [{"adjclose": [1.1, 2.1, None]}],
            }
        }]}
    }
    raw = json.dumps(payload).encode()
    with patch("data._http_get", lambda url, timeout=30: raw):
        df = D.fetch_yahoo_chart("QQQ", start="2024-12-01")
    assert len(df) == 2  # null close dropped
    assert list(df.columns) >= ["open", "high", "low", "close", "adjclose"] or set(["open","close","adjclose"]).issubset(df.columns)
    assert float(df["close"].iloc[-1]) == 2.2


def test_fetch_yahoo_chart_tries_second_host():
    calls = []
    def fake(url, timeout=30):
        calls.append(url)
        if "query1" in url:
            raise RuntimeError("down")
        payload = {"chart": {"result": [{"timestamp": [1733011200],
            "indicators": {"quote": [{"open":[1],"high":[1],"low":[1],"close":[1],"volume":[0]}],
                           "adjclose": [{"adjclose":[1]}]}}]}}
        return json.dumps(payload).encode()
    with patch("data._http_get", fake):
        df = D.fetch_yahoo_chart("QQQ")
    assert len(df) == 1 and any("query2" in u for u in calls)
