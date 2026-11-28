"""TradingAgents Multi-Agent AI War Room (Binance-First, v6.0)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import numpy as np
import requests

from . import indicators as ix
from .config import Settings
from .data import Feed
from .deeppocket import compute_market_regime
from .strategies import STRATEGIES


def _safe(val: float, default: float) -> float:
    return float(val) if np.isfinite(val) else default


def _extract_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def _call_llm(cfg: Settings, prompt: str) -> tuple[str | None, str]:
    if cfg.openrouter_key:
        model = cfg.openrouter_model or "meta-llama/llama-3.3-70b-instruct:free"
        try:
            r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                              headers={"Authorization": f"Bearer {cfg.openrouter_key}", "Content-Type": "application/json",
                                       "HTTP-Referer": "http://127.0.0.1:43123", "X-Title": "Northline Apex Terminal"},
                              json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.25, "max_tokens": 900}, timeout=22)
            if r.ok:
                return r.json()["choices"][0]["message"]["content"], f"OpenRouter ({model})"
        except Exception:
            pass
    if cfg.google_api_key:
        model = "gemini-2.5-flash"
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              params={"key": cfg.google_api_key}, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=22)
            if r.ok:
                return r.json()["candidates"][0]["content"]["parts"][0]["text"], f"Google Gemini ({model})"
        except Exception:
            pass
    if cfg.openai_api_key:
        model = "gpt-4o-mini"
        try:
            r = requests.post("https://api.openai.com/v1/chat/completions",
                              headers={"Authorization": f"Bearer {cfg.openai_api_key}", "Content-Type": "application/json"},
                              json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.25, "max_tokens": 900}, timeout=22)
            if r.ok:
                return r.json()["choices"][0]["message"]["content"], f"OpenAI ({model})"
        except Exception:
            pass
    return None, "Quantitative Engine (Deterministic)"


def run_war_room(cfg: Settings, feed: Feed, symbol: str, tf: str = "1h", demo_data: bool = False,
                 regime: dict[str, Any] | None = None) -> dict[str, Any]:
    sym = symbol.upper().strip()
    if not sym.endswith("USDT"):
        sym = f"{sym}USDT"
    tf = tf if tf in ("15m", "1h", "4h", "1d") else "1h"

    bars = feed.candles(sym, tf, 220)
    c, h, l, v = bars.c, bars.h, bars.l, bars.v
    i = len(bars) - 1
    px = float(c[i])
    e20, e50 = _safe(ix.ema(c, 20)[i], px), _safe(ix.ema(c, 50)[i], px)
    e200 = _safe(ix.ema(c, 200)[i], e50) if len(c) >= 200 else e50
    r14, adx14, atr14 = _safe(ix.rsi(c, 14)[i], 50.0), _safe(ix.adx(h, l, c)[i], 20.0), _safe(ix.atr(h, l, c)[i], px * 0.01)
    vavg = _safe(ix.sma(v, 20)[i - 1] if i > 20 else float(np.mean(v[-20:])), 0.0)
    vol_ratio = round(float(v[i] / vavg), 2) if vavg > 0 else 1.0
    base_px = float(c[max(0, i - 24)])
    ret24 = round((px - base_px) / base_px * 100, 2) if base_px > 0 else 0.0

    long_votes, short_votes = [], []
    for sid, strat in STRATEGIES.items():
        if len(bars) < strat.warmup + 5:
            continue
        sig = strat.fn(bars)
        sv = int(sig[i]) or int(sig[i - 1])
        if sv == 1:
            long_votes.append(sid)
        elif sv == -1:
            short_votes.append(sid)

    regime = regime or compute_market_regime(feed, demo_data=demo_data, etf_api_key=cfg.cryptoetf_api_key)
    reg_score = float(regime.get("score") or 0.0)
    base_coin = sym.replace("USDT", "")
    coin_news = [n for n in regime.get("news", []) if base_coin in n.get("coins", []) or "BTC" in n.get("coins", [])][:4]

    trend_dir = "BULLISH" if (px > e20 > e50) else ("BEARISH" if (px < e20 < e50) else "MIXED")
    if len(long_votes) > len(short_votes) or (not short_votes and trend_dir == "BULLISH" and r14 < 68):
        proposed_side = "LONG"
    elif len(short_votes) > len(long_votes) or (not long_votes and trend_dir == "BEARISH" and r14 > 32):
        proposed_side = "SHORT"
    else:
        proposed_side = "WAIT"

    risk_dist = max(atr14 * 1.5, px * 0.01)
    sgn = 1 if proposed_side == "LONG" else (-1 if proposed_side == "SHORT" else 0)
    sl = round(px - sgn * risk_dist, 6) if sgn else None
    tp1 = round(px + sgn * risk_dist * 1.2, 6) if sgn else None
    tp2 = round(px + sgn * risk_dist * 2.4, 6) if sgn else None

    warnings: list[str] = []
    if regime.get("macro", {}).get("fomc_blackout"):
        warnings.append("FOMC Decision Blackout window active — reduce risk or stand aside")
    if vol_ratio >= 4.5 and ((proposed_side == "LONG" and r14 >= 64.5) or (proposed_side == "SHORT" and r14 <= 35.5)):
        warnings.append(f"Anti-Climax Guard triggered: {vol_ratio}x climax volume at RSI {r14:.1f}")
    if proposed_side == "LONG" and reg_score <= -35:
        warnings.append(f"Counter-Regime warning: 10-Factor Regime is strongly Risk-Off ({reg_score:+.1f})")
    if proposed_side == "SHORT" and reg_score >= 35:
        warnings.append(f"Counter-Regime warning: 10-Factor Regime is strongly Risk-On ({reg_score:+.1f})")
    if adx14 < 16 and proposed_side != "WAIT":
        warnings.append(f"Low trend strength (ADX {adx14:.1f} < 16) — choppy range risk")

    if proposed_side == "WAIT":
        verdict, conf, risk_reason = "WAIT", 62, "Mixed EMA structure with no clear multi-strategy confluence. Standing aside preserves capital."
    elif len(warnings) >= 2 or any("Anti-Climax" in w for w in warnings):
        verdict, conf, risk_reason = "VETO", 78, "; ".join(warnings)
    elif warnings:
        verdict, conf, risk_reason = "CAUTION", 64, f"Half-size (0.5% risk) recommended: {'; '.join(warnings)}"
    else:
        verdict = "APPROVE"
        conf = min(90, 62 + len(long_votes if proposed_side == "LONG" else short_votes) * 7 + (6 if abs(reg_score) >= 15 else 0))
        risk_reason = f"Trend ({trend_dir}), ATR stop ({risk_dist/px*100:.2f}%), and 10-Factor regime ({regime['label']}) align cleanly within desk risk limits."

    comps = regime.get("components", {})
    tech_memo = (f"{sym} ({tf}) trades at {px:.6g} ({ret24:+.2f}% / 24 bars). Structure is {trend_dir} "
                 f"(EMA20 {e20:.6g} vs EMA50 {e50:.6g}, EMA200 {e200:.6g}). RSI(14)={r14:.1f}, ADX(14)={adx14:.1f}, "
                 f"Volume={vol_ratio}x 20-bar avg. Active triggers — Long: {long_votes or 'none'}, Short: {short_votes or 'none'}.")
    regime_memo = (f"10-Factor Regime is {regime['label']} ({reg_score:+.1f}/100) during {regime['session']['name']}. "
                   f"ETF: {comps.get('etf_flows', {}).get('detail', 'N/A')}. Breadth: {comps.get('breadth', {}).get('detail', 'N/A')}. "
                   f"Taker CVD: {comps.get('taker_cvd', {}).get('detail', 'N/A')}. Funding: {comps.get('derivatives', {}).get('detail', 'N/A')}. Headlines: {len(coin_news)}.")
    bull_case = (f"Buyers hold structural control above EMA20 ({e20:.6g})" if px > e20 else f"Oversold rebound potential with RSI at {r14:.1f}") + f"; {len(long_votes)} long signals ({', '.join(long_votes[:3]) or 'watch pullback'}). Upside target {tp2 or round(px*1.03, 6)}."
    bear_case = (f"Sellers pressure price below EMA20 ({e20:.6g})" if px < e20 else f"Upside faces exhaustion risk if volume ({vol_ratio}x) fades") + f"; {len(short_votes)} short signals ({', '.join(short_votes[:3]) or 'none'}). Regime {reg_score:+.1f} could trigger stops."

    engine_label = "Quantitative Engine (Deterministic)"
    if cfg.openrouter_key or cfg.google_api_key or cfg.openai_api_key:
        prompt = (f"You are the Northline TradingAgents War Room analyzing Binance USDT-M {sym} ({tf}).\n"
                  f"FACTUAL DATA:\n- {tech_memo}\n- {regime_memo}\n- Proposed: {proposed_side}, Entry {px}, SL {sl}, TP1 {tp1}, TP2 {tp2}\n"
                  f"- Risk Warnings: {warnings or 'None'}\n\n"
                  "Return STRICT JSON ONLY with keys: tech_analyst, regime_analyst, bull_researcher, bear_researcher, "
                  "trader_plan, risk_verdict (APPROVE|CAUTION|VETO|WAIT), confidence (0-100), risk_reason.")
        raw, used_provider = _call_llm(cfg, prompt)
        parsed = _extract_json(raw) if raw else None
        if parsed:
            engine_label = used_provider
            tech_memo = str(parsed.get("tech_analyst") or tech_memo)
            regime_memo = str(parsed.get("regime_analyst") or regime_memo)
            bull_case = str(parsed.get("bull_researcher") or bull_case)
            bear_case = str(parsed.get("bear_researcher") or bear_case)
            if str(parsed.get("risk_verdict", "")).upper() in ("APPROVE", "CAUTION", "VETO", "WAIT"):
                verdict = str(parsed["risk_verdict"]).upper()
            if isinstance(parsed.get("confidence"), (int, float)):
                conf = int(max(0, min(100, parsed["confidence"])))
            risk_reason = str(parsed.get("risk_reason") or risk_reason)

    return {
        "symbol": sym, "tf": tf, "price": px, "engine": engine_label, "generated_at": datetime.now(timezone.utc).isoformat(),
        "metrics": {"ema20": e20, "ema50": e50, "rsi": round(r14, 1), "adx": round(adx14, 1), "vol_ratio": vol_ratio, "regime_score": reg_score},
        "agents": {
            "technical_analyst": tech_memo, "regime_analyst": regime_memo, "bull_researcher": bull_case, "bear_researcher": bear_case,
            "trader": {"side": proposed_side, "entry": px, "sl": sl, "tp1": tp1, "tp2": tp2,
                       "risk_pct": round(risk_dist / px * 100, 2) if px else 0.0,
                       "size_suggestion": "1.0% risk" if verdict == "APPROVE" else ("0.5% risk" if verdict == "CAUTION" else "0% (stand aside)")},
            "risk_manager": {"verdict": verdict, "confidence": conf, "reason": risk_reason, "warnings": warnings},
        },
    }
