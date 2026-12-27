output "frontdoor_url" {
  value = trimsuffix(aws_lambda_function_url.frontdoor.function_url, "/")
}

output "stylist_url" {
  value = trimsuffix(aws_lambda_function_url.stylist.function_url, "/")
}

output "web_url" {
  value = "https://${aws_cloudfront_distribution.web.domain_name}"
}

output "web_bucket" {
  value = aws_s3_bucket.web.bucket
}

output "demo_key" {
  value     = local.demo_key
  sensitive = true
}

output "admin_key" {
  value     = local.admin_key
  sensitive = true
}

output "ecr_repo_url" {
  value = aws_ecr_repository.decider.repository_url
}

output "endpoint_name" {
  value = one(aws_sagemaker_endpoint.decider[*].name)
}

output "inference_component_name" {
  value = one(aws_sagemaker_inference_component.decider[*].name)
}
