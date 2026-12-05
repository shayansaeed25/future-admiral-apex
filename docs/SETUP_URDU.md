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
