# One private network in two zones.
#   public   the way out: containers when there is no NAT gateway, otherwise the NAT gateway itself
#   private  load balancer, database, cache; containers when there is a NAT gateway
# Being in a public subnet does not make a container reachable. The rules at the bottom decide that.

data "aws_availability_zones" "up" {
  state = "available"
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

locals {
  cidr  = "10.20.0.0/16"
  zones = slice(data.aws_availability_zones.up.names, 0, 2)
}

resource "aws_vpc" "main" {
  cidr_block           = local.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_default_security_group" "unused" { # no rules, so nothing can rely on it by accident
  vpc_id = aws_vpc.main.id
}

resource "aws_subnet" "public" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = cidrsubnet(local.cidr, 4, count.index)
  availability_zone = local.zones[count.index]
  tags              = { Name = "${var.name}-public-${count.index}" }
}

resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = cidrsubnet(local.cidr, 4, count.index + 4)
  availability_zone = local.zones[count.index]
  tags              = { Name = "${var.name}-private-${count.index}" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-public" }
}

resource "aws_route" "public_out" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.main.id
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.name}-private" }
}

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

resource "aws_eip" "nat" {
  count  = var.use_nat_gateway ? 1 : 0
  domain = "vpc"
}

resource "aws_nat_gateway" "main" {
  count         = var.use_nat_gateway ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public[0].id
  depends_on    = [aws_internet_gateway.main]
}

resource "aws_route" "private_out" {
  count                  = var.use_nat_gateway ? 1 : 0
  route_table_id         = aws_route_table.private.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.main[0].id
}

# ------------------------------------------------------------------ who may talk to whom
#
#   CloudFront -> load balancer -> console, api, guard
#   worker -> guard
#   api, guard, worker -> database        api, guard, worker -> cache
#
# Anything not in this list is refused. In particular the api has no way to reach the guard.

locals {
  ports = { load-balancer = 80, console = 3000, api = 8000, guard = 8000, worker = null, database = 5432, cache = 6379 }
  allowed = {
    console-from-load-balancer = { to = "console", from = "load-balancer" }
    api-from-load-balancer     = { to = "api", from = "load-balancer" }
    guard-from-load-balancer   = { to = "guard", from = "load-balancer" }
    guard-from-worker          = { to = "guard", from = "worker" }
    database-from-api          = { to = "database", from = "api" }
    database-from-guard        = { to = "database", from = "guard" }
    database-from-worker       = { to = "database", from = "worker" }
    cache-from-api             = { to = "cache", from = "api" }
    cache-from-guard           = { to = "cache", from = "guard" }
    cache-from-worker          = { to = "cache", from = "worker" }
  }
}

resource "aws_security_group" "this" {
  for_each    = local.ports
  name        = "${var.name}-${each.key}"
  description = "${var.name} ${each.key}"
  vpc_id      = aws_vpc.main.id
}

resource "aws_vpc_security_group_ingress_rule" "allowed" {
  for_each                     = local.allowed
  security_group_id            = aws_security_group.this[each.value.to].id
  referenced_security_group_id = aws_security_group.this[each.value.from].id
  description                  = each.key
  ip_protocol                  = "tcp"
  from_port                    = local.ports[each.value.to]
  to_port                      = local.ports[each.value.to]
}

resource "aws_vpc_security_group_egress_rule" "containers" { # AWS services, model providers, Razorpay, connected apps
  for_each          = toset(["console", "api", "guard", "worker"])
  security_group_id = aws_security_group.this[each.key].id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

resource "aws_vpc_security_group_egress_rule" "load_balancer" {
  security_group_id = aws_security_group.this["load-balancer"].id
  cidr_ipv4         = local.cidr
  ip_protocol       = "tcp"
  from_port         = 3000
  to_port           = 8000
}
