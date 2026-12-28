# Only Let's Encrypt may issue for the domain; without an issuewild record this covers wildcards.
# While Universal SSL is on, Cloudflare silently adds CAA records for its own CAs.
resource "cloudflare_dns_record" "caa" {
  zone_id = data.cloudflare_zone.this.id
  name    = local.zone
  type    = "CAA"
  data = {
    flags = 0
    tag   = "issue"
    value = "letsencrypt.org"
  }
  ttl = 1 # automatic
}
