"""Config loader. YAML file + environment override (HITRUN_MODE). No secrets live here."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


def load_config(path: str | os.PathLike | None = None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    with open(p, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    mode = os.environ.get("HITRUN_MODE")
    if mode:
        cfg["mode"] = mode
    cfg["mode"] = str(cfg["mode"]).upper()
    if cfg["mode"] not in ("P3", "P2"):
        raise ValueError(f"mode must be P3 or P2, got {cfg['mode']!r}")
    return cfg


def resolve(path_like: str | os.PathLike) -> Path:
    p = Path(path_like)
    return p if p.is_absolute() else ROOT / p


def load_universe(cfg: dict) -> list[str]:
    names = []
    for ln in resolve(cfg["thai"]["universe_file"]).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        for tok in ln.split():
            names.append(tok if tok.endswith(".BK") else f"{tok}.BK")
    return names
