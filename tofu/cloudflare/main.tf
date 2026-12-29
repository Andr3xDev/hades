data "cloudflare_zone" "this" {
  filter = {
    name = var.zone
  }
}

# Public records with LAN addresses, DNS only: from outside, Tailscale routes to them.
resource "cloudflare_dns_record" "host" {
  for_each = var.hosts

  zone_id = data.cloudflare_zone.this.id
  name    = "${each.key}.hades.${var.zone}"
  type    = "A"
  content = each.value.ansible_host
  ttl     = 1 # automatic
  proxied = false
}

# Every service name resolves to the reverse proxy, which tells them apart.
resource "cloudflare_dns_record" "service" {
  zone_id = data.cloudflare_zone.this.id
  name    = "*.${var.zone}"
  type    = "A"
  content = var.hosts.styx.ansible_host
  ttl     = 1 # automatic
  proxied = false
}
