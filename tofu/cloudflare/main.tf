locals {
  zone = "nuytek.com"
}

data "cloudflare_zone" "this" {
  filter = {
    name = local.zone
  }
}

# Public records with LAN addresses, DNS only: from outside, Tailscale routes to them.
resource "cloudflare_dns_record" "host" {
  for_each = var.hosts

  zone_id = data.cloudflare_zone.this.id
  name    = "${each.key}.hades.${local.zone}"
  type    = "A"
  content = each.value.ansible_host
  ttl     = 1 # automatic
  proxied = false
}
