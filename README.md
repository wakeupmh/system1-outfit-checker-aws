# O look do mozão (`system1-outfit-checker-aws`)

A live demo built for **DevFest SJC** (*"Usando um Modelo de Decisão pra escolher o look do meu mozão"*): a vision **decision model** (**Strands Decider E2B v2**, based on Gemma 4) picks the best of 2 or 3 looks for an occasion in **one forward pass per look — 0 tokens generated**. A **Strands Agents + Amazon Nova** stylist then explains the pick (or suggests what to wear when none fits) in Brazilian Portuguese, using only the structured numbers — it never sees the photos.

Everything runs on AWS, and everything but the GPU is serverless. It is the all-AWS sibling of [system1-outfit-checker](https://github.com/wakeupmh/system1-outfit-checker), which runs the page and the stylist on Google Cloud.

> **Status:** tested locally and in the Lambda runtime, not deployed yet. [`docs/deploy.md`](docs/deploy.md) has the first-run checklist.

It also includes **Termômetro** (`#termometro`), a real-time webcam "fit check" that streams frames to the decider and updates a live 0–100% meter.

Inspired by the Fit Check demo in Liquid AI's [System One Arcade](https://huggingface.co/spaces/LiquidAI/system-one-arcade) ([blog](https://www.liquid.ai/blog/d1-open)). The code, prompts, infrastructure, and art here are original.

---

## Why 0 tokens generated?

Instead of asking a vision LLM to generate a paragraph of reasoning, the decider runs a **single forward pass** and reads the probability distribution over discrete answer classes (e.g. a 0–4 fit level, dress code, colour palette, person/shoes visibility).

- **Fast & deterministic:** ~260 ms per `/score` and **0.5 s** model time for a 3-look `/choose` on an NVIDIA L4 GPU (`ml.g6.xlarge`).
- **No position bias:** each look is scored independently rather than compared side-by-side in one prompt (see `bench/choice_eval.py`).
- **Privacy by design:** photos are scored in memory and never stored; the stylist only receives structured text facts.
- **Honest verdicts:** the UI distinguishes a clear winner (`VITÓRIA DO B`), a close call (`EMPATE TÉCNICO`), and when none of the outfits suits the occasion (`NENHUM COMBINA`, all looks `< 25/100`).

---

## Architecture

```mermaid
flowchart LR
  B[Browser] -->|page| CF[CloudFront] --> S3[(Private S3 bucket)]
  B -->|photos: /choose /score /facts| FD[Front door<br/>Lambda] --> SM[Decider, System 1<br/>SageMaker GPU, 0 to 1]
  B -->|numbers only: /style| ST[Stylist<br/>Lambda + Strands] --> BR[System 2<br/>Bedrock, Amazon Nova]
```


### Measured performance

| Setup | 3-look `/choose` | Single `/score` |
|---|---|---|
| **Cloud GPU** (`ml.g6.xlarge` L4, `us-east-1`) | **0.5 s** model / **1.9–2.4 s** browser | **257–267 ms** server / **1.5 s** RTT |
| **Laptop GPU** (MacBook Air M4, Apple MPS) | **6.3–8.3 s** model | **4.1–4.5 s** |
| **CPU only** (4 threads) | **13–16 s** | **2.6–4.6 s** |

These numbers come from the sibling project, which runs the same decider; the stylist on Bedrock is not timed yet. Scale-to-zero timings on SageMaker: `make sleep` → `cold` in **20 s**; `make warm` → `live` in **3m 14s** from 0 copies (**~6–8 min** from 0 instances). Full benchmark logs and measurements live in [`docs/unknowns.md`](docs/unknowns.md).

---

## Repository layout

[`docs/contract.md`](docs/contract.md) is the API & UX spec every component builds against.

| Path | Role |
|---|---|
| `decider/` | Strands Decider E2B v2 server (`/ping`, `/invocations`) answering `/score`, `/choose`, and `/facts`. `questions.py` holds the questions and 0–100 calibration |
| `frontdoor/` | AWS Lambda handler: demo-key & admin-key auth, `/score`, `/choose`, `/facts`, `/status`, `/warm`, `/sleep`. `local.py` runs it on port 9000 and serves `web/` |
| `stylist/` | Strands agent in a Lambda, on Bedrock (Nova 2 Lite with fallback to Nova Micro and a deterministic numbers fallback at 20 s) |
| `web/` | Neobrutalist single-page app with two modes: **Escolher o look** (`#look`) and **Termômetro** (`#termometro`) |
| `infra/` | Terraform: S3 + CloudFront, two Lambda function URLs, SageMaker scale-to-zero, ECR, optional CodeBuild |
| `infra/bootstrap/` | One-time Terraform setup for keyless GitHub Actions deploys (S3 state bucket, AWS OIDC role) |
| `dev/` | Local runner (`run.sh`), Docker Compose, Playwright e2e tests (`e2e.js`), and stage rehearsal script (`rehearse.js`) |
| `bench/` | Evaluation scripts (`outfit_eval.py`, `choice_eval.py`) for scoring labelled sets and your own looks |
| `docs/` | Spec ([`contract.md`](docs/contract.md)), deploy guide ([`deploy.md`](docs/deploy.md)), CI/CD setup ([`ci.md`](docs/ci.md)), and measurements ([`unknowns.md`](docs/unknowns.md)) |

---

## Run locally

Python 3.12+ without Docker:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

dev/run.sh                                   # mock decider + mock stylist
DECIDER_MOCK=0 dev/run.sh                    # real Decider E2B (~10 GB download once; CUDA → MPS → CPU)
STYLIST_MOCK=0 AWS_PROFILE=... AWS_REGION=us-east-1 dev/run.sh  # real stylist on Bedrock
```

With Docker:

```bash
docker compose -f dev/docker-compose.yml up --build
DECIDER_MOCK=0 docker compose -f dev/docker-compose.yml up --build
```

Open **http://localhost:9000**. The page starts on **Escolher o look** (`#look`); switch to **Termômetro** (`#termometro`) for the live meter. Browsers require `localhost` or HTTPS for webcam access. Local keys: demo key `dev`, presenter key `dev-admin`.

---

## Rehearse & test

```bash
# Unit tests (decider, frontdoor, questions, stylist)
pytest

# End-to-end browser test (with dev/run.sh running in mock mode)
NODE_PATH=$(npm root -g) node dev/e2e.js

# Stage rehearsal against the real model (local or deployed)
NODE_PATH=$(npm root -g) node dev/rehearse.js
BASE=https://<your distribution>.cloudfront.net NODE_PATH=$(npm root -g) node dev/rehearse.js
LOOKS=a.jpg,b.jpg,c.jpg NODE_PATH=$(npm root -g) node dev/rehearse.js
```

To benchmark your own webcam photos locally before deploying, name them `lounge_1.jpg`, `plain_1.jpg`, `styled_1.jpg`, etc., and run:

```bash
python bench/outfit_eval.py decider --dir /path/to/photos
```

---

## Cloud deploy & CI/CD

See [`docs/deploy.md`](docs/deploy.md) for prerequisites and [`docs/ci.md`](docs/ci.md) for GitHub Actions setup.

```bash
make up       # build/check images, apply Terraform, upload the page
make warm     # wake the SageMaker GPU + the stylist (~6–8 min from 0 instances)
make status   # check whether the decider is cold, warming, or live
make sleep    # scale the GPU back to 0 copies (~20 s to report cold)
make down     # tear down all cloud resources
```

- **Pull requests** run `pytest`, `dev/lambda_check.py`, `dev/e2e.js`, `terraform validate`, and an offline plan in GitHub Actions (`.github/workflows/ci.yml`).
- **Merges to `main`** deploy through a keyless AWS OIDC role and run `make sleep` at the end (`.github/workflows/deploy.yml`). You can also trigger `warm`, `sleep`, `status`, or `down` from **Actions → deploy → Run workflow**.
