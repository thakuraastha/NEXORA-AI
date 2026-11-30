output "website" {
  value = "https://${local.domain}"
}

output "grafana" {
  value = "https://grafana.${local.domain}"
}

output "vm" {
  value = google_compute_instance.nexora.self_link
}
