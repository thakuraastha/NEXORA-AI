# NEXORA's entire Google Cloud footprint as code. `terraform apply` on an empty project recreates it;
# on the live project the import blocks in imports.tf adopt the existing resources, and a plan with
# no changes proves the code and the cloud agree. Secret *values* are never managed here.

locals {
  vm_sa       = google_service_account.vm.email
  deployer_sa = google_service_account.deployer.email
  domain      = "${replace(google_compute_address.nexora.address, ".", "-")}.sslip.io"
  apis = [
    "artifactregistry.googleapis.com", "billingbudgets.googleapis.com", "cloudbuild.googleapis.com", "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com", "iap.googleapis.com", "logging.googleapis.com",
    "monitoring.googleapis.com", "oslogin.googleapis.com", "secretmanager.googleapis.com", "serviceusage.googleapis.com",
    "sts.googleapis.com",
  ]
}

data "google_project" "current" {}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

# ----------------------------------------------------------------------------- identities

resource "google_service_account" "vm" {
  account_id   = "nexora-vm"
  display_name = "nexora-vm"
}

resource "google_service_account" "deployer" {
  account_id   = "nexora-deployer"
  display_name = "nexora-deployer"
}

resource "google_project_iam_member" "vm" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${local.vm_sa}"
}

# Cloud Build: push images, reach the VM over IAP only, write build logs.
resource "google_project_iam_member" "deployer" {
  for_each = toset(["roles/logging.logWriter", "roles/compute.osAdminLogin", "roles/compute.viewer", "roles/iap.tunnelResourceAccessor"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${local.deployer_sa}"
}

resource "google_service_account_iam_member" "deployer_acts_as_vm" {
  service_account_id = google_service_account.vm.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.deployer_sa}"
}

# The Compute Engine service agent starts and stops the VM on the instance schedule.
resource "google_project_iam_member" "schedule_agent" {
  project = var.project
  role    = "roles/compute.instanceAdmin.v1"
  member  = "serviceAccount:service-${data.google_project.current.number}@compute-system.iam.gserviceaccount.com"
}

# ----------------------------------------------------------------------------- secrets (containers only)

resource "google_secret_manager_secret" "admin_token" {
  secret_id = "nexora-admin-token"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_iam_member" "admin_token_vm" {
  secret_id = google_secret_manager_secret.admin_token.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.vm_sa}"
}

resource "google_secret_manager_secret" "github_token" {
  secret_id = "nexora-github-token"
  replication {
    auto {}
  }
}

# Read by Cloud Build's CI admission gate and by Argo CD on the VM (repository read access).
resource "google_secret_manager_secret_iam_member" "github_token" {
  for_each  = { deployer = local.deployer_sa, vm = local.vm_sa }
  secret_id = google_secret_manager_secret.github_token.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${each.value}"
}

# ----------------------------------------------------------------------------- images

resource "google_artifact_registry_repository" "nexora" {
  location      = var.region
  repository_id = "nexora"
  format        = "DOCKER"
  description   = "NEXORA platform and validation images"
  # Bounded retention: every release adds about 0.9 GB, billed against the credit. Keep the newest ten
  # versions of each image (the node keeps its own cached rollback targets) and delete anything older
  # than a week beyond those. KEEP policies take precedence over DELETE.
  cleanup_policy_dry_run = var.registry_cleanup_dry_run
  cleanup_policies {
    id     = "keep-newest-10"
    action = "KEEP"
    most_recent_versions {
      package_name_prefixes = ["platform", "validation"]
      keep_count            = 10
    }
  }
  cleanup_policies {
    id     = "delete-older-than-7d"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "604800s"
    }
  }
}

resource "google_artifact_registry_repository_iam_member" "images" {
  for_each   = { "roles/artifactregistry.writer" = local.deployer_sa, "roles/artifactregistry.reader" = local.vm_sa }
  location   = google_artifact_registry_repository.nexora.location
  repository = google_artifact_registry_repository.nexora.name
  role       = each.key
  member     = "serviceAccount:${each.value}"
}

# ----------------------------------------------------------------------------- network

# Only Google's IAP range reaches SSH, Studio and Grafana node ports.
resource "google_compute_firewall" "iap" {
  name          = "nexora-allow-iap"
  network       = "default"
  direction     = "INGRESS"
  source_ranges = ["35.235.240.0/20"]
  target_tags   = ["nexora"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
  allow {
    protocol = "tcp"
    ports    = ["30501"]
  }
  allow {
    protocol = "tcp"
    ports    = ["30300"]
  }
}

# Public website: HTTPS, and HTTP for certificate checks and redirects.
resource "google_compute_firewall" "web" {
  name          = "nexora-allow-web"
  network       = "default"
  direction     = "INGRESS"
  source_ranges = ["0.0.0.0/0"]
  target_tags   = ["nexora"]
  allow {
    protocol = "tcp"
    ports    = ["80"]
  }
  allow {
    protocol = "tcp"
    ports    = ["443"]
  }
}

resource "google_compute_address" "nexora" {
  name         = "nexora-ip"
  region       = var.region
  address_type = "EXTERNAL"
  network_tier = "PREMIUM"
}

# ----------------------------------------------------------------------------- compute

# Website hours 08:00-02:00 IST stretch the free-trial credit.
resource "google_compute_resource_policy" "daily_hours" {
  name        = "nexora-daily-hours"
  region      = var.region
  description = "Website hours 08:00-02:00 IST to stretch free-trial credit"
  instance_schedule_policy {
    vm_start_schedule {
      schedule = "0 8 * * *"
    }
    vm_stop_schedule {
      schedule = "0 2 * * *"
    }
    time_zone = "Asia/Kolkata"
  }
}

resource "google_compute_instance" "nexora" {
  name                      = "nexora-vm"
  zone                      = var.zone
  machine_type              = var.machine_type
  tags                      = ["nexora"]
  allow_stopping_for_update = true
  resource_policies         = [google_compute_resource_policy.daily_hours.id]

  boot_disk {
    auto_delete = true
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = 100
      type  = "pd-balanced"
    }
  }

  network_interface {
    network = "default"
    access_config {
      nat_ip       = google_compute_address.nexora.address
      network_tier = "PREMIUM"
    }
  }

  metadata = {
    enable-oslogin       = "TRUE"
    startup-script       = file("${path.module}/../gcp/vm_startup.sh")
    nexora-domain        = local.domain
    nexora-backup-bucket = google_storage_bucket.backups.name
  }

  service_account {
    email  = local.vm_sa
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  lifecycle {
    # A rebuilt VM takes the current Ubuntu 24.04 LTS image; the running disk is never replaced for it.
    ignore_changes = [boot_disk[0].initialize_params[0].image]
  }
}

# ----------------------------------------------------------------------------- backups

resource "google_storage_bucket" "backups" {
  name                        = "${var.project}-nexora-backups"
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 30
    }
  }
}

resource "google_storage_bucket_iam_member" "backups_vm" {
  for_each = toset(["roles/storage.objectCreator", "roles/storage.objectViewer"])
  bucket   = google_storage_bucket.backups.name
  role     = each.value
  member   = "serviceAccount:${local.vm_sa}"
}

# ----------------------------------------------------------------------------- delivery

resource "google_cloudbuildv2_connection" "github" {
  location = var.region
  name     = "nexora-github"
  github_config {
    app_installation_id = var.github_app_installation_id
    authorizer_credential {
      oauth_token_secret_version = var.github_oauth_token_secret_version
    }
  }
}

resource "google_cloudbuildv2_repository" "nexora" {
  location          = var.region
  name              = "NEXORA-AI"
  parent_connection = google_cloudbuildv2_connection.github.name
  remote_uri        = var.github_repository
}

# Push to main -> CI admission gate -> build, scan, push -> digest deploy to the VM.
resource "google_cloudbuild_trigger" "deploy" {
  location        = var.region
  name            = "nexora-deploy"
  description     = "Build and deploy NEXORA to nexora-vm on every push to main (docs-only pushes skipped)"
  filename        = "deploy/gcp/cloudbuild.yaml"
  ignored_files   = ["docs/**", "**/*.md"]
  service_account = google_service_account.deployer.id
  # Release approval gate: every platform build waits for an operator's explicit approval in Cloud Build
  # before it starts (on top of the exact-SHA CI gate inside the build).
  approval_config {
    approval_required = true
  }
  repository_event_config {
    repository = google_cloudbuildv2_repository.nexora.id
    push {
      branch = "^main$"
    }
  }
}

# ----------------------------------------------------------------------------- read-only plan from CI

# GitHub Actions authenticates with its OIDC token (no stored key) and may only impersonate a
# read-only service account, and only from this repository. It can run `terraform plan`, never apply.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "nexora-github"
  display_name              = "GitHub Actions"
  description               = "OIDC federation for read-only Terraform plans in CI"
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "nexora-ci"
  display_name                       = "NEXORA CI"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  attribute_condition = "assertion.repository == '${var.github_ci_repository}'"
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "tf_plan" {
  account_id   = "nexora-tf-plan"
  display_name = "Terraform plan (read-only, GitHub Actions)"
}

resource "google_service_account_iam_member" "tf_plan_federation" {
  service_account_id = google_service_account.tf_plan.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_ci_repository}"
}

resource "google_project_iam_member" "tf_plan" {
  # serviceUsageConsumer: the provider bills API calls to this project (user_project_override).
  for_each = toset(["roles/viewer", "roles/iam.securityReviewer", "roles/serviceusage.serviceUsageConsumer"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${google_service_account.tf_plan.email}"
}

# The plan refreshes the credit-burn budget, which lives on the billing account.
resource "google_billing_account_iam_member" "tf_plan_budget_reader" {
  count              = var.billing_account == "" ? 0 : 1
  billing_account_id = var.billing_account
  role               = "roles/billing.viewer"
  member             = "serviceAccount:${google_service_account.tf_plan.email}"
}

# Read the state (plans run with -lock=false, so no write is needed).
resource "google_storage_bucket_iam_member" "tf_plan_state" {
  bucket = "${var.project}-nexora-tfstate"
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.tf_plan.email}"
}

# ----------------------------------------------------------------------------- cost guard

resource "google_billing_budget" "credit_burn" {
  count           = var.billing_account == "" ? 0 : 1
  billing_account = var.billing_account
  display_name    = "nexora-credit-burn"
  budget_filter {
    projects               = ["projects/${data.google_project.current.number}"]
    credit_types_treatment = "EXCLUDE_ALL_CREDITS"
    calendar_period        = "MONTH"
  }
  amount {
    specified_amount {
      currency_code = "INR"
      units         = tostring(var.monthly_budget_inr)
    }
  }
  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
      spend_basis       = "CURRENT_SPEND"
    }
  }
}
