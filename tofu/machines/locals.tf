locals {
  node_name    = "nyx"
  ipv4_gateway = "192.168.2.1"
  dns_servers  = ["1.1.1.1"]

  ssh_public_keys = [
    for name in ["andrex", "ansible"] : trimspace(file("${path.module}/../ssh_keys/${name}.pub"))
  ]
}
