# Deployment

[SETUP.md](SETUP.md) gets the kiosk answering at `http://localhost:8501` on one
computer. This guide makes it a service: reachable on your network over HTTPS,
started automatically, monitored, and shown on a kiosk screen if you want one.

1. [Choose how people will use it](#1-choose-how-people-will-use-it)
2. [Give it a name and an HTTPS certificate](#2-give-it-a-name-and-an-https-certificate)
3. [Put nginx in front](#3-put-nginx-in-front)
4. [Start everything automatically](#4-start-everything-automatically)
5. [Set up the kiosk screen](#5-set-up-the-kiosk-screen) (optional)
6. [Put it on your website](#6-put-it-on-your-website) (optional)
7. [Network and security checklist](#7-network-and-security-checklist)

---

## 1. Choose how people will use it

| | Server (this repository) | Plus |
|---|---|---|
| **Web only**: people use their own phones and laptops | Required | A link or QR code ([section 6](#6-put-it-on-your-website)) |
| **Walk-up kiosk** | Required | A screen in kiosk mode ([section 5](#5-set-up-the-kiosk-screen)) |
| **Dedicated kiosk app** | Required | [desktop/](../desktop/README.md) on the kiosk computer |

The server and the kiosk screen can be the same computer (a Mac mini with a monitor
on the library floor) or two (the server in a back room, a tablet at the desk).

## 2. Give it a name and an HTTPS certificate

Browsers warn about pages without a trusted certificate, and they won't allow a
microphone (for future voice features) without one. Ask your campus IT for:

1. **A host name** in campus DNS pointing to the server, e.g. `kiosk.library.example.edu`.
   People should use this name, not the IP address: certificate authorities
   don't issue certificates for private IP addresses (10.x, 192.168.x, 172.16-31.x).
2. **A certificate for that name.** Most US universities get them free through InCommon,
   or have their own campus certificate authority that managed devices already trust.
   IT will probably ask for a certificate signing request (CSR):

   ```bash
   mkdir -p certs
   openssl req -new -newkey rsa:2048 -nodes \
       -keyout certs/kiosk-key.pem -out certs/kiosk.csr \
       -subj "/CN=kiosk.library.example.edu" \
       -addext "subjectAltName=DNS:kiosk.library.example.edu"
   ```

   Send `certs/kiosk.csr` to IT. **Keep `certs/kiosk-key.pem` private.** It never leaves
   this computer, and `.gitignore` keeps all `.pem` files out of Git. Save the certificate
   IT sends back (with its intermediate "chain" certificates, in one file) as `certs/kiosk.pem`.
3. **Renewal.** Public certificates now last at most about 200 days. Ask IT how renewal
   works, and put the date on a calendar if it isn't automatic.

If the server can be reached from the internet, or your DNS provider has an API,
[Let's Encrypt](https://letsencrypt.org) (with `certbot`) can issue and renew certificates
automatically. For a name that only exists inside campus, it needs the DNS challenge, which
IT has to set up.

<details>
<summary>For testing only: a self-made certificate (mkcert)</summary>

[mkcert](https://github.com/FiloSottile/mkcert) makes a certificate that only computers
you set up will trust:

```bash
brew install mkcert && mkcert -install
mkcert -cert-file certs/kiosk.pem -key-file certs/kiosk-key.pem \
    kiosk.library.example.edu localhost 127.0.0.1
```

Any other device shows a "not private" warning, unless you install mkcert's root
certificate (`rootCA.pem` in the folder `mkcert -CAROOT` prints) on it and mark it trusted.
That's reasonable for a single kiosk device you manage, and not for the public.
**Never copy `rootCA-key.pem` anywhere.** Anyone who has it can make certificates
your devices will trust.
</details>

Streamlit and the admin dashboard also use the certificate. `run-daemon.sh` and
`run-admin.sh` look for `certs/localhost.pem` and `certs/localhost-key.pem`, so either
name your files that way or link them:

```bash
ln -sf kiosk.pem certs/localhost.pem && ln -sf kiosk-key.pem certs/localhost-key.pem
```

## 3. Put nginx in front

Streamlit listens on port 8501. nginx serves the standard ports (443 for HTTPS, and 80,
which it redirects to HTTPS) and passes everything to Streamlit, including the
WebSocket connection the page needs.

1. Copy [deploy/nginx.conf.example](../deploy/nginx.conf.example) to nginx's
   configuration (`/opt/homebrew/etc/nginx/nginx.conf` on a Mac) and replace `APP_DIR`
   with the full path of this folder.
2. Check and start it:

   ```bash
   nginx -t                        # "syntax is ok"
   brew services start nginx       # Linux: sudo systemctl enable --now nginx
   ```

3. Open `https://kiosk.library.example.edu` from another computer.

On a Mac, a Homebrew nginx service can use ports 80 and 443 without root. Don't
use the macOS packet filter (`pf`) to forward ports. Other software can reload `pf`
and silently drop the rule, which took the reference kiosk offline once.

## 4. Start everything automatically

### macOS

**The kiosk and the health check** (LaunchDaemons: they start at boot, and the kiosk
restarts within 30 seconds if it stops). Run once, from the account the kiosk should run as:

```bash
sudo bash setup-daemon.sh
```

**The nightly refresh and the admin dashboard** (LaunchAgents). Edit `APP_DIR` in each file
in [deploy/launchd/](../deploy/launchd/), then:

```bash
cp deploy/launchd/*.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/edu.example.kiosk.nightly-refresh.plist
launchctl load ~/Library/LaunchAgents/edu.example.kiosk.admin.plist
```

**Ollama, PostgreSQL and nginx** run as Homebrew services, which start at login:
`brew services list` should show all three as `started`.

**Mac settings** for a computer that must always be on:

- System Settings → Energy: turn on **Prevent automatic sleeping** and
  **Start up automatically after a power failure**.
- System Settings → Users & Groups: **Automatically log in** as the kiosk account.
  LaunchAgents and Homebrew services run only while that account is logged in.
- Schedule macOS updates for a time you can check on the kiosk afterwards.

### Linux

Edit `APP_DIR` and `KIOSK_USER` in the files in [deploy/systemd/](../deploy/systemd/), then:

```bash
sudo cp deploy/systemd/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now library-kiosk library-kiosk-admin \
    library-kiosk-nightly.timer library-kiosk-health.timer
```

### Check it

Restart the computer, wait 2 minutes, and open the kiosk address. Then run the alert
test from [OPERATIONS.md](OPERATIONS.md#alerts).

## 5. Set up the kiosk screen

Any device with a modern browser can be the kiosk screen. The kiosk already clears
the conversation after 2 minutes without activity, so the next person starts fresh.

| Device | Locking it to the kiosk page |
|---|---|
| **iPad** | Settings → Accessibility → **Guided Access**; open the kiosk in Safari (Add to Home Screen gives a full-screen icon), triple-click to lock |
| **Chromebook** (managed) | Google Admin: a **kiosk app** or **Managed Guest Session** opening the kiosk address |
| **Mac or Windows with Chrome** | Start Chrome in kiosk mode: `open -a "Google Chrome" --args --kiosk https://kiosk.library.example.edu` (Windows: `chrome.exe --kiosk https://...`); for Windows, see also **Assigned Access** |
| **Any computer** | The [desktop app](../desktop/README.md) with `--kiosk`: full screen, can't be closed or used to browse; links appear as QR codes for visitors' phones |

Things that make a walk-up kiosk work well:

- **A real keyboard.** On-screen keyboards cover half the answer. A small keyboard on
  a shelf works better than a touchscreen alone.
- **Height and reach** that work for someone standing or seated (a wheelchair user),
  and a screen angled away from glare.
- **A sign** saying what it is, that answers are AI-written and should be checked, and
  how to reach a librarian.
- **Privacy.** Questions show on screen until the next person arrives (or 2 minutes
  pass). Put the screen where passers-by can't read it over someone's shoulder.

## 6. Put it on your website

- **A link or button** to the kiosk address, from your home page or "Ask a Librarian" page.
- **A QR code** on signs, study-room doors and printers.
- **Embedded in a page**, in a frame. Streamlit's `?embed=true` hides its menu:

  ```html
  <iframe src="https://kiosk.library.example.edu/?embed=true"
          title="Ask the library AI" style="width:100%; height:700px; border:0"></iframe>
  ```

  The kiosk must be reachable by everyone the page is meant for. If your website is public
  and the kiosk is campus-only, off-campus visitors will see an empty frame.

## 7. Network and security checklist

- [ ] **Firewall:** only ports 443 and 80 are open to users. Allow port 5000 (admin
      dashboard) only from staff networks; ask IT for a firewall rule. Ports 8501 (Streamlit),
      11434 (Ollama) and 5432 (PostgreSQL) should be reachable from this computer only.
      Ollama and PostgreSQL listen only locally by default; keep it that way.
- [ ] **Exposed to the internet?** Each question keeps the GPU busy for about 5 seconds.
      A public kiosk needs request limits (nginx `limit_req`), and should be watched for abuse.
- [ ] **`.env` is readable only by the kiosk account:** `chmod 600 .env`.
- [ ] **The admin password is long and unique.** The dashboard refuses to start with the
      placeholder values from `.env.example`.
- [ ] **Certificates:** the private key stays on this computer; the renewal date is on a calendar.
- [ ] **Updates:** a plan for macOS or Linux security updates, and for Python packages
      (`pip install -U ...` then test, see [OPERATIONS.md](OPERATIONS.md#testing-changes)).
