variable "env" {
  type = string
}

variable "databricks_account_id" {
  type = string
}

variable "databricks_external_id" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "bucket_arns" {
  type = list(string)
}

variable "enable_emulator_compat" {
  type    = bool
  default = false
}

variable "tags" {
  type    = map(string)
  default = {}
}

data "aws_iam_policy_document" "databricks_assume_role" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.databricks_account_id}:root"]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [var.databricks_external_id]
    }
  }
}

resource "aws_iam_role" "databricks_uc" {
  name               = "velura-${var.env}-databricks-uc-role"
  assume_role_policy = data.aws_iam_policy_document.databricks_assume_role.json
  tags               = var.enable_emulator_compat ? null : var.tags
}

data "aws_iam_policy_document" "databricks_s3_kms" {
  statement {
    sid    = "LakehouseBucketAccess"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:ListBucket",
      "s3:GetBucketLocation",
    ]
    resources = concat(
      var.bucket_arns,
      [for arn in var.bucket_arns : "${arn}/*"]
    )
  }

  statement {
    sid    = "LakehouseKmsAccess"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
      "kms:Encrypt",
      "kms:GenerateDataKey",
      "kms:DescribeKey",
    ]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "databricks_uc" {
  name   = "velura-${var.env}-databricks-uc-s3-kms"
  role   = aws_iam_role.databricks_uc.id
  policy = data.aws_iam_policy_document.databricks_s3_kms.json
}

output "databricks_role_arn" {
  value = aws_iam_role.databricks_uc.arn
}
