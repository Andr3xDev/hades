module "cloudflare" {
  source = "./cloudflare"
  hosts  = module.machines.hosts
}

module "machines" {
  source = "./machines"
}

module "tailscale" {
  source = "./tailscale"
}
