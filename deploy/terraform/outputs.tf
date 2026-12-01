output "website" {
  value = "https://${local.domain}"
}

output "grafana" {
  value = "https://grafana.${local.domain}"
}

output "vm" {
  value = google_compute_instance.nexora.self_link
}

output "ci_workload_identity_provider" {
  value = google_iam_workload_identity_pool_provider.github.name
}

output "ci_plan_service_account" {
  value = google_service_account.tf_plan.email
}
