# 24/7 Free Cloud: GitHub Actions + GitHub Pages

PC band ho tab bhi phone par dashboard milta hai. Har 30 minute GitHub Actions scan karta hai, `docs/` rebuild hota hai, aur GitHub Pages publish karta hai.

## Setup (1 baar)
1. Repo mein **Settings → Secrets and variables → Actions**: `DISCORD_WEBHOOK_URL` (+ optional keys).
2. **Settings → Pages**: Branch `main`, folder **`/docs`**.
3. **Actions → Northline Apex 24/7 Cloud Scan & Pages Build → Run workflow** (update push karne ke baad ek baar zaroor chalayein).
   Agar scan fail ho to woh run commit nahi hota; purana snapshot safe rehta hai.

## Privacy (BOHAT ZAROORI)
* **Public repo = public data.** `state/signals.json`, `state/leaderboard.json` aur `docs/data/snapshot.json` repo mein commit hote hain; Public repo mein yeh sab ko nazar aate hain, chahe `publish_journal = false` ho.
* Private repo rakhein (GitHub Pages ke liye paid plan chahiye) ya site Cloudflare Pages + Access par rakhein.
* `.env` kabhi commit ya zip mein share na karein.

## Page se "Run Scan" button (optional)
Settings & Keys → "Run the cloud scan from this page". Sirf **fine-grained token** (is ek repo ke liye, sirf *Actions: Read and write*, expiry 90 din). Classic `ghp_` token reject hota hai. Token default mein sirf is tab mein rehta hai; "Remember" tick karein to device par.
Page se 📌 Track Trade karne par trade validated `manual_signal` input ke zariye 24/7 engine tak jata hai; browser kabhi repo ki file nahi likhta.

## Local PC ko cloud state se milana
`sync_from_github.bat`: local `state/` ka backup banata hai, phir cloud wali state le leta hai. (Cloud hi asal source hai; do jagah se scan chalane par duplicate Discord alerts aate hain, isliye local auto-scan band rakha gaya hai: `auto_scan_minutes = 0`.)

## Phone par live terminal (PC chalu rakh kar)
`start_cloudflare_tunnel.bat`: Access Key banata hai, terminal start karta hai, `https://....trycloudflare.com` link deta hai. Bina key ke koi andar nahi ja sakta.

## Auto Paper Desk ko cloud par chalana (optional)
1. Repo → Settings → Secrets and variables → Actions → **Variables** → New: `DESK_ENABLED` = `true`.
2. Actions → **Auto Paper Desk (24/7, paper money)** → Run workflow. Yeh har 6 ghante ka job hai jo andar har minute ek cycle chalata hai aur har 15 minute `state/desk*.json` aur `docs/data/desk.json` publish karta hai.
3. **Minutes ka hisaab:** 24/7 = ~43,000 minute/mahina. Public repo mein free; private repo (free plan) mein sirf 2,000. Private ho to PC (`start_desk.bat`) ya VPS (`docker compose --profile desk up -d`) istemal karein.
4. Cloud aur PC dono par desk na chalayein: do alag khate ban jate hain. `sync_from_github.bat` cloud state local mein le aata hai.
