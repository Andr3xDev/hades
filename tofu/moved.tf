# Delete once these moves have been applied.
moved {
  from = module.charon
  to   = module.machines.module.charon
}

moved {
  from = module.hermes
  to   = module.machines.module.hermes
}

moved {
  from = proxmox_download_file.debian_13_cloud_image
  to   = module.machines.proxmox_download_file.debian_13_cloud_image
}

moved {
  from = proxmox_download_file.debian_13_lxc_template
  to   = module.machines.proxmox_download_file.debian_13_lxc_template
}

moved {
  from = tailscale_acl.this
  to   = module.tailscale.tailscale_acl.this
}
