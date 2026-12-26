# One container definition with its own two roles, and optionally a service that keeps it running.
#   execution role  used by AWS to start the container: pull the image, read ITS secrets, write logs
#   task role       what the code itself may do on AWS

terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}

variable "name" { type = string }
variable "short_name" { type = string }
variable "region" { type = string }
variable "image" { type = string }
variable "command" { type = list(string) }
variable "port" { type = number }
variable "environment" { type = map(string) }
variable "secrets" { type = map(string) }
variable "database_user" { type = string }
variable "permissions" { type = map(object({ actions = list(string), resource = string })) }
variable "service" {
  type = object({
    cluster_arn       = string
    subnet_ids        = list(string)
    security_group_id = string
    public_address    = bool
    target_group_arn  = optional(string)
    discovery_arn     = optional(string)
  })
}

locals {
  allowed = merge(var.permissions, var.database_user == null ? {} : { database = { actions = ["rds-db:connect"], resource = var.database_user } })
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/ecs/${var.name}"
  retention_in_days = 30
}

data "aws_iam_policy_document" "ecs" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-start"
  assume_role_policy = data.aws_iam_policy_document.ecs.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "secrets" {
  count = length(var.secrets) > 0 ? 1 : 0
  name  = "read-its-own-secrets"
  role  = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    # "arn:json-key::" picks one value out of a secret; permission is for the secret itself.
    Statement = [{ Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = distinct([for s in values(var.secrets) : join(":", slice(split(":", s), 0, 7))]) }]
  })
}

resource "aws_iam_role" "task" {
  name               = "${var.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs.json
}

resource "aws_iam_role_policy" "task" {
  count  = length(local.allowed) > 0 ? 1 : 0
  name   = "what-it-needs"
  role   = aws_iam_role.task.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [for k, p in local.allowed : { Sid = k, Effect = "Allow", Action = p.actions, Resource = p.resource }] })
}

resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    cpu_architecture        = "ARM64"
    operating_system_family = "LINUX"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([merge(
    {
      name                   = "app"
      image                  = var.image
      essential              = true
      readonlyRootFilesystem = true
      linuxParameters        = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
      mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp" }]
      environment            = [for k, v in var.environment : { name = k, value = v }]
      secrets                = [for k, v in var.secrets : { name = k, valueFrom = v }]
      stopTimeout            = 60
      logConfiguration = {
        logDriver = "awslogs"
        options   = { awslogs-group = aws_cloudwatch_log_group.this.name, awslogs-region = var.region, awslogs-stream-prefix = var.short_name }
      }
    },
    var.command == null ? {} : { command = var.command },
    var.port == null ? {} : { portMappings = [{ containerPort = var.port, protocol = "tcp" }] },
  )])
}

resource "aws_ecs_service" "this" {
  count           = var.service == null ? 0 : 1
  name            = var.short_name
  cluster         = var.service.cluster_arn
  task_definition = aws_ecs_task_definition.this.arn
  launch_type     = "FARGATE"
  desired_count   = 0 # the first deploy starts it

  # New copies must be healthy before old ones stop; if they never are, ECS goes back by itself.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  health_check_grace_period_seconds = var.service.target_group_arn == null ? null : 60

  network_configuration {
    subnets          = var.service.subnet_ids
    security_groups  = [var.service.security_group_id]
    assign_public_ip = var.service.public_address
  }

  dynamic "load_balancer" {
    for_each = var.service.target_group_arn == null ? [] : [1]
    content {
      target_group_arn = var.service.target_group_arn
      container_name   = "app"
      container_port   = var.port
    }
  }

  dynamic "service_registries" {
    for_each = var.service.discovery_arn == null ? [] : [1]
    content {
      registry_arn = var.service.discovery_arn
    }
  }

  lifecycle {
    ignore_changes = [task_definition, desired_count] # deploys change these; see deploy.sh
  }
}

output "task_role_arn" {
  value = aws_iam_role.task.arn
}

output "role_arns" {
  value = [aws_iam_role.execution.arn, aws_iam_role.task.arn]
}

output "task_role_policy" {
  description = "For the tests."
  value       = local.allowed
}
