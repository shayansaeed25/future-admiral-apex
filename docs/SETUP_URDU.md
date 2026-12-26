# Northline Apex Enterprise v5.1 — Roman Urdu Setup Guide

## 1. Chalana kaise hai (1 click)
1. ZIP ko Desktop par extract karein.
2. **`start_terminal.bat`** par double-click karein. (Pehli baar `numpy` aur `requests` khud install ho jayenge.)
3. Browser mein `http://127.0.0.1:43123` khul jayega.
4. **Sirf dekhna hai / internet nahi?** `start_demo.bat` chalayein — synthetic data, aap ka asal journal bilkul safe rehta hai.
5. Kuch ajeeb lage to: `python -m unified doctor` chalayein, woh bata dega kya masla hai.

Mac/Linux: `./start_terminal.sh` (demo: `./start_demo.sh`).

## 2. Keyboard shortcuts (bohat tez kaam)
`Ctrl+K` command palette (coin ya view ka naam likho) · `1`–`9`, `0` views badalna · `/` coin search · `R` refresh · `Esc` band.

## 3. API keys kahan daalni hain
Left sidebar → **Settings & Keys** → keys paste karein → **Save & Apply**. Ab keys pehle se zyada safe hain:
sirf sahi format qabool hota hai, aur screen par sirf aakhri 4 characters dikhte hain.
* **Binance:** sirf **DEMO** keys. Withdrawal permission kisi key ko kabhi na dein.
* **Discord webhook:** sirf `https://discord.com/api/webhooks/...` link chalega.
* `EXECUTE` on karne se pehle Binance demo keys save karna zaroori hai.

## 4. Naye views
* **Risk Desk:** equity, risk %, entry, stop daalein → position size (fees + slippage + leverage cap ke saath), estimated liquidation, aur warning agar stop liquidation ke baad hai. Saath mein **correlation matrix** — highly correlated coins ek hi bet hoti hain.
* **Portfolio & Journal:** profit factor, expectancy, max drawdown, streaks, strategy-wise result.
* **System & Security:** providers ka status, integrations, audit log (kis ne kab scan/settings change ki).

## 5. Zaroori sachchaiyan
* "Liquidity" levels **andaaze** hain (swing high/low + leverage hisaab), exchange ka asal liquidation data nahi.
* Qualified setups ka matlab "guaranteed profit" nahi. `docs/VALIDATION.md` zaroor parhein.
* Phone se access ke liye `start_cloudflare_tunnel.bat` — yeh khud ek **Access Key** banata hai. Woh key kisi ko na dein.

## Accuracy Lab (naya)
Sidebar → **Accuracy Lab**. Yahan sirf woh trades hain jo signal ke **baad** band hue. Bar = win rate ka 90% interval, peeli lakeer = break-even (2R par ~36%).
**20 closed trades se pehle koi verdict nahi.** Screener ke Tier A/B ideas backtest nahi hue; unhein paper-track kar ke yahan naapa jata hai.
Aap ke 📌 manual trades alag rehte hain (Portfolio mein "My manual trades" chunein) aur engine ki accuracy mein nahi gintay jate.

## Discord par har 30 minute message kyun aata hai?
Cloud scan har 30 minute chalta hai aur purani setting `heartbeat = "always"` thi, yani har scan par "Scan complete" message. Ab default `heartbeat = "signals"` hai: message sirf tab aata hai jab koi signal mile.
Config (`config/config.toml`, `[live]`): `"signals"` (default), `"daily"` (din mein ek summary), `"always"` (purana shor), `"never"`.

## Auto Paper Desk (khud trade karne wala demo desk)
* Sidebar → **Auto Desk**. Yeh **paper money** hai (1000 USDT ka nakli account): khud long aur short trade kholta hai, khud band karta hai, har faisla "Decision Log" mein likhta hai.
* **Chalane ka tareeqa (sirf EK jagah chunein):** PC par `start_desk.bat` · cloud par GitHub repo → Settings → Variables → `DESK_ENABLED` = `true`, phir Actions → *Auto Paper Desk* → Run workflow (public repo chahiye, warna minutes kam padte hain) · server par `docker compose --profile desk up -d`.
* Timeframe: 5m, 15m, 30m, 1h (Binance 10 minute ka candle nahi deta). `config.toml` ke `[desk]` mein risk, leverage, limits badal sakte hain.
* **Yaad rakhein:** video wale munafa verify nahi ho sakte. Yeh desk apne asal numbers dikhata hai; 20 closed trades se pehle koi verdict nahi, aur chhote timeframes par costs aksar edge kha jate hain. Pehle kam az kam kuch sau trades forward chalne dein.
