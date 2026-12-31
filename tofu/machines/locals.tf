locals {
  node_name    = "nyx"
  ipv4_gateway = "192.168.2.1"
  lan_cidr     = "192.168.2.0/24"
  dns_servers  = ["1.1.1.1"]

  lan_inbound_rules = [
    { comment = "SSH from the LAN", source = local.lan_cidr, proto = "tcp", dport = "22" },
    { comment = "Ping from the LAN", source = local.lan_cidr, macro = "Ping" },
  ]

  ssh_public_keys = [
    for name in fileset("${path.module}/../ssh_keys", "*.pub") :
    trimspace(file("${path.module}/../ssh_keys/${name}"))
  ]
}
