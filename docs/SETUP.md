# Setup

Nothing here needs buying until you reach that step. Order matters: Zerodha needs the server's IP address, and the
Hugging Face credits are only spent once the server runs.

| What | Cost | Why |
|---|---|---|
| Cloud server with a static IP (AWS Lightsail, Mumbai) | the 2 GB plan; the static IP is free while attached | SEBI rules: API orders must come from a registered static IP |
| Zerodha Kite Connect app | ₹500 a month | live prices, history and orders |
| Hugging Face PRO | $9 a month, includes $2 of model use | lets you pay for model use beyond the free allowance |
| Hugging Face model use | about $1–2.50 a trading day with the default models (estimate) | capped by `HF_DAILY_BUDGET_USD`, default $3 |
| Firebase (push alerts) | free | optional |
| Upstox Analytics token | free | optional: overseas indices and FII/DII figures |

The model-use estimate assumes the scout reads 3 indices every 5 minutes (about 186 calls a day of ~5,000 tokens each)
and the decider is asked 5–20 times. The app shows the real spend per model.

## Paper trading on a phone or laptop

`start.sh` sets everything up in Termux on Android or on Ubuntu/Debian. It gets the code, installs Python and
PostgreSQL, asks for your Kite and Hugging Face keys once, starts the server and opens a free Cloudflare HTTPS tunnel.
Run it again at any time to update and restart.

```
curl -fsSL https://raw.githubusercontent.com/soniharish2018/Trade-/add-index-desk/start.sh -o start.sh
bash start.sh
```

- On a phone: install Termux from F-Droid, set its battery use to Unrestricted, and leave the Termux session open
  while the market is open. The first run compiles a few packages, which takes 20–40 minutes.
- The free tunnel gets a new address each time it restarts. For a fixed one, create a Cloudflare tunnel for your own
  domain and run `CF_TUNNEL_TOKEN=... PUBLIC_URL=https://desk.yourdomain.com bash start.sh`.
- Live orders still need the static-IP server below, because Zerodha refuses orders from any other address.

## 1. Server

1. In AWS Lightsail, create an instance in **Mumbai (ap-south-1)**: Linux, Ubuntu 24.04, the 2 GB plan.
2. Networking → **Create static IP** and attach it to the instance.
3. Networking → IPv4 firewall: allow **HTTPS (443)** as well as SSH and HTTP.
4. Copy this project to the server (git or `scp`), then:
   ```
   cd index-desk/infra
   ./install.sh        # installs Docker; log out and in once
   ./install.sh        # creates .env with generated secrets and prints the static IP
   ```
   It sets `DOMAIN` to `<your-ip-with-dashes>.sslip.io`, which needs no domain purchase. Use your own domain instead
   if you have one (point an A record at the static IP).

Any VPS with a static IPv4 works the same way (an EC2 instance with an Elastic IP, for example).

## 2. Zerodha Kite Connect (₹500 a month)

1. Sign in at https://developers.kite.trade with your Zerodha account and create a **Connect** app.
2. Redirect URL: `https://<DOMAIN>/api/kite/callback` (the installer printed it). Leave the postback URL empty.
3. In your developer profile, add the server's **static IP** (one backup IP is allowed). Without it Zerodha refuses
   every order from the server; prices still work.
4. Put the app's API key and secret in `infra/.env` as `KITE_API_KEY` and `KITE_API_SECRET`.

## 3. Hugging Face

1. Create an account at https://huggingface.co and subscribe to **PRO**.
2. **Payment:** Hugging Face does not accept Indian-issued credit cards yet. Either use a card issued in another
   country, or create a Hugging Face organization, link it to your AWS account through the *Hugging Face Platform*
   listing on AWS Marketplace, and set `HF_BILL_TO=<organization name>` in `.env` so model use is billed there.
   I could not confirm that AWS accounts registered in India can subscribe through the Marketplace, so check that
   before relying on it.
3. Settings → Access Tokens → new fine-grained token with **Make calls to Inference Providers**. Put it in `.env`
   as `HF_TOKEN`.

Then start everything: `./install.sh` a third time. It prints the server address and the app token for the phone.

## 4. The app

Open the `android` folder in a recent Android Studio (it uses Android Gradle Plugin 9.3 and Gradle 9.7) and press
Run, or push the project to GitHub and download the APK that the CI workflow builds (Actions → latest run →
`index-desk-apk`). On first start, enter the server address and app token.

## 5. Every trading day

Open the app and tap **Log in to Zerodha**. Zerodha ends each session early the next morning, so this is needed once
a day; the app reminds you from 08:45 if you have not.

## 6. Push alerts (optional)

Without this, alerts appear while the app is running. To get them on a locked phone:

1. Create a Firebase project and add an Android app with package `com.indexdesk.app`.
2. Download `google-services.json` into `android/app/` and rebuild the app.
3. Project settings → Service accounts → **Generate new private key**. Save it as `infra/secrets/firebase.json`,
   add `FCM_CREDENTIALS_FILE=/secrets/firebase.json` to `.env`, and run `docker compose up -d` in `infra`.

## 7. How to start trading

1. **Paper** for at least two to three weeks. Every plan that passes the checks is also traded on paper for each model,
   so Performance → model scoreboard shows which models do well on these indices.
2. **Approve each trade** with small limits (for example ₹1,000 per trade, ₹3,000 per day, 1 lot).
3. **Automatic** only if the approved trades held up.

The red button in Settings switches trading off and closes everything at once.

## Running the server

- Logs: `docker compose logs -f app` in `infra`.
- Update: copy the new code, then `docker compose up -d --build`. Open trades are picked up again after a restart and
  their stop-loss orders are checked.
- Backups: a database dump every day at 16:30 IST in `infra/backups`, kept for 30 days.
