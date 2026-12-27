# One-time setup for GitHub Actions deploys: a state bucket, and an AWS role GitHub can assume through
# OIDC. No long-lived keys.
# Run once with admin credentials; state stays local in this folder.

terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

variable "github_repo" {
  description = "owner/name of the repository whose main branch may deploy."
  type        = string
}

variable "github_sub_prefix" {
  description = "Optional OIDC sub prefix when GitHub immutable subjects are enabled (e.g. repo:owner@id/name@id). Defaults to repo:<github_repo>."
  type        = string
  default     = null
}

variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  description = "Must match var.name in infra/. Resource names and IAM scopes start with it."
  type        = string
  default     = "mozao"
}

variable "create_github_oidc_provider" {
  description = "false when the account already has token.actions.githubusercontent.com as an OIDC provider."
  type        = bool
  default     = true
}

provider "aws" {
  region = var.aws_region
}

data "aws_caller_identity" "me" {}

resource "random_id" "bucket" {
  byte_length = 4
}

resource "aws_s3_bucket" "state" {
  bucket = "${var.name}-tfstate-${random_id.bucket.hex}"
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_github_oidc_provider ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

locals {
  oidc_provider_arn = var.create_github_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : "arn:aws:iam::${data.aws_caller_identity.me.account_id}:oidc-provider/token.actions.githubusercontent.com"
  account           = data.aws_caller_identity.me.account_id
}

data "aws_iam_policy_document" "github_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${coalesce(var.github_sub_prefix, "repo:${var.github_repo}")}:environment:production"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name                 = "${var.name}-github-deploy"
  assume_role_policy   = data.aws_iam_policy_document.github_assume.json
  max_session_duration = 7200
}

data "aws_iam_policy_document" "github_deploy" {
  statement {
    sid       = "State"
    actions   = ["s3:ListBucket", "s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]
  }
  statement {
    sid = "Services"
    actions = [
      "ecr:*",
      "codebuild:*",
      "sagemaker:*",
      "lambda:*",
      "logs:*",
      "cloudwatch:*",
      "application-autoscaling:*",
      "cloudfront:*",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "WebBucket"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::${var.name}-web-*", "arn:aws:s3:::${var.name}-web-*/*"]
  }
  statement {
    sid = "OwnRoles"
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:GetRole", "iam:TagRole", "iam:UntagRole",
      "iam:UpdateAssumeRolePolicy", "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy",
      "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:AttachRolePolicy",
      "iam:DetachRolePolicy", "iam:ListInstanceProfilesForRole", "iam:PassRole",
    ]
    resources = ["arn:aws:iam::${local.account}:role/${var.name}-*"]
  }
  statement {
    sid       = "AutoscalingServiceRole"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["arn:aws:iam::${local.account}:role/aws-service-role/sagemaker.application-autoscaling.amazonaws.com/*"]
  }
}

resource "aws_iam_role_policy" "github_deploy" {
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.github_deploy.json
}

output "github_variables" {
  description = "Set these as repository variables (Settings > Secrets and variables > Actions > Variables)."
  value = {
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.github_deploy.arn
    AWS_REGION          = var.aws_region
    TF_STATE_BUCKET     = aws_s3_bucket.state.bucket
  }
}
