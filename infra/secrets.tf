# ------------------------------------------------------------------ the vault's key
# Connected apps' and Razorpay's keys are encrypted in the database under this key. It never leaves KMS.
# The policy is unusual on purpose: administrators can manage the key, but only the guard can use it.

data "aws_iam_policy_document" "vault_key" {
  statement {
    sid = "Manage"
    actions = [
      "kms:Create*", "kms:Describe*", "kms:Enable*", "kms:List*", "kms:Put*", "kms:Update*", "kms:Revoke*", "kms:Disable*",
      "kms:Get*", "kms:Delete*", "kms:TagResource", "kms:UntagResource", "kms:ScheduleKeyDeletion", "kms:CancelKeyDeletion",
    ]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account}:root"]
    }
  }
  statement {
    sid       = "UseByTheGuardOnly"
    actions   = ["kms:Encrypt", "kms:Decrypt"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = [module.service["guard"].task_role_arn]
    }
  }
}

resource "aws_kms_key" "vault" {
  description         = "${var.name}: locks connected apps' and payment keys"
  enable_key_rotation = true
  policy              = data.aws_iam_policy_document.vault_key.json
}

resource "aws_kms_alias" "vault" {
  name          = "alias/${var.name}-vault"
  target_key_id = aws_kms_key.vault.key_id
}

# ------------------------------------------------------------------ secrets handed to containers
resource "random_password" "internal" {
  length  = 48
  special = false
}

locals {
  generated = {
    internal-token = random_password.internal.result
    cache-url      = "rediss://:${random_password.cache.result}@${aws_elasticache_replication_group.main.primary_endpoint_address}:6379/0"
  }
  # Places for keys you enter yourself, with `make aws-secret`.
  by_hand = toset(concat([for p in var.model_providers : "${p}-api-key"], var.use_slack ? ["slack-signing-secret"] : []))
}

resource "aws_secretsmanager_secret" "this" {
  for_each                = setunion(toset(keys(local.generated)), local.by_hand)
  name                    = "${var.name}/${each.key}"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "generated" {
  for_each      = local.generated
  secret_id     = aws_secretsmanager_secret.this[each.key].id
  secret_string = each.value
}
