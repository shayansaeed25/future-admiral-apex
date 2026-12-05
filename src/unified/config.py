from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:
    tomllib = None  # type: ignore

from .backtest import BacktestParams
from .ranking import Gates


def _strip_toml_comment(line: str) -> str:
    in_s = in_d = esc = False
    for i, ch in enumerate(line):
        if esc:
            esc = False; continue
        if ch == "\\" and in_d:
            esc = True; continue
        if ch == '"' and not in_s:
            in_d = not in_d
        elif ch == "'" and not in_d:
            in_s = not in_s
        elif ch == "#" and not in_s and not in_d:
            return line[:i]
    return line


def _parse_toml_value(raw: str) -> Any:
    s = raw.strip()
    if s == "true":
        return True
    if s == "false":
        return False
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        items, buf, in_s, in_d, esc = [], [], False, False, False
        for ch in inner:
            if esc:
                buf.append(ch); esc = False; continue
            if ch == "\\" and in_d:
                buf.append(ch); esc = True; continue
            if ch == '"' and not in_s:
                in_d = not in_d; buf.append(ch)
            elif ch == "'" and not in_d:
                in_s = not in_s; buf.append(ch)
            elif ch == "," and not in_s and not in_d:
                tok = "".join(buf).strip()
                if tok:
                    items.append(_parse_toml_value(tok))
                buf = []
            else:
                buf.append(ch)
        tok = "".join(buf).strip()
        if tok:
            items.append(_parse_toml_value(tok))
        return items
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return ast.literal_eval(s)
    num_s = s.replace("_", "")
    if re.fullmatch(r"[+-]?\d+", num_s):
        return int(num_s)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", num_s):
        return float(num_s)
    return s


def _loads_toml_fallback(text: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    cur = root
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = _strip_toml_comment(lines[i]).strip()
        i += 1
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1].strip()
            cur = root
            for part in sec.split("."):
                cur = cur.setdefault(part.strip(), {})
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        while val.startswith("[") and val.count("[") > val.count("]") and i < len(lines):
            val += " " + _strip_toml_comment(lines[i]).strip()
            i += 1
        cur[key] = _parse_toml_value(val)
    return root


def _load_toml(path: str | Path) -> dict[str, Any]:
    if tomllib is not None:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    return _loads_toml_fallback(Path(path).read_text(encoding="utf-8-sig"))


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
    autodesk: dict[str, Any] = field(default_factory=dict)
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
    raw = _load_toml(path)
    execution = dict(raw.get("execution", {}))
    flag = _truthy(env.get("EXECUTE"))
    if flag is not None:
        execution["enabled"] = flag
    autodesk = dict(raw.get("autodesk", {}))
    return Settings(
        universe=dict(raw["universe"]),
        backtest=BacktestParams(**raw.get("backtest", {})),
        gates=Gates(**raw.get("gates", {})),
        live=dict(raw.get("live", {})),
        execution=execution,
        autodesk=autodesk,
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
