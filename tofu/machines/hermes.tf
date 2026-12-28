# Pull-based deployer of this repository.
module "hermes" {
  source = "../modules/lxc"

  node_name        = local.node_name
  hostname         = "hermes"
  vm_id            = 167
  template_file_id = proxmox_download_file.debian_13_lxc_template.id
  cores            = 2
  memory_mb        = 2048
  disk_gb          = 16
  ipv4_address     = "${local.hosts.hermes.ansible_host}/24"
  ipv4_gateway     = local.ipv4_gateway
  dns_servers      = local.dns_servers
  ssh_public_keys  = local.ssh_public_keys
  protected        = true
}
