locals {
  node_name    = "nyx"
  ipv4_gateway = "192.168.2.1"
  lan_cidr     = "192.168.2.0/24"
  dns_servers  = ["1.1.1.1"]

  ssh_public_keys = [
    for name in fileset("${path.module}/../ssh_keys", "*.pub") :
    trimspace(file("${path.module}/../ssh_keys/${name}"))
  ]
}
