provider "aws" {
  region                      = var.aws_region
  s3_use_path_style           = var.enable_emulator_compat
  skip_credentials_validation = var.enable_emulator_compat
  skip_metadata_api_check     = var.enable_emulator_compat
  skip_requesting_account_id  = var.enable_emulator_compat

  dynamic "endpoints" {
    for_each = var.aws_endpoint_url != "" ? [1] : []
    content {
      ec2 = var.aws_endpoint_url
      iam = var.aws_endpoint_url
      kms = var.aws_endpoint_url
      s3  = var.aws_endpoint_url
      sts = var.aws_endpoint_url
    }
  }
}
