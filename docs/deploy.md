# Deploy

`make up` builds and deploys the whole system to one AWS account. `make down` deletes all of it.
Terraform state is a local file by default, `infra/terraform.tfstate`; keep it, since `make down` needs it. With
`TF_STATE_BUCKET` set, state lives in S3 and is shared with the GitHub Actions deploy. `docs/ci.md` covers
deploying on merge to `main`.

| Part | Resource |
|---|---|
| Web page | Private S3 bucket behind a CloudFront distribution |
| Front door | Lambda with a public function URL |
| Decider | SageMaker endpoint on `ml.g5.xlarge`, one inference component that scales between 0 and 1 copies |
| Stylist | Lambda with a public function URL, calling Amazon Nova on Bedrock |

## Prerequisites

1. **AWS credentials** for an account that can create IAM roles, ECR, SageMaker, Lambda, S3, CloudFront and
   CloudWatch resources. `aws sts get-caller-identity` must work. If they live under a named profile, export
   `AWS_PROFILE=<name>` first: `aws`, `terraform` and the ECR login in the Makefile all read it.
2. **GPU quota.** New accounts often have 0. Check the SageMaker quota `ml.g5.xlarge for endpoint usage`
   in the region you deploy to, and request 1 if it is 0:

   ```bash
   aws service-quotas list-service-quotas --service-code sagemaker --region us-east-1 \
     --query "Quotas[?QuotaName=='ml.g5.xlarge for endpoint usage'].Value"
   ```

   With a quota of 1, this stack and the AWS and Google version of the app cannot both be warm on `ml.g5.xlarge` in
   one account. Put the other one to sleep first.
3. **Bedrock.** There is no key to create and no access form for Amazon's own models. Check that the account gets an
   answer from both:

   ```bash
   for m in us.amazon.nova-2-lite-v1:0 us.amazon.nova-micro-v1:0; do
     aws bedrock-runtime converse --region us-east-1 --model-id $m \
       --messages '[{"role":"user","content":[{"text":"Diga oi."}]}]' --query output.message.content
   done
   ```

4. **Docker**, or Podman behind a `docker` wrapper, for the decider image. It is built for `linux/amd64`, so on
   Apple Silicon the build runs under emulation and is slow, and it takes about 18 GB of disk. Or skip it:
   `make decider-image-cloud` builds the image on CodeBuild (`docs/unknowns.md`, C16). That needs
   `enable_cloud_builder = true`, and this repository to be public, because CodeBuild clones it without a credential.
   The stylist needs no Docker: `pip` fetches Lambda's arm64 wheels on any machine.
5. **Terraform 1.10 or later**, the AWS CLI, Python 3 with `pip`, and `curl`.

## Configure

Every setting has a default. To change one, copy the example, which is gitignored under its new name:

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
```

| Variable | Default | Use |
|---|---|---|
| `name` | `mozao` | Prefix of every resource. The AWS and Google version uses `outfit`, so both fit in one account |
| `aws_region` | `us-east-1` | Where everything but CloudFront runs |
| `demo_key` | generated | Value of the `x-demo-key` header for the front door and the stylist. It ships inside `web/config.js`, so it only keeps out casual callers |
| `admin_key` | generated | Value of the `x-admin-key` header for `/warm` and `/sleep`. Never ships in the page. Read it with `terraform -chdir=infra output -raw admin_key` |
| `enable_gpu` | `true` | `false` skips SageMaker. The front door then calls `decider_url` |
| `instance_type` | `ml.g5.xlarge` | |
| `decider_memory_mb` | `128` | SageMaker placement reservation in MB, not a cap on the container. Keep it: larger values were refused (`docs/unknowns.md`, C17) |
| `stylist_model` | `us.amazon.nova-2-lite-v1:0` | Bedrock inference profile. The `us.` ones work from US and Canadian regions; elsewhere use that geography's, such as `eu.` |
| `stylist_fallback_models` | `["us.amazon.nova-micro-v1:0"]` | Asked in turn when the one before does not answer |
| `lambda_concurrency` | `-1` | Reserved concurrency for each Lambda. Set `4` or so to cap cost, unless the account's concurrency limit is 10, which rejects any reservation |
| `cloudfront_price_class` | `PriceClass_All` | Includes the edge locations in South America |
| `enable_cloud_builder` | `false` | Creates the CodeBuild project for `make decider-image-cloud` |
| `repo_url` | this repository | Public Git URL CodeBuild clones |

To build the decider on another base image, run `make up DECIDER_BASE=<image>`.

## Commands

| Command | Does |
|---|---|
| `make up` | Packages the stylist, creates the image registry, pushes the decider to ECR, applies everything, writes `web/config.js` and uploads the page. Safe to rerun: an unchanged image is not rebuilt |
| `make package` | Puts the stylist and its dependencies in `infra/.build/stylist`. `up`, `plan` and `down` run it themselves |
| `make decider-image-cloud` | Builds the decider image for the commit the tree is on, on CodeBuild, and pushes it to ECR under the tag `make up` looks for. `decider/` has to be committed and pushed |
| `make warm` | Sets the decider to one copy with the admin key, and wakes the stylist |
| `make status` | Prints `cold`, `warming` or `live` |
| `make sleep` | Sets the decider to zero copies. The GPU instance goes away |
| `make down` | Deletes every resource, the page's bucket and the image registry included. CloudFront takes some minutes to go |
| `make plan` | Shows what `make up` would change |
| `make plan-offline` | Plans the whole stack with no credentials, for checking the Terraform |
| `make fmt`, `make validate` | Format and validate the Terraform |

`make up` prints the page URL at the end. `terraform -chdir=infra output` shows the rest.

## Cold start

The decider scales to zero. At zero, SageMaker rejects every request and the front door answers
`503 {"state": "cold"}`. Only `POST /warm` with the admin key starts it: `make warm`, or the page's warm-up button,
which asks for the presenter key once per tab. Visitors only have the demo key, so they cannot start the GPU, and a
cold `/score` does not wake it.

SageMaker has to start a GPU instance, pull the image and download about 10 GB of weights from Hugging Face. On
`ml.g6.xlarge` that took 3 min 14 s with the instance still there (`docs/unknowns.md`, C3); allow 6 to 8 minutes from
nothing.

A CloudWatch alarm puts the copy to sleep after 60 minutes with no requests, as a safety net. `make sleep` is the way
to stop paying.

**Before a talk:** run `make warm` 20 minutes ahead and `make status` until it says `live`. Run `make sleep` after.

The stylist is a Lambda and goes idle too. `make warm` calls its `/health`, and so does the page each time DECIDIR is
pressed, so its cold start happens while the decider works and not inside the 25 s the page waits for "Por quê?".

`make up` creates the endpoint with one live instance, so the GPU bills from the end of `make up` until `make sleep`.

## Costs

| Item | Cost |
|---|---|
| `ml.g5.xlarge` while a copy runs | $1.408 an hour in `us-east-1` (`docs/unknowns.md`, C5) |
| GPU at zero copies | nothing |
| Bedrock, one stylist reply of about 500 tokens in and 100 out | about $0.0004 on Nova 2 Lite, at $0.33 a million tokens in and $2.75 out (`docs/unknowns.md`, B3) |
| Lambda, S3, CloudFront | next to nothing at demo traffic, not measured |

What still bills at idle: ECR storage for the decider image (4.52 GB compressed, last 3 tags kept, about $0.10 per
GB-month) and CloudWatch log storage, kept 7 days. `make down` removes both.

The two function URLs are public, and the demo key is in the page's source. Someone who reads it can call the stylist
on your Bedrock bill. For a page that stays up, set `lambda_concurrency` and an AWS budget alert.

## First-run checklist

Nothing in this repository has been deployed yet. The SageMaker half is the same as in the AWS and Google version,
which ran in production; the rest is new. Record each result in `docs/unknowns.md`.

- [ ] **B2 Bedrock.** Both models answer the commands under Prerequisites.
- [ ] **B4 The stylist's voice.** `STYLIST_MOCK=0 dev/run.sh` with AWS credentials, and read a few replies: good
      Portuguese, 2 to 4 sentences, looks called by their letters, nothing about anyone's body.
- [ ] **B5 Page.** The CloudFront URL loads, the webcam starts, and the browser console shows no CORS error.
- [ ] **B6 Stylist latency.** Time "Por quê?" from cold and warm.
- [ ] **B7 The decider on `ml.g5.xlarge`.** `make warm`, then `BASE=<page URL> node dev/rehearse.js` says `REHEARSAL OK`.
- [ ] `make sleep`, and `make status` says `cold`.

When something fails:

| Symptom | Likely cause | Fix |
|---|---|---|
| Endpoint stuck creating, or a capacity or quota error | GPU quota is 0 or in use, or the region is out of that GPU | Quota request; sleep the other stack; try `instance_type = "ml.g6.xlarge"` |
| Inference component fails placement | `decider_memory_mb` above 128 | Leave it at 128 (C17) |
| Every "Por quê?" shows the numbers in italics | Bedrock refuses both models | `aws logs tail /aws/lambda/mozao-stylist` names the error. `AccessDeniedException` is the role or the account; `ValidationException` is usually a model id that is not an inference profile |
| Terraform refuses `reserved_concurrent_executions` | The account's Lambda concurrency limit is 10 | `lambda_concurrency = -1` (C15) |
| The page says 403 `AccessDenied` in XML | The page was not uploaded, or the path does not exist | `make web` |
