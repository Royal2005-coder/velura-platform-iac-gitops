variable "env" {
  type = string
}

variable "enable_emulator_compat" {
  type    = bool
  default = false
}

variable "tags" {
  type    = map(string)
  default = {}
}

# Gated tags on enable_emulator_compat because aws-emulator kms:TagResource returns HTTP 501 NotImplemented
resource "aws_kms_key" "lakehouse" {
  description             = "VELURA ${var.env} CMK for Lakehouse S3, Evidence Pack, and Barman WAL encryption"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  tags                    = var.enable_emulator_compat ? null : merge(var.tags, { Name = "velura-${var.env}-lakehouse-cmk" })
}

resource "aws_kms_alias" "lakehouse" {
  name          = "alias/velura-${var.env}-lakehouse"
  target_key_id = aws_kms_key.lakehouse.key_id
}

output "key_arn" {
  value = aws_kms_key.lakehouse.arn
}

output "key_id" {
  value = aws_kms_key.lakehouse.key_id
}
