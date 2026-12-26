# Hosting on Render

The app is already Render-shaped: `app.py` listens on `0.0.0.0:$PORT`
(Render sets `PORT`), and [`render.yaml`](render.yaml) is a ready Blueprint.

## ⚠️ Read this first — will card checking work on Render?

The **website** will work on Render. **Live card checking is the uncertain
part**, for two reasons:

1. Checking drives a real Chromium browser (NIC blocks scripted HTTP).
   The Blueprint build installs Chromium, but Render's free instance
   (512 MB RAM) is very tight for Chromium — expect slow starts or crashes.
2. NIC may block or challenge requests coming from a datacenter IP
   (Render, Singapore region) even from a real browser.

So: host on Render to share/open the app anywhere, but **test with 2–3
cards after deploying**. If they come back `Check Manually`, live checking
from Render is being blocked — keep checking on the shop PC (`./run.sh`),
which is proven, and use Render only as the public face. For a serious
Render deployment use a **paid instance (2 GB+)**, ideally the Docker
variant below.

## Deploy (Blueprint — recommended)

1. Push this branch (done) — or merge PR #1 into `main` first.
2. In the [Render dashboard](https://dashboard.render.com): **New →
   Blueprint**, connect the `methus-ui/ration` repo. Render reads
   `render.yaml` automatically.
3. Confirm the settings it proposes (Python, Singapore, free plan,
   branch `arena/4434ec3e-ration`, build/start commands from the file).
4. Create — first build takes several minutes (dependencies + Chromium).
5. Open your `*.onrender.com` URL. Run **one known card** in Auto mode and
   watch the result (and the logs under your service in Render).
6. After PR #1 is merged to `main`, set the service branch to `main`
   (dashboard → Settings, and update `branch:` in `render.yaml`).

Notes & free-plan behaviour:
- Free services spin down after ~15 min idle; the first request after that
  takes ~1 minute to wake. Results/jobs live in memory, so a restart or
  redeploy clears the current run — export before that matters.
- No database or server-side files are required; OCR needs the system
  `tesseract` binary, which the native image may not have — Auto/Manual
  modes do not need it.

## Paid/Docker variant (if the native build can't launch Chromium)

Create `Dockerfile` in the repo root:

```dockerfile
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && playwright install --with-deps chromium
COPY . .
CMD ["python", "app.py"]
```

Then in `render.yaml` change `runtime: python` (and drop `buildCommand`)
to `runtime: docker`, set `plan: standard` (2 GB), and redeploy.
The app reads Render's injected `PORT` automatically.

## Fully free hosting (incl. a real always-on VM)

See [HOSTING_FREE.md](HOSTING_FREE.md) — Oracle Cloud Always-Free VM +
Docker (this repo now ships `Dockerfile`/`docker-compose.yml`) is the
recommended ₹0 full-hosting path; Render/Hugging Face free tiers are
compared there too.
