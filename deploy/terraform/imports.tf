# Adopt the live resources (created earlier by deploy/gcp/setup_project.sh) into Terraform state.
# After the first apply these blocks are no-ops; on a fresh project, delete this file and apply.
locals {
  p        = var.project
  vm_email = "nexora-vm@${var.project}.iam.gserviceaccount.com"
  dp_email = "nexora-deployer@${var.project}.iam.gserviceaccount.com"
}

import {
  # Adopt only APIs that were enabled before Terraform; the ones added later are enabled by Terraform.
  for_each = setsubtract(toset(local.apis), ["sts.googleapis.com"])
  to       = google_project_service.apis[each.value]
  id       = "${local.p}/${each.value}"
}

import {
  to = google_service_account.vm
  id = "projects/${local.p}/serviceAccounts/${local.vm_email}"
}

import {
  to = google_service_account.deployer
  id = "projects/${local.p}/serviceAccounts/${local.dp_email}"
}

import {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter"])
  to       = google_project_iam_member.vm[each.value]
  id       = "${local.p} ${each.value} serviceAccount:${local.vm_email}"
}

import {
  for_each = toset(["roles/logging.logWriter", "roles/compute.osAdminLogin", "roles/compute.viewer", "roles/iap.tunnelResourceAccessor"])
  to       = google_project_iam_member.deployer[each.value]
  id       = "${local.p} ${each.value} serviceAccount:${local.dp_email}"
}

import {
  to = google_service_account_iam_member.deployer_acts_as_vm
  id = "projects/${local.p}/serviceAccounts/${local.vm_email} roles/iam.serviceAccountUser serviceAccount:${local.dp_email}"
}

import {
  to = google_project_iam_member.schedule_agent
  id = "${local.p} roles/compute.instanceAdmin.v1 serviceAccount:service-${data.google_project.current.number}@compute-system.iam.gserviceaccount.com"
}

import {
  to = google_secret_manager_secret.admin_token
  id = "projects/${local.p}/secrets/nexora-admin-token"
}

import {
  to = google_secret_manager_secret_iam_member.admin_token_vm
  id = "projects/${local.p}/secrets/nexora-admin-token roles/secretmanager.secretAccessor serviceAccount:${local.vm_email}"
}

import {
  to = google_secret_manager_secret.github_token
  id = "projects/${local.p}/secrets/nexora-github-token"
}

import {
  for_each = { deployer = local.dp_email, vm = local.vm_email }
  to       = google_secret_manager_secret_iam_member.github_token[each.key]
  id       = "projects/${local.p}/secrets/nexora-github-token roles/secretmanager.secretAccessor serviceAccount:${each.value}"
}

import {
  to = google_artifact_registry_repository.nexora
  id = "projects/${local.p}/locations/${var.region}/repositories/nexora"
}

import {
  for_each = { "roles/artifactregistry.writer" = local.dp_email, "roles/artifactregistry.reader" = local.vm_email }
  to       = google_artifact_registry_repository_iam_member.images[each.key]
  id       = "projects/${local.p}/locations/${var.region}/repositories/nexora ${each.key} serviceAccount:${each.value}"
}

import {
  to = google_compute_firewall.iap
  id = "projects/${local.p}/global/firewalls/nexora-allow-iap"
}

import {
  to = google_compute_firewall.web
  id = "projects/${local.p}/global/firewalls/nexora-allow-web"
}

import {
  to = google_compute_address.nexora
  id = "projects/${local.p}/regions/${var.region}/addresses/nexora-ip"
}

import {
  to = google_compute_resource_policy.daily_hours
  id = "projects/${local.p}/regions/${var.region}/resourcePolicies/nexora-daily-hours"
}

import {
  to = google_compute_instance.nexora
  id = "projects/${local.p}/zones/${var.zone}/instances/nexora-vm"
}

import {
  to = google_storage_bucket.backups
  id = "${local.p}-nexora-backups"
}

import {
  for_each = toset(["roles/storage.objectCreator", "roles/storage.objectViewer"])
  to       = google_storage_bucket_iam_member.backups_vm[each.value]
  id       = "b/${local.p}-nexora-backups ${each.value} serviceAccount:${local.vm_email}"
}

import {
  to = google_cloudbuildv2_connection.github
  id = "projects/${local.p}/locations/${var.region}/connections/nexora-github"
}

import {
  to = google_cloudbuildv2_repository.nexora
  id = "projects/${local.p}/locations/${var.region}/connections/nexora-github/repositories/NEXORA-AI"
}

import {
  to = google_cloudbuild_trigger.deploy
  id = "projects/${local.p}/locations/${var.region}/triggers/de6c22a6-f204-44a2-89f2-a22f262f56ec"
}

import {
  for_each = var.billing_account == "" ? toset([]) : toset(["budget"])
  to       = google_billing_budget.credit_burn[0]
  id       = "billingAccounts/${var.billing_account}/budgets/45768416-cf8f-46d5-a2d3-76d390d80faa"
}
