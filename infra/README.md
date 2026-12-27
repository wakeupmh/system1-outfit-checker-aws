# `infra/` — Scale-to-Zero Terraform, All on AWS

**In one sentence:** Declarative Terraform for one AWS account: the page on S3 + CloudFront, two Lambdas behind function URLs, the GPU decider on SageMaker and the stylist's models on Bedrock, with keyless CI/CD bootstrap in `infra/bootstrap/`.

## The Core Idea: Pay for the GPU Only While Someone Is Watching

An `ml.g5.xlarge` (NVIDIA A10G, 24 GB VRAM) costs ~$1.41/h while warm. Everything else here costs nothing or next to nothing without traffic, so the stack is built around the GPU sitting at **0 instances** between rehearsals and the talk:

- **SageMaker Managed Instance Scaling (`0 ↔ 1`)** with one inference component the front door sets to 1 or 0 copies.
- **A safety net:** a CloudWatch alarm sets it to 0 after 60 minutes with no requests, for when `make sleep` is forgotten.
- **Keyless GitHub Actions (`infra/bootstrap/`):** an S3 state bucket and an OIDC role (`mozao-github-deploy`), with **zero secrets** stored in GitHub.

## File Map

- `web.tf` — Private S3 bucket, CloudFront distribution with origin access control, and the bucket policy that lets only that distribution read.
- `frontdoor.tf` — Zips `frontdoor/` into a Python 3.13 ARM64 Lambda with a function URL and CORS.
- `stylist.tf` — The same for the stylist, plus the IAM policy for its Bedrock models. `package-stylist.sh` fetches the dependencies it zips.
- `decider.tf` — ECR repo, SageMaker role, endpoint, inference component, idle alarm, and the optional CodeBuild project (`decider-buildspec.yml`).
- `locals.tf`, `variables.tf`, `outputs.tf`, `providers.tf`, `versions.tf` — Keys (`random_password`), settings and provider pins (`terraform >= 1.10` for S3 `use_lockfile`).
- `plan-offline.sh` — Runs `terraform plan` in CI with no AWS credentials.
- `bootstrap/` — One-time admin Terraform for S3 state + AWS OIDC (see `docs/ci.md`).

## Gotchas

- **SageMaker `decider_memory_mb = 128` (C17):** `min_memory_required_in_mb` is a placement reservation, not a container memory cap. On `ml.g6.xlarge`, `8192`, `4096`, and `1024` MB were all refused at placement.
- **Bedrock needs two ARNs per model (B1):** calling an inference profile takes `bedrock:InvokeModel` on the profile and on the foundation model in every region the profile routes to.
- **Function URL permissions (C8):** Lambda adds the public `InvokeFunctionUrl` statement itself; Terraform adds only `InvokeFunction`.
- **Lambda concurrency limit 10 (C15):** accounts with that limit reject any reservation, hence `lambda_concurrency = -1`. The two Lambdas then share the 10.
- **S3 state safety:** `make init` fails closed if `infra/backend_override.tf` exists and `TF_STATE_BUCKET` is unset, so a laptop cannot fall back to stale local state.
- **GitHub immutable OIDC subjects:** `infra/bootstrap/main.tf` supports `github_sub_prefix` for accounts with `use_immutable_subject: true`.

## Try It Yourself

```bash
# Offline validation (no AWS credentials required)
make validate
make plan-offline

# The live stack
make status
make warm
make sleep
```
