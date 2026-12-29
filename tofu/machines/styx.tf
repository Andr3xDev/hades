# Reverse proxy of the services.
module "styx" {
  source = "../modules/lxc"

  node_name        = local.node_name
  hostname         = "styx"
  vm_id            = 168
  template_file_id = proxmox_download_file.debian_13_lxc_template.id
  cores            = 1
  memory_mb        = 512
  disk_gb          = 8
  ipv4_address     = "${var.hosts.styx.ansible_host}/24"
  ipv4_gateway     = local.ipv4_gateway
  dns_servers      = local.dns_servers
  ssh_public_keys  = local.ssh_public_keys
  protected        = true
}
