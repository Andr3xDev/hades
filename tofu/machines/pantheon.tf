# Apps with Docker Compose.
module "pantheon" {
  source = "../modules/vm"

  node_name       = local.node_name
  hostname        = "pantheon"
  vm_id           = 130
  image_file_id   = proxmox_download_file.debian_13_cloud_image.id
  cores           = 3
  memory_mb       = 4096
  disk_gb         = 32
  data_disk_gb    = 32
  ipv4_address    = "${var.hosts.pantheon.ansible_host}/24"
  ipv4_gateway    = local.ipv4_gateway
  dns_servers     = local.dns_servers
  ssh_public_keys = local.ssh_public_keys
  protected       = true

  inbound_rules = concat(
    [
      { comment = "SSH from the LAN", source = local.lan_cidr, proto = "tcp", dport = "22" },
      { comment = "Ping from the LAN", source = local.lan_cidr, macro = "Ping" },
    ],
    [
      for name, app in var.apps :
      { comment = "${name} from styx", source = var.hosts.styx.ansible_host, proto = "tcp", dport = app.port }
    ],
  )
}
