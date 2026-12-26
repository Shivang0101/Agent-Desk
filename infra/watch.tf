# A few alarms that each mean "look now", and a budget. All go to one email address.

resource "aws_sns_topic" "alerts" {
  name = "${var.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

locals {
  balancer = aws_lb.main.arn_suffix
  alarms = merge(
    {
      work-failed   = { ns = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", dims = { QueueName = aws_sqs_queue.failed.name }, stat = "Maximum", above = 0, times = 1, why = "A job failed six times. Read the worker's log, fix the cause, then send the job back to the main queue." }
      work-waiting  = { ns = "AWS/SQS", metric = "ApproximateAgeOfOldestMessage", dims = { QueueName = aws_sqs_queue.jobs.name }, stat = "Maximum", above = 600, times = 2, why = "Work has waited over ten minutes. The worker is down or too slow." }
      errors        = { ns = "AWS/ApplicationELB", metric = "HTTPCode_Target_5XX_Count", dims = { LoadBalancer = local.balancer }, stat = "Sum", above = 10, times = 1, why = "More than ten server errors in five minutes." }
      database-busy = { ns = "AWS/RDS", metric = "CPUUtilization", dims = { DBInstanceIdentifier = aws_db_instance.main.identifier }, stat = "Average", above = 80, times = 3, why = "The database has been over 80% busy for 15 minutes." }
    },
    { for k, t in aws_lb_target_group.this : "${k}-unhealthy" => {
      ns = "AWS/ApplicationELB", metric = "UnHealthyHostCount", dims = { LoadBalancer = local.balancer, TargetGroup = t.arn_suffix }, stat = "Maximum", above = 0, times = 2, why = "The ${k} is failing its health check."
    } },
  )
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.why
  namespace           = each.value.ns
  metric_name         = each.value.metric
  dimensions          = each.value.dims
  statistic           = each.value.stat
  period              = 300
  evaluation_periods  = each.value.times
  threshold           = each.value.above
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "database_full" {
  alarm_name          = "${var.name}-database-full"
  alarm_description   = "Under 3 GB of database storage left."
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.main.identifier }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 3 * 1024 * 1024 * 1024
  comparison_operator = "LessThanThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_budgets_budget" "monthly" {
  name         = var.name
  budget_type  = "COST"
  limit_amount = var.monthly_budget_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = { half = { at = 50, type = "ACTUAL" }, most = { at = 90, type = "ACTUAL" }, heading_over = { at = 100, type = "FORECASTED" } }
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.at
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_email_addresses = [var.alert_email]
    }
  }
}
