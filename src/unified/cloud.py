"""Static cloud build (Cloudflare Pages / any static host).

Produces a self-contained folder: the full UI + data/snapshot.json (+ signals.csv) + hardening files.
The snapshot never contains secrets. Each section is built independently, so one failing data provider yields a
partial snapshot (with the error recorded) instead of a failed deploy.
"""
from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, analytics as an
from .security import csp, security_headers

log = logging.getLogger("unified.cloud")
STALE_AFTER_MIN = 90


def _clean(obj: Any) -> Any:
    from .web import _clean as c
    return c(obj)


def build_cloud_site(app, out_dir: str | Path = "site") -> dict:
    out = Path(out_dir)
    from .web import UI_DIR
    if out.exists():  # remove stale UI files from older builds; data/desk.json belongs to the desk worker and is kept
        for child in out.iterdir():
            if child.name in ("css", "js", "assets") and child.is_dir():
                shutil.rmtree(child)
        for stale in ("snapshot.json", "signals.csv"):
            (out / "data" / stale).unlink(missing_ok=True)
    shutil.copytree(UI_DIR, out, dirs_exist_ok=True)
    (out / "data").mkdir(parents=True, exist_ok=True)

    errors: dict[str, str] = {}

    def section(name: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud section %s failed: %s", name, exc)
            errors[name] = app.safe(exc)[:200]
            return None

    publish_journal = bool(app.cfg.raw.get("cloud", {}).get("publish_journal", True))

    ov = section("overview", app.overview) or {}
    for k in ("env_status", "env_hints", "provider_health", "execute_requested"):
        ov.pop(k, None)
    ov.get("config", {}).pop("execution", None)
    ov["mode"], ov["readonly"], ov["auth_required"] = "CLOUD_PAGES", True, False
    if not publish_journal and ov:
        ov["signals"] = {"open": [], "history": []}
    analytics = section("analytics", lambda: app.analytics("engine"))
    accuracy = section("accuracy", app.accuracy)
    if analytics and not publish_journal:
        for k in ("by_symbol", "by_strategy", "by_side", "by_tf", "equity_curve"):
            analytics[k] = []

    snap = {
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "version": __version__,
        "stale_after_min": STALE_AFTER_MIN, "journal_public": publish_journal, "errors": errors,
        "meta": {**app.meta(), "mode": "CLOUD_PAGES", "readonly": True, "auth_required": False},
        "overview": ov or None,
        "tickers": section("tickers", lambda: app.tickers(force=True)),
        "deeppocket": section("deeppocket", lambda: app.deeppocket_radar("1h", True)),
        "watchlist": section("watchlist", lambda: app.watchlist_desk(True)),
        "derivatives": section("derivatives", lambda: app.derivatives_liquidity(True)),
        "correlation": section("correlation", lambda: app.correlation("1h", True)),
        "analytics": analytics,
        "accuracy": accuracy,
        "desk": section("desk", app.desk_view),
    }
    (out / "data" / "snapshot.json").write_text(json.dumps(_clean(snap), separators=(",", ":")), encoding="utf-8")
    book = app.store.read("signals.json", {"open": [], "history": []})
    csv_text = an.signals_csv(book.get("open", []), book.get("history", [])) if publish_journal else an.signals_csv([], [])
    (out / "data" / "signals.csv").write_text(csv_text, encoding="utf-8-sig")

    # GitHub Pages cannot send response headers, so the same policy is also embedded as a <meta> tag (Cloudflare uses _headers).
    index = out / "index.html"
    html = index.read_text(encoding="utf-8")
    meta = f'<meta http-equiv="Content-Security-Policy" content="{csp(cloud=True, meta=True)}">'
    if "Content-Security-Policy" not in html:
        index.write_text(html.replace("<head>", "<head>\n" + meta, 1), encoding="utf-8")

    # Cloudflare Pages hardening
    hdr = ["/*"] + [f"  {k}: {v}" for k, v in security_headers(cloud=True).items()] + ["/data/*", "  Cache-Control: no-store", ""]
    (out / "_headers").write_text("\n".join(hdr), encoding="utf-8")
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    files = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
    return {"out_dir": str(out), "files": files, "errors": errors, "journal_public": publish_journal}
