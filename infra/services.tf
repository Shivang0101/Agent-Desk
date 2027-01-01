# The four services and three one-off tasks. Each gets its own role, its own secrets, and nothing else.

resource "aws_ecr_repository" "this" {
  for_each             = toset(["backend", "console"])
  name                 = "${var.name}/${each.key}"
  image_tag_mutability = "IMMUTABLE" # a tag always means the same image
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name
  policy = jsonencode({ rules = [{
    rulePriority = 1, description = "Keep the last 20 images", action = { type = "expire" },
    selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 20 }
  }] })
}

resource "aws_ecs_cluster" "main" {
  name = var.name
}

resource "aws_service_discovery_private_dns_namespace" "main" { # how the worker finds the guard
  name = "${var.name}.internal"
  vpc  = aws_vpc.main.id
}

locals {
  address = "https://${aws_cloudfront_distribution.main.domain_name}"
  login   = "https://${aws_cognito_user_pool_domain.main.domain}.auth.${var.region}.amazoncognito.com"
  secret  = { for k, s in aws_secretsmanager_secret.this : k => s.arn }

  database = {
    APP_ENV    = "prod", APP_NAME = var.app_name, AWS_REGION = var.region, CONSOLE_URL = local.address
    DB_HOST    = aws_db_instance.main.address, DB_NAME = "app", DB_AUTH = "iam"
    DB_CA_FILE = "/etc/ssl/certs/rds.pem"
  }
  sign_in = {
    OIDC_ISSUER              = "https://cognito-idp.${var.region}.amazonaws.com/${aws_cognito_user_pool.main.id}"
    OIDC_CLIENT_ID           = aws_cognito_user_pool_client.this["everyday"].id
    OIDC_APPROVALS_CLIENT_ID = aws_cognito_user_pool_client.this["approvals"].id
    TRUSTED_PROXY_HOPS       = "2" # CloudFront and the load balancer
  }
  model_keys = { for p in var.model_providers : "${upper(p)}_API_KEY" => local.secret["${p}-api-key"] }
  python     = ["python", "-m", "app.cli"]
  uvicorn    = ["uvicorn", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "5"]

  services = {
    console = {
      image = "console", port = 3000, paths = ["/*"], health = "/healthz", database_user = null, command = null
      environment = {
        APP_NAME                 = var.app_name, LOGIN_URL = local.login, OIDC_CLIENT_ID = local.sign_in.OIDC_CLIENT_ID
        OIDC_APPROVALS_CLIENT_ID = local.sign_in.OIDC_APPROVALS_CLIENT_ID
      }
      secrets = {}
    }
    api = {
      image       = "backend", port = 8000, paths = ["/v1/*", "/mcp", "/mcp/*"], health = "/readyz", database_user = "app_api"
      command     = concat(local.uvicorn, ["app.api.app:main"])
      environment = merge(local.database, local.sign_in, { DB_USER = "app_api", ROBBERY_GAME = tostring(var.robbery_game) })
      secrets     = merge({ CACHE_URL = local.secret["cache-url"] }, var.use_slack ? { SLACK_SIGNING_SECRET = local.secret["slack-signing-secret"] } : {})
    }
    guard = {
      image       = "backend", port = 8000, paths = ["/guard/*"], health = "/readyz", database_user = "app_guard"
      command     = concat(local.uvicorn, ["app.guard.app:main"])
      environment = merge(local.database, local.sign_in, { DB_USER = "app_guard", KMS_KEY_ID = "alias/${var.name}-vault", GUARD_PUBLIC_URL = local.address })
      secrets     = merge({ CACHE_URL = local.secret["cache-url"], INTERNAL_TOKEN = local.secret["internal-token"] }, local.model_keys)
    }
    worker = {
      image   = "backend", port = null, paths = null, health = null, database_user = "app_worker"
      command = ["python", "-m", "app.worker"]
      environment = merge(local.database, {
        DB_USER = "app_worker", QUEUE_URL = aws_sqs_queue.jobs.url, GUARD_INTERNAL_URL = "http://guard.${aws_service_discovery_private_dns_namespace.main.name}:8000"
      })
      secrets = merge({ CACHE_URL = local.secret["cache-url"], INTERNAL_TOKEN = local.secret["internal-token"] }, local.model_keys)
    }
    # ---- run by hand or by a deploy, then gone
    database-roles = {
      image       = "backend", port = null, paths = null, health = null, database_user = null, command = concat(local.python, ["bootstrap-db"])
      environment = local.database
      secrets = {
        DB_ADMIN_USER     = "${aws_db_instance.main.master_user_secret[0].secret_arn}:username::"
        DB_ADMIN_PASSWORD = "${aws_db_instance.main.master_user_secret[0].secret_arn}:password::"
      }
    }
    migrate = {
      image       = "backend", port = null, paths = null, health = null, database_user = "app_owner", command = concat(local.python, ["migrate"])
      environment = local.database
      secrets     = {}
    }
    create-workspace = {
      image       = "backend", port = null, paths = null, health = null, database_user = "app_owner", command = concat(local.python, ["create-workspace", "My company", "Me", "--examples"])
      environment = local.database
      secrets     = {}
    }
  }
  one_off = ["database-roles", "migrate", "create-workspace"]
}

module "service" {
  source   = "./modules/service"
  for_each = local.services

  name          = "${var.name}-${each.key}"
  short_name    = each.key
  region        = var.region
  image         = "${aws_ecr_repository.this[each.value.image].repository_url}:none" # the deploy puts the real one in
  command       = each.value.command
  port          = each.value.port
  environment   = each.value.environment
  secrets       = each.value.secrets
  database_user = each.value.database_user == null ? null : "arn:aws:rds-db:${var.region}:${local.account}:dbuser:${aws_db_instance.main.resource_id}/${each.value.database_user}"
  permissions   = each.key == "worker" ? { queue = { actions = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"], resource = aws_sqs_queue.jobs.arn } } : {}

  service = contains(local.one_off, each.key) ? null : {
    cluster_arn       = aws_ecs_cluster.main.arn
    subnet_ids        = var.use_nat_gateway ? aws_subnet.private[*].id : aws_subnet.public[*].id
    security_group_id = aws_security_group.this[each.key].id
    public_address    = !var.use_nat_gateway
    target_group_arn  = each.value.paths == null ? null : aws_lb_target_group.this[each.key].arn
    discovery_arn     = each.key == "guard" ? aws_service_discovery_service.guard.arn : null
  }
  depends_on = [aws_lb_listener.main]
}

resource "aws_service_discovery_service" "guard" {
  name = "guard"
  dns_config {
    namespace_id = aws_service_discovery_private_dns_namespace.main.id
    dns_records {
      type = "A"
      ttl  = 10
    }
  }
}
