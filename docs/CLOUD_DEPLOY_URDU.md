# 24/7 Free Cloud Setup: GitHub Actions + Cloudflare Pages

PC band ho tab bhi phone par dashboard milta hai. Har 30 minute GitHub Actions scan karta hai, `site/` rebuild hota hai,
aur Cloudflare Pages us ko publish kar deta hai. **Yeh site read-only hai** — scan/settings sirf aap ke local terminal se hoti hain.

## Step 1: GitHub (1 baar, 2 minute)
1. [github.com](https://github.com) → **New repository** (naam `northline-apex`, **Private**).
2. ZIP extract kar ke saari files (`.github` folder samet) upload/push karein.
3. **Settings → Secrets and variables → Actions** mein keys dalein: `DISCORD_WEBHOOK_URL` (zaroori nahi lekin acha), aur optional `CRYPTOETF_API_KEY`, `OPENROUTER_API_KEY`/`GOOGLE_API_KEY`, `BINANCE_API_KEY`/`BINANCE_API_SECRET` (sirf demo).
4. **Actions → Northline Apex 24/7 Cloud Scan & Pages Build → Run workflow.**
   Agar scan fail ho to woh run **commit nahi hota** (purana snapshot safe rehta hai) aur GitHub aap ko email bhejta hai.

## Step 2: Cloudflare Pages (1 baar, 1 minute)
**Workers & Pages → Create → Pages → Connect to Git** → apni repo → Build command **khali** → Output directory **`site`** → Deploy.

## Step 3 (BOHAT ZAROORI): privacy
`*.pages.dev` link **public** hota hai. Jis ke paas link ho woh aap ke signals ka journal dekh sakta hai. Do option:
* **Journal chhupana:** `config/config.toml` mein `[cloud] publish_journal = false` — open/closed signals aur CSV public site se hat jate hain (sirf market data rehta hai).
* **Poori site lock karna (free):** Cloudflare Zero Trust → **Access → Applications → Add → Self-hosted** → apni `.pages.dev` domain → policy "Emails ending in / specific emails". Phir sirf aap ka email login kar sakega.

Site par ek ribbon dikhta hai: snapshot kitna purana hai. 90 minute se purana ho to laal warning aati hai (matlab Actions fail ho raha hai).

## Phone par live terminal (PC chalu rakh kar)
`start_cloudflare_tunnel.bat` → yeh **Access Key** banata hai, terminal start karta hai, aur `https://….trycloudflare.com` link deta hai.
Link kholein → Access Key daalein. Bina key ke koi andar nahi ja sakta; 8 ghalat koshishon par 1 minute ka lock lag jata hai.
Sirf dekhne ke liye (scan/settings band): `python -m unified serve --readonly`.
