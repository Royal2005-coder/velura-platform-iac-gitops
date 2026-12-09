output "vpc_id" {
  value = module.vpc.vpc_id
}

output "s3_gateway_endpoint_id" {
  value = module.vpc.s3_gateway_endpoint_id
}

output "kms_key_arn" {
  value = module.kms.key_arn
}

output "databricks_cross_account_role_arn" {
  value = module.iam.databricks_role_arn
}

output "lakehouse_buckets" {
  value = module.s3.bucket_names
}
