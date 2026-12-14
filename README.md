# Sellorita

Autonomous multi-agent social media content platform for local businesses (CSE 816 project).
Design: [Plans/system_architecture.md](Plans/system_architecture.md) · Build plan: [Plans/team_execution_devops_build_plan.md](Plans/team_execution_devops_build_plan.md)

## Repository layout

| Path | Owner | Contents |
| --- | --- | --- |
| `libs/common/` | Dev A | Shared package: settings, JSON logger, schemas, DB models + Alembic migrations, MinIO storage, Celery config |
| `services/api_gateway/` | Dev A | FastAPI app (`app` package) |
| `services/agent_worker/` | Dev A | Celery + LangGraph worker (`worker` package) |
| `tests/` | Dev A | pytest suite |
| `docker/docker-compose.dev.yml` | Dev A | Postgres + Redis + MinIO for local development |
| `docker/` (rest), `k8s/`, `ansible/`, `Jenkinsfile` | Dev B | Infrastructure and CI/CD |

## Local development (Python 3.11+)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows; use `source .venv/bin/activate` on Linux/macOS
pip install -r requirements-dev.txt
copy .env.example .env          # `cp` on Linux/macOS
docker compose -f docker/docker-compose.dev.yml up -d --wait   # Postgres, Redis, MinIO
sellorita-migrate               # = alembic upgrade head
pytest
uvicorn app.main:app --app-dir services/api_gateway --reload
```

Then open http://localhost:8000/api/v1/docs (interactive API docs) or http://localhost:8000/api/v1/readyz.

Run the agent worker and the scheduler in two more terminals (on Linux/macOS, drop `--pool=solo`):

```bash
celery --workdir services/agent_worker -A worker.celery_app worker -Q campaigns --pool=solo
celery --workdir services/agent_worker -A worker.celery_app beat     # exactly one instance
```

With `MOCK_MODE=true`, a campaign goes `QUEUED -> PROCESSING -> PENDING_REVIEW` in a couple of
seconds. No LLM is called; FFmpeg really encodes a brand-coloured MP4/PNG and uploads it to MinIO.
To demo the QA retry loop, set `MOCK_QA_FAILURES=1` (one rejection, then pass) or `3` (ends `FAILED`). The MinIO console is at http://localhost:9001
(user `sellorita`, password `sellorita_dev`, local-only defaults from `.env.example`).

### Real LLM mode

Set `MOCK_MODE=false` and `LLM_API_KEY` (an OpenRouter key) in `.env`, then restart the worker.
Every agent talks to `LLM_BASE_URL` (any OpenAI-compatible Chat Completions API; OpenRouter by
default) using `LLM_MODEL_SMART` / `LLM_MODEL_FAST` (default `nvidia/nemotron-3-ultra-550b-a55b`;
append `:free` for OpenRouter's rate-limited free endpoint).

| Agent | Real mode |
| --- | --- |
| NewsTrend | Open-Meteo weather (no key) + NewsAPI headlines (`NEWS_API_KEY`, optional); the LLM picks one safe local hook or none |
| CreativeDirector | LLM writes the brief (hook, script, caption, hashtags, CTA, theme) |
| CopyTweet | LLM adapts the brief to <= 280 characters including hashtags |
| StaticPost | LLM picks one of 6 designed layouts + a colour scheme and writes its text; headless Chrome screenshots it to a 1080x1080 PNG |
| ReelProduction | LLM picks one of 4 animated layouts + a colour scheme and writes its text; HyperFrames lints and renders a 1080x1920 MP4 (`REEL_SECONDS`, 5-60) |

STATIC_POST and REEL need `chrome-headless-shell`, `hyperframes` and GSAP (`GSAP_JS_PATH`), which the
worker image provides; on Windows, run that image or keep `MOCK_MODE=true` for those formats. LLM
HTML is checked before rendering (no URLs, network APIs or extra `<script>` tags) and gets the
product photo as a local file, so pages never need the network.

**Visual design (`VISUAL_MODE`).** By default (`template`) the model only fills slots (layout,
scheme, headline, emphasised words, subline, badge, CTA) of hand-made layouts in
`worker/renderers/templates.py`, which is what makes a small free model look good. The code owns the
rest: `palette.py` derives contrast-checked colour schemes (WCAG AA) from the shop's two colours, and
`fonts.py` pairs fonts by tone from 11 bundled Google Fonts (`worker/assets/fonts/`, OFL, vendored by
`scripts/vendor_fonts.py`), so renders never fall back to Arial and never need the network.
`VISUAL_MODE=freeform` brings back the original path where the model writes the HTML/CSS/GSAP itself.
In freeform Reels the model animates with named presets (`enter("#hook", "pop", 0.2)`, `words`,
`pulse`, `kenburns`, `float`; prompt `reel/v2`), which small models get right far more often
than raw GSAP.

**Photos, logos and music.** Before a layout uses the featured product photo, `photo.py` applies
its EXIF rotation, downsizes it to 1600 px, grades it gently, cuts the product out with the
U²-Net "silueta" ONNX model (baked into the worker image, about a second on CPU) when the mask
looks clean, and finds the product's centre so circle and panel crops keep it in frame. Layouts
float cutouts on the brand colours (`showcase`, `offer_burst`, `poster`, and the `kinetic` and
`spotlight` Reels). A shop logo (`PUT /api/v1/shops/{id}/logo`, or the Shop page) is trimmed and
shown on a chip next to the shop name and on every Reel end card. Every Reel gets a music bed
synthesised by `music.py` (upbeat, chill, festive or elegant, picked by the model; `none` turns
it off): original audio, so there is nothing to license, with risers and hits timed to the
Reel's scene changes, loudness-normalised to -15 LUFS when FFmpeg muxes it in. Settings:
`PHOTO_CUTOUT`, `CUTOUT_MODEL_PATH`, `REEL_MUSIC`.

**Visual QA and layout options.** Before rendering, `visual_qa.py` loads the page in headless
Chrome with an audit script (for a Reel, at the middle of each act) and rejects visible text
that runs off the canvas, overlaps other text, is too small for a phone, or has too little
contrast. The problems go back to the LLM as QA feedback, like a lint error, before any render
time is spent; rendered media is also checked for blank frames. Template-mode posts are then
rendered in `POST_VARIANTS` layouts (default 3, same text, no extra LLM call); the dashboard
shows them as thumbnails under the proof and `POST /api/v1/campaigns/{id}/variant` makes the
chosen one the campaign's media. Reels stay single (one render takes about a minute). The
eval rubric adds `media_not_blank` in real mode. Settings: `VISUAL_QA`, `POST_VARIANTS`.
To look at every layout without an LLM, DB or MinIO (writes to `renders/templates/`):

```bash
python scripts/render_templates.py --photo path/to/product.jpg            # 6 posts x 3 schemes
python scripts/render_templates.py --reels --layouts kinetic --schemes dark --tone premium
python scripts/render_templates.py --reels --layouts spotlight --logo logo.png --music festive
```

Prompts live in `services/agent_worker/worker/prompts/{agent}/v{N}.md`. Agents use the newest
version; pin one with `PROMPT_VERSIONS='{"copy_tweet": "v1"}'`. Each campaign's
`agent_metadata.llm_usage` records the prompt version, model, tokens and USD cost per agent call,
including attempts whose render failed.

The integration tests need the dev services running. They use their own `sellorita_test`
database and `sellorita-test` bucket (see `tests/conftest.py`), and skip with a message if a
service is unreachable. Pipeline tests run Celery tasks in-process (`.apply()`), so no worker is
needed. They write the intelligence cache to Redis DB 15, not the dev DB 2. FFmpeg must be on `PATH`.

### Review dashboard (services/frontend)

React + Vite + TypeScript. With the API on :8000:

```bash
cd services/frontend
npm install
npm run dev          # http://localhost:5173, proxies /api to http://localhost:8000
npm run build        # typecheck + production build into dist/
```

* **Shop** page: create/edit the shop and upload a logo and product photos. It guides the owner:
  quick-pick chips for the category and tone, recommended colour palettes (ones suited to the
  category first, all contrast-checked), font styles previewed in the real bundled fonts, a
  warning when the two colours are too close, and a live sketch of a post. Palettes, font
  pairings and tones come from `libs/common/common/brand_presets.py` via
  `GET /api/v1/brand-presets`, the same data the worker renders with.
* **Proofs** page: start a Reel/Post/Tweet (pick which product to feature, or take the next one
  in rotation, and optionally say what you want: "mention we're open till midnight"; the
  creative director builds the brief around it, prompt `creative_director/v2`), watch it move through *In the works* (polled every
  3 s while anything is in flight), then edit the caption inline and **Approve & publish** or
  **Reject** with a note. Approved drafts get a PUBLISHED stamp; publishing is simulated
  (status + `published_at`), no social network is called.
* The app only calls the relative `/api/v1` path, so the browser sees one origin (no CORS).
  Media plays straight from MinIO via presigned URLs (`MINIO_PUBLIC_ENDPOINT`).

Review API: `GET /shops/{id}/campaigns?status=...`, `PATCH /campaigns/{id}`,
`POST /campaigns/{id}/approve|reject|publish` (409 on an invalid status change; rows are locked
with `SELECT ... FOR UPDATE` so two reviewers cannot both win).

For real-mode media on Windows, `tools/` pins GSAP (`npm install --prefix tools`); point
`GSAP_JS_PATH` at `tools/node_modules/gsap/dist/gsap.min.js` and `CHROME_BINARY` at the
`chrome-headless-shell` that `hyperframes browser ensure` downloads.

### LLM evals (evals/)

`evals/run_evals.py` puts the fixed golden set (`evals/golden_set.json`, 9 shops, 3 per
format) through the real pipeline in-process and reports, per case and per format: QA pass rate
(reached `PENDING_REVIEW`), a rubric score (brand and product/offer mentioned, clean hashtags,
platform length, media present), retries, latency, tokens and cost, plus the prompt versions used.
Each case gets a temporary shop that is deleted afterwards; a JSON report lands in `evals/reports/`.

```bash
python evals/run_evals.py                         # gate: QA pass rate >= 80%
python evals/run_evals.py --formats TWEET --threshold 0.9 --min-score 0.8
python evals/run_evals.py --cases cafe-bengaluru-tweet --keep --verbose
```

Exit code 0 = gate passed, 1 = quality below threshold, 2 = could not run. With
`MOCK_MODE=true` it is a seconds-long plumbing check (CI); with `MOCK_MODE=false` it measures the
real prompts and model, so compare reports before and after changing a prompt version.

### Changing the database schema

Edit `libs/common/common/models.py`, then generate and review a migration:

```bash
sellorita-migrate revision --autogenerate -m "add xyz"   # writes common/migrations/versions/...
sellorita-migrate upgrade head
```

Never call `Base.metadata.create_all()`. `test_migration_matches_models` fails if the models
and migrations drift apart.

## Docker notes for Dev B

* **Migrations:** the migration scripts ship inside `sellorita-common`, so any image that installed it
  can run them. Use `sellorita-migrate` (no arguments, which means `upgrade head`) as the command of the
  compose `migrate` service and of `k8s/jobs/db-migrate.yaml`. It reads the same `POSTGRES_*` env vars
  as the services and exits non-zero on failure.
* **API image vs worker image:** the API publishes tasks by name (`send_task`) and never imports
  `worker`, so `Dockerfile.api` needs only `libs/common` + `services/api_gateway`. Start command:
  `uvicorn app.main:app --host 0.0.0.0 --port 8000` (the app writes its own JSON access log).
  Probes: liveness `GET /api/v1/healthz`, readiness `GET /api/v1/readyz` (503 while Postgres, Redis or
  MinIO is unreachable).
* **Worker image:** command `celery -A worker.celery_app worker -Q campaigns --concurrency=1`
  (workdir = the directory containing the `worker` package). It needs `ffmpeg`/`ffprobe` on `PATH` (or
  `FFMPEG_BINARY`) and a writable `RENDER_SCRATCH_DIR` (default: the system temp dir, e.g. `/tmp`).
  One render per pod (`--concurrency=1`) lines up with KEDA scaling on queue length.
* **Beat:** same image, command `celery -A worker.celery_app beat`, `replicas: 1`, never autoscaled.
  It writes its small `celerybeat-schedule` state file into `RENDER_SCRATCH_DIR`.
* **Worker shutdown:** tasks are acknowledged late, so a pod killed mid-render gets its task redelivered,
  but only after Redis's 1 h visibility timeout. So a campaign run is capped at
  `TASK_SOFT_TIME_LIMIT_SECONDS` (720 s, hard limit +60 s) and the worker pod's
  `terminationGracePeriodSeconds` is 900 s: a scale-down always lets the current task finish.
  `tests/test_heartbeat.py` fails if the two drift apart.
* **Worker/Beat probes:** both processes touch a heartbeat file from their main loop
  (`worker/heartbeat.py`); the probes check it is fresh (`find /tmp/sellorita-worker.heartbeat -mmin -2`).
* **Rendering (REEL/STATIC_POST in real mode):** keep the spike's install block (HyperFrames
  0.9.72, `chrome-headless-shell`, GSAP at `/opt/vendor/gsap.min.js`), `/dev/shm` >= 512 MB and
  about 2 CPU / 2 GiB per pod. The worker already sets `HYPERFRAMES_NO_TELEMETRY=1` and
  `DO_NOT_TRACK=1` for its render subprocesses; set them in the image too. `CHROME_BINARY`,
  `HYPERFRAMES_BINARY` and `GSAP_JS_PATH` override the paths if they differ.
* **Worker egress (NetworkPolicy):** Postgres, Redis, MinIO, plus HTTPS to `openrouter.ai`,
  `api.open-meteo.com`, `geocoding-api.open-meteo.com` and `newsapi.org`. Nothing else: the
  renderer runs LLM-written HTML, and denying other egress is the last line of defence.
* **Secrets from Vault:** `LLM_API_KEY` (replaces `ANTHROPIC_API_KEY`) and `NEWS_API_KEY`.
* **Frontend image:** multi-stage build. Stage 1 `node:22-alpine`: `npm ci && npm run build` in
  `services/frontend`; stage 2 `nginx:alpine` serving `dist/` with the existing `docker/nginx.conf`
  (`try_files ... /index.html` and `/api/` proxied to the API). Fix line 16 of `nginx.conf`: the
  `//send ip...` comment is not valid nginx syntax (use `#`).
* **Jenkins eval gate:** after the unit tests, run `python evals/run_evals.py` in the test
  environment (same image and env vars as the worker, plus the repo's `evals/` folder) and fail
  the stage on a non-zero exit; archive `evals/reports/*.json`. CI always runs it with
  `MOCK_MODE=true` (seconds, no LLM calls). Real-model runs (`MOCK_MODE=false`) are done by hand and
  kept small (e.g. `--formats TWEET`), because the free model is rate-limited.
* **KEDA:** tasks land in the Redis list `campaigns` on DB 0 (`LLEN campaigns` = queue length).
* **Presigned URLs through the ingress:** route `/sellorita-media/` to MinIO with the path and `Host`
  unchanged, and set `MINIO_PUBLIC_ENDPOINT` to the ingress origin (see DESIGN.md 4.2).
* **MinIO image:** `minio/minio` is gone from Docker Hub and quay.io. Use the pinned Pigsty build from
  `docker/docker-compose.dev.yml` (`pgsty/minio`, `pgsty/mc`). It has `bash` but no `curl`/`grep`; the
  compose healthcheck shows a probe that works. In K8s, use an `httpGet` probe on
  `/minio/health/live` and `/minio/health/ready`, port 9000.


Each service image installs the shared library first, then the service requirements:

```dockerfile
COPY libs/common /opt/libs/common
RUN pip install /opt/libs/common
COPY services/api_gateway/requirements.txt .
RUN pip install -r requirements.txt
COPY services/api_gateway/app ./app
```

## Deploying on the demo VM (Phase 2/3)

Sized for one VirtualBox VM: **4 vCPU, 12 GB RAM, 50 GB disk, NAT**, Ubuntu 25.04, running K3s,
Vault, Elasticsearch/Kibana and Jenkins side by side.

* **Provision:** `ansible-playbook -i ansible/inventory.ini ansible/site.yml --ask-vault-pass`. Installs
  K3s + KEDA + ingress-nginx, Vault (with a `vault-unseal` systemd unit, so Vault unseals itself after
  every reboot), Elasticsearch/Kibana, Filebeat, and imports the Kibana dashboard
  (`elk/sellorita-kibana-dashboard.ndjson`). If Vault data exists but its key file is gone, the role
  stops; `-e vault_allow_reset=true` wipes and re-initializes it.
* **Deploy (Jenkins Stage 5):** data layer → `db-migrate` Job with the new image →
  `kubectl apply -k` of `k8s/kustomization.yaml` with the images pinned to `${BUILD_NUMBER}`. Every
  manifest change (probes, resources, HPA, KEDA) is applied, not only the image tag. Deploys run on
  `main` only.
* **Jenkins credentials:** `dockerhub-creds` (username/password) only. Tests and the eval gate run
  with `MOCK_MODE=true`, so CI never calls the LLM.
* **Capacity:** `agent-worker` requests 500m / 1 GiB and may use 2 CPU / 2 GiB while rendering
  (`/dev/shm` counts against it); KEDA scales it 1 → 3 at 2 queued tasks per pod. The API HPA keeps
  2-4 replicas. Each pod gets only the Vault secrets it uses (Beat gets none, the API no LLM key).
* **LLM model:** the ConfigMap uses OpenRouter's free Nemotron endpoint (`:free`, reasoning
  `medium`). It is rate-limited per minute and per day, so CI and the load test run in mock mode;
  real generations are for one-at-a-time demos from the dashboard.
* **AppArmor:** most pods (and ingress-nginx) run with `appArmorProfile: Unconfined`. That was needed
  on this Ubuntu 25.04 host, whose newer AppArmor policy conflicts with the container runtime of
  K3s v1.30. Keep it while the VM stays on that combination; re-test without it after a K3s upgrade.

### Load test (KEDA + Kibana demo)

```bash
kubectl get hpa,deploy -n sellorita -w            # second terminal: watch agent-worker 1 -> 3
python scripts/load_test.py --count 15            # on the VM; http://localhost by default
python scripts/load_test.py --skip-k8s --base-url http://localhost:8000   # docker compose (mock)
```

Runs entirely in **mock mode**, so it never touches the rate-limited free LLM. On the cluster it
first runs `kubectl set env deployment/agent-worker MOCK_MODE=true MOCK_LLM_LATENCY_SECONDS=15`
(each would-be LLM call sleeps 15 s, so a campaign takes ~30 s and the queue builds up for KEDA),
and when it finishes, fails or is interrupted it removes those overrides again, so the workers go
back to the ConfigMap's real-LLM settings. Both switches roll the workers. If the restore ever
fails, the script prints the `kubectl set env ... MOCK_MODE- MOCK_LLM_LATENCY_SECONDS-` command.

It creates a shop with a product photo, sends 15 concurrent `POST /api/v1/campaigns/generate`
(round-robin TWEET/STATIC_POST/REEL), prints accept latency, then polls until every campaign
leaves QUEUED/PROCESSING. Exit 0 only if all reached `PENDING_REVIEW`. `--mock-latency` changes
the simulated LLM time.
