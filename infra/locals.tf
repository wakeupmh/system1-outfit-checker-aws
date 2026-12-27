resource "random_password" "demo_key" {
  length  = 24
  special = false
}

resource "random_password" "admin_key" {
  length  = 32
  special = false
}

resource "random_id" "site" {
  byte_length = 4
}

locals {
  demo_key        = coalesce(var.demo_key, random_password.demo_key.result)
  admin_key       = coalesce(var.admin_key, random_password.admin_key.result)
  allowed_origins = ["https://${aws_cloudfront_distribution.web.domain_name}"]
}
