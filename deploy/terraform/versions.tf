terraform {
  required_version = ">= 1.14.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.30.0, < 8.0.0"
    }
  }
  # Remote state in a versioned, private bucket (created once by bootstrap.sh).
  backend "gcs" {
    bucket = "gen-lang-client-0103573973-nexora-tfstate"
    prefix = "nexora/infrastructure"
  }
}

provider "google" {
  project = var.project
  region  = var.region
  zone    = var.zone
  # The billing budgets API needs a quota project when called with user credentials.
  billing_project       = var.project
  user_project_override = true
}
