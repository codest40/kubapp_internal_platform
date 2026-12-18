provider "aws" {
  region = var.region

  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_region_validation      = true
  skip_requesting_account_id  = true

  custom_ca_bundle = "/home/codest/.aws/emulator/9297/ca.pem"

  endpoints {
    s3             = "https://127.0.0.1:9297"
    dynamodb       = "https://127.0.0.1:9297"
    sqs            = "https://127.0.0.1:9297"
    secretsmanager = "https://127.0.0.1:9297"
    iam            = "https://127.0.0.1:9297"
    sts            = "https://127.0.0.1:9297"
  }
}
