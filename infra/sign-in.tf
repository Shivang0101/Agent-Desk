# Cognito knows who people are. Which workspace they belong to, and what they may do, is in our database.
#
# Two clients for the same people. The api accepts tokens from `everyday` only, the guard from `approvals`
# only, so a token that passes through the api can never approve anything.

resource "aws_cognito_user_pool" "main" {
  name                     = var.name
  user_pool_tier           = "ESSENTIALS"
  deletion_protection      = "ACTIVE"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  mfa_configuration        = "OPTIONAL" # turn it on for yourself before you approve payments
  software_token_mfa_configuration {
    enabled = true
  }
  password_policy {
    minimum_length    = 12
    require_lowercase = true
    require_uppercase = true
    require_numbers   = true
    require_symbols   = false
  }
  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

resource "random_id" "login" { # the address must be unique in the whole region
  byte_length = 3
}

resource "aws_cognito_user_pool_domain" "main" {
  domain                = "${var.name}-${random_id.login.hex}"
  user_pool_id          = aws_cognito_user_pool.main.id
  managed_login_version = 2 # the newer pages; only these can ask for the password again (prompt=login)
}

resource "aws_cognito_user_pool_client" "this" {
  for_each                             = toset(["everyday", "approvals"])
  name                                 = each.key
  user_pool_id                         = aws_cognito_user_pool.main.id
  generate_secret                      = false # it runs in a browser, which cannot keep one; PKCE protects it instead
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["https://${aws_cloudfront_distribution.main.domain_name}/signin"]
  logout_urls                          = ["https://${aws_cloudfront_distribution.main.domain_name}/"]
  prevent_user_existence_errors        = "ENABLED"
  access_token_validity                = 60
  token_validity_units {
    access_token = "minutes"
  }
}

resource "aws_cognito_managed_login_branding" "this" {
  for_each                    = aws_cognito_user_pool_client.this
  user_pool_id                = aws_cognito_user_pool.main.id
  client_id                   = each.value.id
  use_cognito_provided_values = true
}
