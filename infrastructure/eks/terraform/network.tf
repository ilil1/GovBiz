locals {
  # Stable subnet indexes. Both EBS-backed pools stay in the same data zone.
  zones     = { ap-southeast-2a = 0, ap-southeast-2c = 1 }
  data_zone = "ap-southeast-2a"
}

resource "aws_vpc" "govbiz" {
  cidr_block           = "10.80.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(local.tags, { Name = local.cluster })
}

resource "aws_internet_gateway" "public" {
  vpc_id = aws_vpc.govbiz.id
  tags   = local.tags
}

resource "aws_subnet" "public" {
  for_each                = local.zones
  vpc_id                  = aws_vpc.govbiz.id
  availability_zone       = each.key
  cidr_block              = cidrsubnet(aws_vpc.govbiz.cidr_block, 3, each.value)
  map_public_ip_on_launch = true
  tags                    = merge(local.tags, { Name = "govbiz-public-${each.key}", "kubernetes.io/role/elb" = "1" })
}

resource "aws_subnet" "private" {
  for_each                = local.zones
  vpc_id                  = aws_vpc.govbiz.id
  availability_zone       = each.key
  cidr_block              = cidrsubnet(aws_vpc.govbiz.cidr_block, 3, 2 + each.value)
  map_public_ip_on_launch = false
  tags                    = merge(local.tags, { Name = "govbiz-private-${each.key}", "kubernetes.io/role/internal-elb" = "1" })
}

resource "aws_eip" "nat" {
  domain = "vpc"
  tags   = local.tags
}

resource "aws_nat_gateway" "shared" {
  allocation_id     = aws_eip.nat.id
  subnet_id         = aws_subnet.public[local.data_zone].id
  connectivity_type = "public"
  tags              = local.tags
  depends_on        = [aws_internet_gateway.public]
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.govbiz.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.public.id
  }
  tags = local.tags
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.govbiz.id
  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.shared.id
  }
  tags = local.tags
}

resource "aws_route_table_association" "public" {
  for_each       = aws_subnet.public
  route_table_id = aws_route_table.public.id
  subnet_id      = each.value.id
}

resource "aws_route_table_association" "private" {
  for_each       = aws_subnet.private
  route_table_id = aws_route_table.private.id
  subnet_id      = each.value.id
}
