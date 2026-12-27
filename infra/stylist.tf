# make package fills this directory: app.py and its dependencies, for Lambda's arm64 (infra/package-stylist.sh).
data "archive_file" "stylist" {
  type        = "zip"
  source_dir  = "${path.module}/.build/stylist"
  output_path = "${path.module}/.build/stylist.zip"
}

resource "aws_iam_role" "stylist" {
  name               = "${var.name}-stylist"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "stylist_logs" {
  role       = aws_iam_role.stylist.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

locals {
  stylist_models = distinct(concat([var.stylist_model], var.stylist_fallback_models))
}

# An inference profile needs both halves: the profile, and the model behind it in every region the profile may
# route to. The model's own id is the profile's without its geography.
data "aws_iam_policy_document" "stylist" {
  statement {
    actions = ["bedrock:InvokeModel"]
    resources = flatten([for id in local.stylist_models : [
      "arn:aws:bedrock:*:*:inference-profile/${id}",
      "arn:aws:bedrock:*::foundation-model/${replace(id, "/^(us|eu|jp|apac|global)\\./", "")}",
    ]])
  }
}

resource "aws_iam_role_policy" "stylist" {
  role   = aws_iam_role.stylist.id
  policy = data.aws_iam_policy_document.stylist.json
}

resource "aws_cloudwatch_log_group" "stylist" {
  name              = "/aws/lambda/${var.name}-stylist"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "stylist" {
  function_name    = "${var.name}-stylist"
  role             = aws_iam_role.stylist.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "stylist.app.handler"
  filename         = data.archive_file.stylist.output_path
  source_code_hash = data.archive_file.stylist.output_base64sha256
  # One full vCPU. The work is waiting for Bedrock, but the imports at a cold start are all CPU.
  memory_size                    = 1769
  timeout                        = 30
  reserved_concurrent_executions = var.lambda_concurrency

  environment {
    variables = {
      DEMO_KEY                = local.demo_key
      STYLIST_MODEL           = var.stylist_model
      STYLIST_FALLBACK_MODELS = join(",", var.stylist_fallback_models)
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.stylist,
    aws_iam_role_policy_attachment.stylist_logs,
    aws_iam_role_policy.stylist,
  ]
}

resource "aws_lambda_function_url" "stylist" {
  function_name      = aws_lambda_function.stylist.function_name
  authorization_type = "NONE"

  cors {
    allow_origins = local.allowed_origins
    allow_methods = ["GET", "POST"]
    allow_headers = ["content-type", "x-demo-key"]
    max_age       = 300
  }
}

# Only the InvokeFunction half, as for the front door (docs/unknowns.md, C8).
resource "aws_lambda_permission" "stylist_invoke" {
  statement_id             = "FunctionURLInvokeAllowPublicAccess"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.stylist.function_name
  principal                = "*"
  invoked_via_function_url = true
}
