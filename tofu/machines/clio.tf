# Shared database host of the apps.
module "clio" {
  source = "../modules/lxc"

  node_name        = local.node_name
  hostname         = "clio"
  vm_id            = 169
  template_file_id = proxmox_download_file.debian_13_lxc_template.id
  cores            = 2
  memory_mb        = 2048
  disk_gb          = 32
  ipv4_address     = "${var.hosts.clio.ansible_host}/24"
  ipv4_gateway     = local.ipv4_gateway
  dns_servers      = local.dns_servers
  ssh_public_keys  = local.ssh_public_keys
  protected        = true

  inbound_rules = concat(
    local.lan_inbound_rules,
    [{ comment = "MongoDB from pantheon", source = var.hosts.pantheon.ansible_host, proto = "tcp", dport = "27017" }],
  )
}
