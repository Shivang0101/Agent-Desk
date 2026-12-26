# What must stay true about the AWS setup, checked against pretend AWS: no account, no cost.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_availability_zones" {
    defaults = { names = ["ap-south-1a", "ap-south-1b", "ap-south-1c"] }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_db_instance" {
    defaults = {
      address            = "db.example"
      resource_id        = "db-ABC"
      master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:ap-south-1:111122223333:secret:rds-admin", kms_key_id = "k", secret_status = "active" }]
    }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:ap-south-1:111122223333:secret:x" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/x" }
  }
  mock_resource "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::111122223333:oidc-provider/x" }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-south-1:111122223333:loadbalancer/app/x/1", arn_suffix = "app/x/1", dns_name = "lb.example" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-south-1:111122223333:targetgroup/x/1", arn_suffix = "targetgroup/x/1" }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-south-1:111122223333:listener/app/x/1/2" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = { arn = "arn:aws:sqs:ap-south-1:111122223333:jobs" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:ap-south-1:111122223333:alerts" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = { arn = "arn:aws:ecs:ap-south-1:111122223333:task-definition/x:1" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:ap-south-1:111122223333:repository/x", repository_url = "111122223333.dkr.ecr.ap-south-1.amazonaws.com/x" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { domain_name = "d111.cloudfront.net" }
  }
  mock_resource "aws_service_discovery_service" {
    defaults = { arn = "arn:aws:servicediscovery:ap-south-1:111122223333:service/srv-1" }
  }
}

variables {
  alert_email       = "test@example.com"
  github_repository = "someone@1/something@2"
}

run "the_api_cannot_approve" {
  assert {
    condition     = !contains(keys(local.services.api.secrets), "INTERNAL_TOKEN") && !contains(keys(local.services.api.environment), "KMS_KEY_ID")
    error_message = "The api must not get the internal token or the vault key."
  }
  assert {
    condition     = toset([for k, r in local.allowed : r.from if r.to == "guard"]) == toset(["load-balancer", "worker"])
    error_message = "Only the load balancer and the worker may connect to the guard."
  }
  assert {
    condition     = keys(module.service["api"].task_role_policy) == ["database"] && endswith(module.service["api"].task_role_policy.database.resource, "/app_api")
    error_message = "The api may sign in to the database as app_api, and nothing else."
  }
  assert {
    condition     = [for k, s in local.services : k if contains(keys(s.environment), "KMS_KEY_ID")] == ["guard"]
    error_message = "Only the guard may use the vault key."
  }
  assert {
    condition     = aws_cognito_user_pool_client.this["everyday"].name != aws_cognito_user_pool_client.this["approvals"].name && length(aws_cognito_user_pool_client.this) == 2
    error_message = "The two sign-ins must be separate clients."
  }
}

run "every_service_signs_in_as_itself" {
  assert {
    condition     = alltrue([for k in ["api", "guard", "worker"] : local.services[k].environment.DB_USER == "app_${k}" && endswith(module.service[k].task_role_policy.database.resource, "/app_${k}")])
    error_message = "Each service uses its own database user, in its settings and in its permission."
  }
  assert {
    condition     = [for k, s in local.services : k if contains(keys(s.secrets), "DB_ADMIN_PASSWORD")] == ["database-roles"]
    error_message = "Only the one-off role task may read the administrator's password."
  }
}

run "nothing_inside_is_public" {
  assert {
    condition     = aws_lb.main.internal && !aws_db_instance.main.publicly_accessible && aws_db_instance.main.storage_encrypted
    error_message = "The load balancer and the database stay private, and the database encrypted."
  }
  assert {
    condition     = length(setintersection(flatten([for r in local.routing : coalesce(r.paths, [])]), ["/internal/*", "/*"])) == 0
    error_message = "The guard's internal addresses must not be routed."
  }
  assert {
    condition     = alltrue([for s in local.generated : s != ""]) && length(aws_secretsmanager_secret_version.generated) == 2
    error_message = "Only generated secrets are written by this code; keys you enter by hand are not."
  }
}

run "small_and_cheap_unless_asked" {
  assert {
    condition     = length(aws_nat_gateway.main) == 0 && !aws_db_instance.main.multi_az
    error_message = "The defaults stay small."
  }
}

run "with_a_nat_gateway_containers_are_private" {
  variables {
    use_nat_gateway = true
  }
  assert {
    condition     = length(aws_nat_gateway.main) == 1 && output.github_settings.PUBLIC_ADDRESS == "DISABLED"
    error_message = "With a NAT gateway, containers have no public address."
  }
}

run "wrong_repository_format_is_refused" {
  command = plan
  variables {
    github_repository = "someone/something"
  }
  expect_failures = [var.github_repository]
}
