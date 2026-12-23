# Setup

Nothing here needs buying until you reach that step. Order matters: the broker needs the server's IP address, and the
Hugging Face credits are only spent once the server runs.

**Broker: Zerodha or Upstox.** The server works with either one; the scripts ask which when they start (or set
`BROKER=zerodha` / `BROKER=upstox`). The chosen broker logs in each day, streams live prices and takes the orders.
Zerodha's Kite Connect costs ₹500 a month; Upstox's API is free. Both require orders to come from a registered static IP.

| What | Cost | Why |
|---|---|---|
| Cloud server with a static IP | AWS Lightsail 2 GB (about $12 a month) or Oracle Cloud Always Free (₹0) | SEBI rules: API orders must come from a registered static IP |
| Broker API app: Zerodha Kite Connect, or Upstox | Zerodha ₹500 a month; Upstox free | live prices, history and orders |
| Hugging Face PRO | $9 a month, includes $2 of model use | lets you pay for model use beyond the free allowance |
| Hugging Face model use | about $1–2.50 a trading day with the default models (estimate) | capped by `HF_DAILY_BUDGET_USD`, default $3 |
| Firebase (push alerts) | free | optional |
| Upstox Analytics token | free | optional: overseas indices and FII/DII figures, and prices before the day's login |

The model-use estimate assumes the scout reads 3 indices every 5 minutes (about 186 calls a day of ~5,000 tokens each)
and the decider is asked 5–20 times. The app shows the real spend per model.

## Running on a phone or laptop

`start.sh` sets everything up in Termux on Android or on Ubuntu/Debian. It gets the code, installs Python and
PostgreSQL, asks for your Hugging Face key once, then asks which broker to use (Zerodha or Upstox; Enter keeps the last
choice) and opens a free Cloudflare HTTPS tunnel. The first time you pick a broker it explains the app to create there,
with the exact redirect URL, and asks for that app's API key and secret. It then shows the broker's redirect URL and
starts the server only after you confirm you have saved it in the broker's app. Run it again at any time to update,
restart or switch broker.

```
curl -fsSL https://raw.githubusercontent.com/soniharish2018/Trade-/add-index-desk/start.sh -o start.sh
bash start.sh
```

- On a phone: install Termux from F-Droid, set its battery use to Unrestricted, and leave the Termux session open
  while the market is open. The first run compiles a few packages, which takes 20–40 minutes.
- The free tunnel gets a new address each time it restarts (after `stop` or a reboot). Running the script again keeps
  an open tunnel, and asks about the redirect URL again only when the address has changed. For a fixed address, create
  a Cloudflare tunnel for your own domain and run `CF_TUNNEL_TOKEN=... PUBLIC_URL=https://desk.yourdomain.com bash start.sh`.
- Live orders need a static IP, because the broker refuses orders from any address you haven't whitelisted. Either use a
  server (step 1 below) or, if your home internet has a static IP from your ISP, whitelist that IP and run the server
  on a device that stays on your home Wi-Fi (a spare phone or laptop, with Android's switch to mobile data turned off).
  Check the IP first: the router's WAN address must match what `curl -4 checkip.amazonaws.com` prints, and must not
  start with 100.64 to 100.127, 10., 172.16 to 172.31 or 192.168. No port forwarding is needed: the broker checks the
  address orders come from, and the tunnel still carries the app and the login. Orders go out over IPv4; if the IP you
  whitelisted is IPv6, add `KITE_ORDERS_IPV4=false` to backend/.env.

## 1. Server

Pick one. Both give the server a static IP, which the broker needs for orders.

**Option A: AWS Lightsail, Mumbai (about $12 a month)**

1. Create an instance in **Mumbai (ap-south-1)**: Linux, Ubuntu 24.04, the 2 GB plan.
2. Networking → **Create static IP** and attach it to the instance.
3. Networking → IPv4 firewall: allow **HTTPS (443)** as well as SSH and HTTP.

**Option B: Oracle Cloud Always Free (₹0)**

1. Sign up at https://www.oracle.com/cloud/free/ and choose **India West (Mumbai)** as the home region. Free servers
   can only be created in the home region, and it cannot be changed later.
2. Compute → Instances → **Create instance**:
   - Image: Canonical Ubuntu 24.04.
   - Shape: Ampere **VM.Standard.A1.Flex** with 1 OCPU and 2 GB memory (the free Ampere allowance is now 2 OCPUs and
     12 GB in total).
   - Networking: create a new virtual cloud network with a public subnet, and assign a public IPv4 address.
   - SSH keys: save the private key it offers.
   If it reports no capacity, try again later.
3. Make the IP static: the instance → Attached VNICs → the VNIC → IPv4 Addresses → ⋮ → Edit → **No public IP** →
   Update. Then Edit again → **Reserved public IP** → create a new one → Update.
4. Open the web ports: the instance → its subnet → the security list → **Add Ingress Rules**: source CIDR
   `0.0.0.0/0`, IP protocol TCP, destination port range `80,443`.
5. Oracle stops free servers it considers idle for a week. A 2 GB server running this should stay above its memory
   threshold; upgrading the account to Pay As You Go removes the risk, and the Always Free resources stay free.

Any other VPS with a static IPv4 and Ubuntu 24.04 works the same way.

## 2. Broker app: Zerodha or Upstox (pick one)

**Zerodha Kite Connect (₹500 a month)**

1. Sign in at https://developers.kite.trade with your Zerodha account and create a **Connect** app.
2. Redirect URL: `https://<static-ip-with-dashes>.sslip.io/api/kite/callback`, for example
   `https://141-148-200-10.sslip.io/api/kite/callback`. Leave the postback URL empty.
3. In your developer profile, add the server's **static IP** (one backup IP is allowed). Without it Zerodha refuses
   every order from the server; prices still work.
4. Keep the app's API key and secret for step 4.

**Upstox (free)**

1. Sign in at https://account.upstox.com/developer/apps with your Upstox account and create a new app.
2. Redirect URL: `https://<static-ip-with-dashes>.sslip.io/api/upstox/callback`. Upstox is told this address at
   every login and refuses one that does not match the app exactly.
3. In the app's static IP settings, add the server's **static IP** as the Primary IP (a Secondary IP is allowed).
   Without it Upstox refuses every order; prices still work. The IPs can be changed once a week.
4. Keep the app's API key and secret for step 4.
5. Optional: an Analytics token (same page) adds overseas indices and FII/DII figures and keeps prices flowing before
   the day's login. Put it in `UPSTOX_ACCESS_TOKEN` in `infra/.env`.
6. Only if you register the strategy with the exchange as an algo (more than 10 orders a second; this app places far
   fewer), set `UPSTOX_ALGO_NAME` to its name; it is sent with every order.

## 3. Hugging Face

1. Create an account at https://huggingface.co and subscribe to **PRO**.
2. **Payment:** Hugging Face does not accept Indian-issued credit cards yet. Either use a card issued in another
   country, or create a Hugging Face organization, link it to your AWS account through the *Hugging Face Platform*
   listing on AWS Marketplace, and set `HF_BILL_TO=<organization name>` in `infra/.env` so model use is billed there.
   I could not confirm that AWS accounts registered in India can subscribe through the Marketplace, so check that
   before relying on it.
3. Settings → Access Tokens → new fine-grained token with **Make calls to Inference Providers**. Keep it for step 4.

## 4. Install

```
ssh ubuntu@<static-ip>                      # Oracle: ssh -i <private-key-file> ubuntu@<static-ip>
sudo apt-get update && sudo apt-get install -y git
git clone -b add-index-desk https://github.com/soniharish2018/Trade- index-desk
cd index-desk/infra && ./install.sh
```

It installs Docker, opens the firewall (including Oracle's), asks which broker to use and for its API key and secret
and your Hugging Face key, starts the
database, the server and HTTPS at `https://<static-ip-with-dashes>.sslip.io`, and prints the app token. That address
needs no domain purchase; to use your own domain, point an A record at the static IP and change `DOMAIN` in
`infra/.env`.

## 5. The app

Open the `android` folder in a recent Android Studio (it uses Android Gradle Plugin 9.3 and Gradle 9.7) and press
Run, or push the project to GitHub and download the APK that the CI workflow builds (Actions → latest run →
`index-desk-apk`). On first start, enter the server address and app token.

## 6. Every trading day

Open the app and tap **Log in to Zerodha** (or **Log in to Upstox**). Zerodha ends each session around 6 AM and
Upstox at 3:30 AM, so this is needed once a day; the app reminds you from 08:45 if you have not.

## 7. Push alerts (optional)

Without this, alerts appear while the app is running. To get them on a locked phone:

1. Create a Firebase project and add an Android app with package `com.indexdesk.app`.
2. Download `google-services.json` into `android/app/` and rebuild the app.
3. Project settings → Service accounts → **Generate new private key**. Save it as `infra/secrets/firebase.json`,
   add `FCM_CREDENTIALS_FILE=/secrets/firebase.json` to `.env`, and run `docker compose up -d` in `infra`.

## 8. How to start trading

1. **Paper** for at least two to three weeks. Every plan that passes the checks is also traded on paper for each model,
   so Performance → model scoreboard shows which models do well on these indices.
2. **Approve each trade** with small limits (for example ₹1,000 per trade, ₹3,000 per day, 1 lot).
3. **Automatic** only if the approved trades held up.

The red button in Settings switches trading off and closes everything at once.

## Running the server

- Logs: `docker compose logs -f app` in `infra`.
- Update: `git pull` in `index-desk`, then `./install.sh` again in `infra`. Open trades are picked up again after a restart and
  their stop-loss orders are checked.
- Backups: a database dump every day at 16:30 IST in `infra/backups`, kept for 30 days.
