# Sellorita

Autonomous multi-agent social media content platform for local businesses (CSE 816 project).
Design: [Plans/system_architecture.md](Plans/system_architecture.md) · Build plan: [Plans/team_execution_devops_build_plan.md](Plans/team_execution_devops_build_plan.md)

## Repository layout

| Path | Owner | Contents |
| --- | --- | --- |
| `libs/common/` | Dev A | Shared package; settings, JSON logger, schemas, DB models + Alembic migrations, MinIO storage, Celery config |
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
| StaticPost | LLM writes HTML/CSS fragments; headless Chrome screenshots them to a 1080x1080 PNG |
| ReelProduction | LLM writes HTML/CSS + GSAP tweens; HyperFrames lints and renders a 1080x1920 MP4 (`REEL_SECONDS`) |

STATIC_POST and REEL need `chrome-headless-shell`, `hyperframes` and GSAP (`GSAP_JS_PATH`), which the
worker image provides; on Windows, run that image or keep `MOCK_MODE=true` for those formats. LLM
HTML is checked before rendering (no URLs, network APIs or extra `<script>` tags) and gets the
product photo as a local file, so pages never need the network.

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

* **Shop** page: create/edit the shop (colours, font, tone, schedule) and upload product photos.
* **Proofs** page: start a Reel/Post/Tweet, watch it move through *In the works* (polled every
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
* **Worker shutdown:** tasks are acknowledged late, so a pod killed mid-render gets its task redelivered.
  Give pods a `terminationGracePeriodSeconds` longer than one render (60s+) so a scale-down usually
  finishes the current task first.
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
  the stage on a non-zero exit; archive `evals/reports/*.json`. In CI with `MOCK_MODE=true` it
  takes seconds and costs nothing; a nightly job with `MOCK_MODE=false` measures the real model.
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
