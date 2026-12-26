output "address" {
  value = local.address
}

output "github_settings" {
  description = "Enter these as repository variables in GitHub (Settings, Actions, Variables). None of them is secret."
  value = {
    AWS_REGION      = var.region
    AWS_DEPLOY_ROLE = aws_iam_role.deploy.arn
    APP             = var.name
    REGISTRY        = "${local.account}.dkr.ecr.${var.region}.amazonaws.com"
    SUBNETS         = join(",", var.use_nat_gateway ? aws_subnet.private[*].id : aws_subnet.public[*].id)
    TASK_FIREWALL   = aws_security_group.this["worker"].id # the one-off tasks need the database, like the worker
    PUBLIC_ADDRESS  = var.use_nat_gateway ? "DISABLED" : "ENABLED"
    SITE            = local.address
  }
}

output "secrets_to_enter" {
  value = [for s in local.by_hand : "${var.name}/${s}"]
}
