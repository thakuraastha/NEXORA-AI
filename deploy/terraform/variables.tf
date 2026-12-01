variable "project" {
  description = "Google Cloud project that hosts NEXORA."
  type        = string
  default     = "gen-lang-client-0103573973"
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "zone" {
  type    = string
  default = "asia-south1-b"
}

variable "machine_type" {
  description = "VM size: 8 vCPUs and 32 GB for K3s, the platform and the in-cluster 7B model."
  type        = string
  default     = "c3-standard-8"
}

variable "github_repository" {
  type    = string
  default = "https://github.com/thakuraastha/NEXORA-AI.git"
}

variable "github_app_installation_id" {
  description = "Cloud Build GitHub App installation for the repository."
  type        = string
}

variable "github_oauth_token_secret_version" {
  description = "Secret Manager version holding the Cloud Build GitHub connection's OAuth token."
  type        = string
}

variable "billing_account" {
  description = "Billing account for the credit-burn budget alert; empty to leave the budget unmanaged."
  type        = string
  default     = ""
}

variable "monthly_budget_inr" {
  type    = number
  default = 5000
}

variable "registry_cleanup_dry_run" {
  description = "true: Artifact Registry only logs what the cleanup policies would delete."
  type        = bool
  default     = false
}

variable "github_ci_repository" {
  description = "owner/name of the only GitHub repository allowed to run read-only plans."
  type        = string
  default     = "thakuraastha/NEXORA-AI"
}
