terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.127.0"
    }
    tailscale = {
      source  = "tailscale/tailscale"
      version = "~> 0.30.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.30.0"
    }
  }
}

# The API token comes from PROXMOX_VE_API_TOKEN.
provider "proxmox" {
  endpoint = "https://${local.nodes.nyx.ansible_host}:8006/"
  # Proxmox uses a self-signed certificate; the API is reachable on the LAN only.
  insecure = true
}

# The OAuth client comes from TAILSCALE_OAUTH_CLIENT_ID and TAILSCALE_OAUTH_CLIENT_SECRET.
provider "tailscale" {}

# The API token comes from CLOUDFLARE_API_TOKEN.
provider "cloudflare" {}
