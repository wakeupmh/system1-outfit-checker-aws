variable "name" {
  description = "Prefix for every resource name. Not outfit, the prefix of the AWS and Google version of this app, so both fit in one account."
  type        = string
  default     = "mozao"
}

variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "demo_key" {
  description = "Value of the x-demo-key header for the front door and the stylist. It ships in the page. Generated when null."
  type        = string
  default     = null
  sensitive   = true
}

variable "admin_key" {
  description = "Value of the x-admin-key header for /warm and /sleep. Never ships in the page. Generated when null."
  type        = string
  default     = null
  sensitive   = true
}

variable "enable_gpu" {
  description = "Create the SageMaker endpoint. false brings up everything else."
  type        = bool
  default     = true
}

variable "decider_url" {
  description = "Decider base URL the front door calls when enable_gpu is false."
  type        = string
  default     = ""
}

variable "decider_image_tag" {
  description = "Tag of the decider image in the ECR repo. make up sets it."
  type        = string
  default     = "latest"
}

variable "decider_model" {
  type    = string
  default = "StrandsAgents/strands-decider-E2B-gemma4-v2-2611"
}

variable "instance_type" {
  type    = string
  default = "ml.g5.xlarge"
}

variable "decider_memory_mb" {
  description = "Memory SageMaker reserves for one decider copy when it places it. A reservation, not a cap on the container: the pool it comes from is far smaller than the instance, and a 16 GiB one refused 4096 (docs/unknowns.md, C17)."
  type        = number
  default     = 128
}

variable "lambda_concurrency" {
  description = "Reserved concurrency for each of the two Lambdas, to cap what a flood of requests can cost. -1 is no reservation, the only value an account whose concurrency limit is 10 accepts (docs/unknowns.md, C15)."
  type        = number
  default     = -1
}

variable "stylist_model" {
  description = "Bedrock model the stylist asks, by inference profile id. Nova 2 Lite can only be called through one. Outside the US and Canada use another geography's, such as eu.amazon.nova-2-lite-v1:0."
  type        = string
  default     = "us.amazon.nova-2-lite-v1:0"
}

variable "stylist_fallback_models" {
  description = "Asked in turn when the model before gives no advice within its share of the stylist's time limit."
  type        = list(string)
  default     = ["us.amazon.nova-micro-v1:0"]
}

variable "cloudfront_price_class" {
  description = "Where CloudFront serves the page from. PriceClass_All includes South America; the cheaper PriceClass_100 does not."
  type        = string
  default     = "PriceClass_All"
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "enable_cloud_builder" {
  description = "Create the CodeBuild project and IAM role for make decider-image-cloud."
  type        = bool
  default     = false
}

variable "repo_url" {
  description = "Where CodeBuild fetches the commit for make decider-image-cloud. It has to be public: CodeBuild gets no credential."
  type        = string
  default     = "https://github.com/wakeupmh/system1-outfit-checker-aws.git"
}
