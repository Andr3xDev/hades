terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.127.0"
    }
  }
}

# The API token comes from PROXMOX_VE_API_TOKEN.
provider "proxmox" {
  endpoint = "https://192.168.2.20:8006/"
  # Proxmox uses a self-signed certificate; the API is reachable on the LAN only.
  insecure = true
}
