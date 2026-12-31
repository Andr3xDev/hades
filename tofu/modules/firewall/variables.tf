variable "node_name" {
  description = "Proxmox node that runs the guest."
  type        = string
}

variable "vm_id" {
  description = "Proxmox ID of the VM; set this or container_id."
  type        = number
  default     = null
}

variable "container_id" {
  description = "Proxmox ID of the container; set this or vm_id."
  type        = number
  default     = null
}

variable "inbound_rules" {
  description = "Traffic the firewall lets into the guest; everything else is dropped."
  type = list(object({
    comment = string
    source  = string
    macro   = optional(string)
    proto   = optional(string)
    dport   = optional(string)
  }))
}
