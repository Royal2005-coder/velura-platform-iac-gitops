variable "env" {
  description = "Deployment environment (dev, stg, prod, emulator)"
  type        = string
  validation {
    condition     = contains(["dev", "stg", "prod", "emulator"], var.env)
    error_message = "env must be one of dev, stg, prod, emulator."
  }
}

variable "aws_region" {
  description = "Target AWS region"
  type        = string
  default     = "ap-southeast-1"
}

variable "aws_endpoint_url" {
  description = "Optional AWS endpoint URL (e.g. https://127.0.0.1:9297 for aws-emulator)"
  type        = string
  default     = ""
}

variable "enable_emulator_compat" {
  description = "Bypass aws-emulator 501 stubs (ec2:CreateSubnet and kms:TagResource) when running against local aws-emulator"
  type        = bool
  default     = false
}

variable "vpc_cidr" {
  description = "CIDR block for Customer-Managed VPC"
  type        = string
  default     = "10.42.0.0/16"
}

variable "private_subnet_cidrs" {
  description = "Private subnet CIDRs for Databricks compute & Lakehouse"
  type        = list(string)
  default     = ["10.42.1.0/24", "10.42.2.0/24"]
}

variable "public_subnet_cidrs" {
  description = "Public subnet CIDRs for single NAT Gateway"
  type        = list(string)
  default     = ["10.42.101.0/24", "10.42.102.0/24"]
}

variable "availability_zones" {
  description = "Availability zones"
  type        = list(string)
  default     = ["ap-southeast-1a", "ap-southeast-1b"]
}

variable "enable_nat_gateway" {
  description = "Cost guardrail toggle for NAT Gateway (false in dev/emulator)"
  type        = bool
  default     = false
}

variable "single_nat_gateway" {
  description = "Cost guardrail: share a single NAT Gateway across private subnets when enabled"
  type        = bool
  default     = true
}

variable "databricks_account_id" {
  description = "Databricks Account ID for Cross-Account Unity Catalog IAM trust"
  type        = string
  default     = "414351767826"
}

variable "databricks_external_id" {
  description = "Databricks Unity Catalog External ID"
  type        = string
  default     = "velura-uc-external-id"
}
