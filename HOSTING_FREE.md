# Fully-free hosting

Three realistic free options, in the order this app wants them:

| Option | Cost | Chromium for checking | Always on? | Best for |
|---|---|---|---|---|
| **A. Oracle Cloud Always-Free VM + Docker** | ₹0 forever | Yes — full Docker image, several GB RAM | Yes | **Real full hosting attempt** |
| B. Render Free (Blueprint incl. `render.yaml`) | ₹0 | Tight (512 MB free instance), may crash/slow | No — sleeps after ~15 min idle | Quick public link / UI test (see DEPLOY_RENDER.md) |
| C. Hugging Face Spaces (Docker) | ₹0 | Docker + Chromium possible | May sleep/restart | Demo only |

**One warning applies to all three:** NIC sometimes blocks datacenter IPs.
After deploying anywhere, test 2–3 known cards. If they return
"Check Manually", the host's network is being blocked — no free host can
fix that, and the shop-PC run (`./run.sh`) remains the reliable checker.

---

## Option A — Oracle Cloud Always-Free VM (recommended, truly free)

### 1. Create the VM
1. Sign up at <https://cloud.oracle.com> (a card is asked for identity
   verification; Always-Free shapes cost ₹0 — stay inside the
   "Always Free" eligible shapes in the create dialog).
2. **Compute → Instances → Create instance**
   - Image: **Ubuntu 24.04 (ARM64)**
   - Shape: **VM.Standard.A1.Flex (Ampere, ARM64)**, 2 OCPU / 12 GB
     (inside the Always-Free allowance)
   - Networking: assign a **public IPv4**, and in the VCN security list
     allow inbound **22** (SSH) and **5000** (or 80/443 later).
   - Add your SSH public key (or generate one and save the private key).

### 2. Connect and install Docker
SSH into the instance (Windows: built-in OpenSSH in PowerShell, or PuTTY):

```bash
sudo apt update && sudo apt install -y git docker.io docker-compose-v2
sudo usermod -aG docker "$USER"
# log out and back in so the docker group applies
```

### 3. Deploy the app
```bash
git clone https://github.com/methus-ui/ration.git
cd ration
git checkout arena/4434ec3e-ration   # remove once PR #1 is merged into main
docker compose up -d --build
```

First build downloads Python + Chromium (several minutes and ~1–2 GB).
Oracle Ubuntu images also carry a host firewall rule set; if the page
does not load, allow the port on the host too:

```bash
sudo iptables -I INPUT 6 -p tcp --dport 5000 -j ACCEPT
```

### 4. Open and test
- Browse to `http://<instance-public-ip>:5000`.
- Run 2–3 known cards in Auto mode. Good results = hosting works fully.
- Logs if needed: `docker compose logs -f app`

### 5. Optional: domain + HTTPS (free)
Point a free DuckDNS hostname (`*.duckdns.org`) at the VM's public IP and
put Caddy in front (`ports 80/443`, `reverse_proxy app:5000`) — Caddy
debugs certificates automatically. Until then, `:5000` over plain HTTP
works, but only much data (card numbers) travels unencrypted — prefer
HTTPS or a private/VPN-only setup for real shop data.

### 6. Later updates
```bash
git pull origin arena/4434ec3e-ration
docker compose up -d --build
```

Notes:
- Results/jobs live in memory; a container restart clears the current run
  (export first). The repo itself is your backup.
- Oracle may reclaim long-idle Always-Free instances — keep the VM used
  (normal shop checking counts) and keep everything in git.
- ARM64 note: the Docker image (Playwright Chromium) supports ARM64,
  which the free Ampere shape uses.

## Option B — Render Free (already prepared)
Use the Blueprint in [`render.yaml`](render.yaml) — see
[DEPLOY_RENDER.md](DEPLOY_RENDER.md). Zero cost, HTTPS included,
but sleeps when idle and its free RAM is tight for Chromium.

## Option C — Hugging Face Spaces
Create a Docker Space from this repo (needs a `Dockerfile`, now included;
Spaces run on port 7860, which the app picks up via `$PORT`).
Good for a demo; datacenter-IP blocking by NIC is likely, and spaces can
sleep. Not recommended for real shop checking.
