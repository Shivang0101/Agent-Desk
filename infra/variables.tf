variable "name" {
  description = "Short name used for everything made here. Small letters, numbers and dashes."
  type        = string
  default     = "agent-desk"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,19}$", var.name))
    error_message = "Use 3 to 20 small letters, numbers and dashes, starting with a letter."
  }
}

variable "app_name" {
  description = "The name people see."
  type        = string
  default     = "Agent Desk"
}

variable "region" {
  type    = string
  default = "ap-south-1" # Mumbai
}

variable "alert_email" {
  description = "Where alarms and the budget warning go. AWS sends a confirmation link first."
  type        = string
}

variable "github_repository" {
  description = "Which repository may deploy, exactly as GitHub writes it in its sign-in tokens: owner@OWNER_ID/repo@REPO_ID. docs/deploy.md shows how to look it up."
  type        = string
  validation {
    condition     = can(regex("^[A-Za-z0-9-]+@[0-9]+/[A-Za-z0-9._-]+@[0-9]+$", var.github_repository))
    error_message = "Write it as owner@OWNER_ID/repo@REPO_ID, with both numbers."
  }
}

variable "model_providers" {
  description = "Which providers' API keys to make a place for. You enter the keys by hand, so they are never in this code or its state."
  type        = set(string)
  default     = ["anthropic"]
  validation {
    condition     = length(var.model_providers) > 0 && alltrue([for p in var.model_providers : contains(["anthropic", "openai", "gemini", "xai", "groq", "nvidia", "openrouter"], p)])
    error_message = "Choose at least one of: anthropic, openai, gemini, xai, groq, nvidia, openrouter."
  }
}

variable "use_slack" {
  type    = bool
  default = false
}

variable "use_nat_gateway" {
  description = "false: containers sit in public subnets with addresses of their own, and firewall rules let nobody in but the load balancer. Cheaper. true: containers sit in private subnets and go out through a NAT gateway."
  type        = bool
  default     = false
}

variable "database" {
  type = object({
    instance_class      = optional(string, "db.t4g.micro")
    storage_gb          = optional(number, 20)
    multi_az            = optional(bool, false)
    backup_days         = optional(number, 7)
    deletion_protection = optional(bool, true)
  })
  default = {}
}

variable "robbery_game" {
  description = "Switches on /rob, where any visitor may try to trick a practice agent. It uses your AI keys, at most a dollar a day."
  type        = bool
  default     = false
}

variable "cache_node_type" {
  type    = string
  default = "cache.t4g.micro"
}

variable "monthly_budget_usd" {
  type    = number
  default = 120
}
