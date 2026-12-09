locals {
  common_tags = {
    Project     = "velura-banking-mlops"
    Environment = var.env
    ManagedBy   = "terraform"
    Compliance  = "SR11-7_BCBS239"
  }
}

module "kms" {
  source                 = "./modules/kms"
  env                    = var.env
  enable_emulator_compat = var.enable_emulator_compat
  tags                   = local.common_tags
}

module "vpc" {
  source                 = "./modules/vpc"
  env                    = var.env
  aws_region             = var.aws_region
  vpc_cidr               = var.vpc_cidr
  private_subnet_cidrs   = var.private_subnet_cidrs
  public_subnet_cidrs    = var.public_subnet_cidrs
  availability_zones     = var.availability_zones
  enable_nat_gateway     = var.enable_nat_gateway
  single_nat_gateway     = var.single_nat_gateway
  enable_emulator_compat = var.enable_emulator_compat
  tags                   = local.common_tags
}

module "s3" {
  source                 = "./modules/s3"
  env                    = var.env
  kms_key_arn            = module.kms.key_arn
  enable_emulator_compat = var.enable_emulator_compat
  tags                   = local.common_tags
}

module "iam" {
  source                 = "./modules/iam"
  env                    = var.env
  databricks_account_id  = var.databricks_account_id
  databricks_external_id = var.databricks_external_id
  kms_key_arn            = module.kms.key_arn
  bucket_arns            = module.s3.bucket_arns
  enable_emulator_compat = var.enable_emulator_compat
  tags                   = local.common_tags
}
