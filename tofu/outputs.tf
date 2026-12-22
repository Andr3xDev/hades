data "proxmox_version" "this" {}

output "proxmox_version" {
  description = "Proxmox VE version reported by the API."
  value       = data.proxmox_version.this.version
}
