resource "proxmox_virtual_environment_vm" "this" {
  node_name     = var.node_name
  vm_id         = var.vm_id
  name          = var.hostname
  started       = true
  on_boot       = true
  scsi_hardware = "virtio-scsi-single"
  boot_order    = ["scsi0"]

  # The cloud image ships no guest agent, and the provider would wait 15 minutes for it.
  agent {
    enabled = false
  }

  cpu {
    cores = var.cores
    # There is one node, so no live migration needs a generic model.
    type = "host"
  }

  memory {
    dedicated = var.memory_mb
  }

  operating_system {
    type = "l26"
  }

  # Debian cloud images write their boot console to the serial port.
  serial_device {}

  disk {
    interface    = "scsi0"
    datastore_id = var.datastore_id
    import_from  = var.image_file_id
    size         = var.disk_gb
    discard      = "on"
    ssd          = true
    iothread     = true
  }

  # Ansible finds this disk in the guest by its interface, scsi1.
  dynamic "disk" {
    for_each = var.data_disk_gb[*]

    content {
      interface    = "scsi1"
      datastore_id = var.datastore_id
      size         = disk.value
      discard      = "on"
      ssd          = true
      iothread     = true
    }
  }

  network_device {
    bridge   = var.bridge
    firewall = true
  }

  initialization {
    datastore_id = var.datastore_id
    # Ansible upgrades packages; a first-boot upgrade would race it for the apt lock.
    upgrade = false

    dns {
      servers = var.dns_servers
    }

    ip_config {
      ipv4 {
        address = var.ipv4_address
        gateway = var.ipv4_gateway
      }
    }

    # Without the user name the keys go to "debian", and root logins stay disabled.
    user_account {
      username = "root"
      keys     = var.ssh_public_keys
    }
  }

  lifecycle {
    prevent_destroy = var.protected

    # Both are only used at creation; Ansible manages the VM afterwards.
    ignore_changes = [
      disk[0].import_from,
      initialization[0].user_account,
    ]
  }
}

module "firewall" {
  source = "../firewall"

  node_name     = var.node_name
  vm_id         = proxmox_virtual_environment_vm.this.vm_id
  inbound_rules = var.inbound_rules
}

moved {
  from = proxmox_virtual_environment_firewall_rules.this
  to   = module.firewall.proxmox_virtual_environment_firewall_rules.this
}

moved {
  from = proxmox_virtual_environment_firewall_options.this
  to   = module.firewall.proxmox_virtual_environment_firewall_options.this
}
