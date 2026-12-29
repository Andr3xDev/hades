locals {
  # The Ansible inventory is the one place where the domain and the addresses are declared.
  inventory = yamldecode(file("${path.module}/../ansible/inventory/hosts.yml")).all
  nodes     = local.inventory.children.nodes.hosts
  guests    = local.inventory.children.guests.hosts
}

module "cloudflare" {
  source = "./cloudflare"
  zone   = local.inventory.vars.domain
  hosts  = merge(local.nodes, local.guests)
}

module "machines" {
  source = "./machines"
  hosts  = local.guests
}

module "tailscale" {
  source = "./tailscale"
}
