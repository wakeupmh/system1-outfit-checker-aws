# CI and deploys

Two GitHub Actions workflows:

| Workflow | Runs on | Does |
|---|---|---|
| `ci` | every pull request, and pushes to `main` | `pytest`, both Lambdas in the Lambda runtime, the browser e2e check with mock models, `terraform validate`, the offline plan, and a check of `infra/bootstrap` |
| `deploy` | merges to `main` (ignoring `docs/**`, `**.md`, `bench/**`, `tests/**`), or by hand | `make up`, then `make sleep` so the GPU does not bill idle. By hand it also runs `warm`, `sleep`, `status` or `down` |

`ci` needs no settings. `deploy` needs the setup below once.

## Where the credentials go

Nowhere: GitHub stores no secret at all. AWS trusts GitHub's own identity token for one repository and one GitHub
environment (`production`), and the job assumes the role `mozao-github-deploy` for a session of up to 2 hours. The
stylist calls Bedrock through its Lambda role, so there is no model key either.

Set these as variables on the `production` environment (Settings > Environments > production) or on the repository
(Settings > Secrets and variables > Actions > Variables):

| Name | Value |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | From the bootstrap output |
| `AWS_REGION` | From the bootstrap output, for example `us-east-1` |
| `TF_STATE_BUCKET` | From the bootstrap output |
| `DEPLOY_ENABLED` | `true`, on the repository and not the environment. Until then a merge skips the deploy job |
| `TF_STATE_REGION` | Optional. Default `AWS_REGION` |
| `INSTANCE_TYPE` | Optional. Default `ml.g5.xlarge` |
| `LAMBDA_CONCURRENCY` | Optional. Default `-1` |
| `KEEP_WARM` | Optional. `true` skips the `make sleep` after a deploy |

Using the `production` environment lets you add required reviewers, so a merge waits for approval before it spends
money.

## One-time setup

Run this once from a laptop that is logged in to AWS as an admin:

```bash
cp infra/bootstrap/terraform.tfvars.example infra/bootstrap/terraform.tfvars   # github_repo
terraform -chdir=infra/bootstrap init
terraform -chdir=infra/bootstrap apply
terraform -chdir=infra/bootstrap output github_variables
```

It creates:

- An S3 bucket for Terraform state, versioned, encrypted and private. Laptops and CI share it.
- The GitHub OIDC provider in AWS. An account can hold only one, so set `create_github_oidc_provider = false` if it is
  there already. It is if the AWS and Google version of this app was set up in the same account.
- The role `mozao-github-deploy`, which only this repository's `production` environment can assume. Its IAM rights only
  reach roles named `mozao-*`, and its S3 rights the state bucket and `mozao-web-*`. If GitHub immutable OIDC subjects
  are enabled, set `github_sub_prefix` (for example `repo:owner@id/name@id`).

Then create the `production` environment in GitHub, copy the outputs into it, and set `DEPLOY_ENABLED` last. The
bootstrap state stays in `infra/bootstrap/` on your laptop; keep it, since
`terraform -chdir=infra/bootstrap destroy` needs it.

The account still needs the GPU quota. See `docs/deploy.md`.

## Sharing state with your laptop

CI keeps state in the bucket. To run `make` targets against the same deployment from a laptop, set the bucket first;
`make init` then writes `infra/backend_override.tf` (gitignored) pointing at S3:

```bash
export TF_STATE_BUCKET=<from the bootstrap output> TF_STATE_REGION=us-east-1
make init
make status
```

Without `TF_STATE_BUCKET`, `make` keeps state in a local file. Do not mix the two for one deployment: a laptop with
local state cannot see what CI created.

## Running deploy by hand

Actions > deploy > Run workflow, then pick:

- `warm` before a talk, then `status` until it says `live`.
- `sleep` after.
- `down` with confirm `destroy` to delete everything. The state bucket and the bootstrap resources stay.

## Verification status

The workflow, the OIDC sign-in and the shared state work this way in the AWS and Google version of this app. In this
repository `deploy` and `infra/bootstrap` have not run yet: `terraform validate` passes, and whether the role's S3 and
CloudFront rights are enough is still to be seen on the first deploy.
