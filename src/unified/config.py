from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .backtest import BacktestParams
from .ranking import Gates


def _truthy(v: str | None) -> bool | None:
    if v is None or v.strip() == "":
        return None
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    universe: dict[str, Any]
    backtest: BacktestParams
    gates: Gates
    live: dict[str, Any]
    execution: dict[str, Any]
    discord_webhook: str = ""
    api_key: str = ""
    api_secret: str = ""
    cryptoetf_api_key: str = ""
    openrouter_key: str = ""
    openrouter_model: str = ""
    google_api_key: str = ""
    openai_api_key: str = ""
    state_dir: Path = Path("state")
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def timeframes(self) -> list[str]:
        return list(self.universe["timeframes"])

    @property
    def execute(self) -> bool:
        return bool(self.execution.get("enabled")) and bool(self.api_key and self.api_secret)


def load_dotenv(path: str | Path = ".env") -> int:
    p = Path(path)
    if not p.is_file():
        return 0
    n = 0
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip().removeprefix("export ").strip(), val.strip().strip("'\"")
        if key and val and not os.environ.get(key):
            os.environ[key] = val
            n += 1
    return n


def load(path: str | Path = "config/config.toml", env: dict[str, str] | None = None) -> Settings:
    if env is None:
        load_dotenv()
        env = dict(os.environ)
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    execution = dict(raw.get("execution", {}))
    flag = _truthy(env.get("EXECUTE"))
    if flag is not None:
        execution["enabled"] = flag
    return Settings(
        universe=dict(raw["universe"]),
        backtest=BacktestParams(**raw.get("backtest", {})),
        gates=Gates(**raw.get("gates", {})),
        live=dict(raw.get("live", {})),
        execution=execution,
        discord_webhook=env.get("DISCORD_WEBHOOK_URL", env.get("DISCORD_WEBHOOK", "")).strip(),
        api_key=env.get("BINANCE_API_KEY", env.get("BINANCE_DEMO_API_KEY", "")).strip(),
        api_secret=env.get("BINANCE_API_SECRET", env.get("BINANCE_DEMO_API_SECRET", "")).strip(),
        cryptoetf_api_key=env.get("CRYPTOETF_API_KEY", "").strip(),
        openrouter_key=env.get("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=env.get("OPENROUTER_MODEL", "").strip(),
        google_api_key=env.get("GOOGLE_API_KEY", "").strip(),
        openai_api_key=env.get("OPENAI_API_KEY", "").strip(),
        state_dir=Path(env.get("STATE_DIR", "state")),
        raw=raw,
    )
