# Filters nothing until the datacenter firewall is on, which is set by hand because it needs Sys.Modify on /:
# pvesh set /cluster/firewall/options --policy_in ACCEPT --enable 1
# Without ACCEPT, the default DROP would start filtering the node too.
resource "proxmox_virtual_environment_firewall_rules" "this" {
  node_name    = var.node_name
  vm_id        = var.vm_id
  container_id = var.container_id

  dynamic "rule" {
    for_each = var.inbound_rules

    content {
      type    = "in"
      action  = "ACCEPT"
      comment = rule.value.comment
      source  = rule.value.source
      macro   = rule.value.macro
      proto   = rule.value.proto
      dport   = rule.value.dport
    }
  }
}

resource "proxmox_virtual_environment_firewall_options" "this" {
  node_name     = var.node_name
  vm_id         = var.vm_id
  container_id  = var.container_id
  enabled       = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"

  # The provider defaults these two to the opposite of Proxmox: no NDP, and router advertisements allowed.
  ndp  = true
  radv = false

  # Enabling before the rules exist would cut SSH.
  depends_on = [proxmox_virtual_environment_firewall_rules.this]
}
