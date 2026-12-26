# The way in: CloudFront -> load balancer -> services.
#
# CloudFront is here for one reason: HTTPS without owning a domain. Browsers refuse the sign-in code on
# plain http, and only CloudFront gives a free https address. The load balancer has no public address;
# CloudFront reaches it through a private connection. A firewall (WAF) and a real domain come later.

resource "aws_lb" "main" {
  name                       = var.name
  internal                   = true
  security_groups            = [aws_security_group.this["load-balancer"].id]
  subnets                    = aws_subnet.private[*].id
  drop_invalid_header_fields = true
  idle_timeout               = 120
}

resource "aws_lb_target_group" "this" {
  for_each             = { for k, s in { console = local.routing.console, api = local.routing.api, guard = local.routing.guard } : k => s }
  name                 = "${var.name}-${each.key}"
  port                 = each.value.port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 30
  health_check {
    path                = each.value.health
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

locals {
  # /internal/* is on nobody's list, so the guard's private half cannot be reached from outside at all.
  routing = {
    console = { port = 3000, health = "/healthz", paths = null }
    api     = { port = 8000, health = "/readyz", paths = ["/v1/*", "/mcp", "/mcp/*"] }
    guard   = { port = 8000, health = "/readyz", paths = ["/guard/*"] }
  }
}

resource "aws_lb_listener" "main" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.this["console"].arn
  }
}

resource "aws_lb_listener_rule" "this" {
  for_each     = { for k, r in local.routing : k => r if r.paths != null }
  listener_arn = aws_lb_listener.main.arn
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.this[each.key].arn
  }
  condition {
    path_pattern {
      values = each.value.paths
    }
  }
}

# ------------------------------------------------------------------ CloudFront
resource "aws_cloudfront_vpc_origin" "main" {
  vpc_origin_endpoint_config {
    name                   = var.name
    arn                    = aws_lb.main.arn
    http_port              = 80
    https_port             = 443
    origin_protocol_policy = "http-only" # this hop stays inside AWS's private network
    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }
  depends_on = [aws_internet_gateway.main]
}

data "aws_security_group" "cloudfront" { # made by CloudFront in our network, for our distributions only
  filter {
    name   = "group-name"
    values = ["CloudFront-VPCOrigins-Service-SG"]
  }
  filter {
    name   = "vpc-id"
    values = [aws_vpc.main.id]
  }
  depends_on = [aws_cloudfront_vpc_origin.main]
}

resource "aws_vpc_security_group_ingress_rule" "from_cloudfront" {
  security_group_id            = aws_security_group.this["load-balancer"].id
  referenced_security_group_id = data.aws_security_group.cloudfront.id
  description                  = "CloudFront"
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
}

data "aws_cloudfront_cache_policy" "this" {
  for_each = { nothing = "Managed-CachingDisabled", files = "Managed-CachingOptimized" }
  name     = each.value
}

data "aws_cloudfront_origin_request_policy" "everything" {
  name = "Managed-AllViewer"
}

resource "aws_cloudfront_distribution" "main" {
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  comment         = var.name
  price_class     = "PriceClass_200" # includes India

  origin {
    origin_id   = "load-balancer"
    domain_name = aws_lb.main.dns_name
    vpc_origin_config {
      vpc_origin_id = aws_cloudfront_vpc_origin.main.id
    }
  }

  default_cache_behavior {
    target_origin_id         = "load-balancer"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.this["nothing"].id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.everything.id
    compress                 = true
  }

  ordered_cache_behavior { # scripts and styles; their names change with every build
    path_pattern           = "/_next/static/*"
    target_origin_id       = "load-balancer"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.this["files"].id
    compress               = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }
  viewer_certificate {
    cloudfront_default_certificate = true
  }
}
