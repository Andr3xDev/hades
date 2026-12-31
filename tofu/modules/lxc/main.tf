resource "proxmox_virtual_environment_container" "this" {
  node_name     = var.node_name
  vm_id         = var.vm_id
  unprivileged  = true
  started       = true
  start_on_boot = true

  # systemd in recent Debian needs nesting.
  features {
    nesting = true
  }

  cpu {
    cores = var.cores
  }

  memory {
    dedicated = var.memory_mb
    swap      = var.swap_mb
  }

  disk {
    datastore_id = var.datastore_id
    size         = var.disk_gb
  }

  operating_system {
    template_file_id = var.template_file_id
    type             = "debian"
  }

  network_interface {
    name   = "eth0"
    bridge = var.bridge
    # Null leaves a container without rules exactly as the provider created it.
    firewall = var.inbound_rules != null ? true : null
  }

  initialization {
    hostname = var.hostname

    dns {
      servers = var.dns_servers
    }

    ip_config {
      ipv4 {
        address = var.ipv4_address
        gateway = var.ipv4_gateway
      }
    }

    user_account {
      keys = var.ssh_public_keys
    }
  }

  lifecycle {
    prevent_destroy = var.protected

    # The first two are only used at creation; Ansible manages the container afterwards.
    # Devices are added by hand: Proxmox lets only root@pam pass them through, not an API token.
    ignore_changes = [
      operating_system[0].template_file_id,
      initialization[0].user_account,
      device_passthrough,
    ]
  }
}

module "firewall" {
  source = "../firewall"
  count  = var.inbound_rules != null ? 1 : 0

  node_name     = var.node_name
  container_id  = proxmox_virtual_environment_container.this.vm_id
  inbound_rules = var.inbound_rules
}
