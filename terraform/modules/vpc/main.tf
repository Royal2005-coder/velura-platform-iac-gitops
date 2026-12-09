variable "env" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "private_subnet_cidrs" {
  type = list(string)
}

variable "public_subnet_cidrs" {
  type = list(string)
}

variable "availability_zones" {
  type = list(string)
}

variable "enable_nat_gateway" {
  type    = bool
  default = false
}

variable "single_nat_gateway" {
  type    = bool
  default = true
}

variable "enable_emulator_compat" {
  type    = bool
  default = false
}

variable "tags" {
  type    = map(string)
  default = {}
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = var.enable_emulator_compat ? null : merge(var.tags, {
    Name = "velura-${var.env}-vpc"
  })
}

# Gated on !enable_emulator_compat because aws-emulator ec2:CreateSubnet returns HTTP 501 NotImplemented
resource "aws_subnet" "private" {
  count             = var.enable_emulator_compat ? 0 : length(var.private_subnet_cidrs)
  vpc_id            = aws_vpc.this.id
  cidr_block        = var.private_subnet_cidrs[count.index]
  availability_zone = var.availability_zones[count.index % length(var.availability_zones)]

  tags = merge(var.tags, {
    Name = "velura-${var.env}-private-${count.index}"
    Tier = "private"
  })
}

resource "aws_subnet" "public" {
  count                   = var.enable_emulator_compat ? 0 : length(var.public_subnet_cidrs)
  vpc_id                  = aws_vpc.this.id
  cidr_block              = var.public_subnet_cidrs[count.index]
  availability_zone       = var.availability_zones[count.index % length(var.availability_zones)]
  map_public_ip_on_launch = false

  tags = merge(var.tags, {
    Name = "velura-${var.env}-public-${count.index}"
    Tier = "public"
  })
}

resource "aws_internet_gateway" "this" {
  count  = (!var.enable_emulator_compat && var.enable_nat_gateway) ? 1 : 0
  vpc_id = aws_vpc.this.id
  tags = merge(var.tags, {
    Name = "velura-${var.env}-igw"
  })
}

resource "aws_eip" "nat" {
  count  = (!var.enable_emulator_compat && var.enable_nat_gateway) ? (var.single_nat_gateway ? 1 : length(var.public_subnet_cidrs)) : 0
  domain = "vpc"
  tags = merge(var.tags, {
    Name = "velura-${var.env}-nat-eip-${count.index}"
  })
}

resource "aws_nat_gateway" "this" {
  count         = (!var.enable_emulator_compat && var.enable_nat_gateway) ? (var.single_nat_gateway ? 1 : length(var.public_subnet_cidrs)) : 0
  allocation_id = aws_eip.nat[count.index].id
  subnet_id     = aws_subnet.public[count.index].id
  tags = merge(var.tags, {
    Name = "velura-${var.env}-nat-${count.index}"
  })
  depends_on = [aws_internet_gateway.this]
}

resource "aws_route_table" "private" {
  count  = var.enable_emulator_compat ? 1 : length(var.private_subnet_cidrs)
  vpc_id = aws_vpc.this.id

  tags = var.enable_emulator_compat ? null : merge(var.tags, {
    Name = "velura-${var.env}-private-rt-${count.index}"
  })
}

resource "aws_route" "private_nat" {
  count                  = (!var.enable_emulator_compat && var.enable_nat_gateway) ? length(var.private_subnet_cidrs) : 0
  route_table_id         = aws_route_table.private[count.index].id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.this[var.single_nat_gateway ? 0 : count.index].id
}

resource "aws_route_table_association" "private" {
  count          = var.enable_emulator_compat ? 0 : length(var.private_subnet_cidrs)
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private[count.index].id
}

# Cost guardrail: S3 Gateway Endpoint attached to all private route tables (zero NAT S3 data charges)
resource "aws_vpc_endpoint" "s3_gateway" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = aws_route_table.private[*].id

  tags = var.enable_emulator_compat ? null : merge(var.tags, {
    Name = "velura-${var.env}-s3-gateway-endpoint"
  })
}

output "vpc_id" {
  value = aws_vpc.this.id
}

output "s3_gateway_endpoint_id" {
  value = aws_vpc_endpoint.s3_gateway.id
}

output "private_route_table_ids" {
  value = aws_route_table.private[*].id
}
