variable "node_name" {
  description = "Proxmox node that runs the VM."
  type        = string
}

variable "hostname" {
  description = "Name of the VM, which cloud-init also sets as its hostname."
  type        = string
}

variable "vm_id" {
  description = "Proxmox ID of the VM."
  type        = number
}

variable "image_file_id" {
  description = "ID of the Debian cloud image."
  type        = string
}

variable "cores" {
  description = "Number of CPU cores."
  type        = number
}

variable "memory_mb" {
  description = "Dedicated memory in MB."
  type        = number
}

variable "disk_gb" {
  description = "System disk size in GB."
  type        = number
}

variable "data_disk_gb" {
  description = "Data disk size in GB, or null for no data disk."
  type        = number
  default     = null
}

variable "datastore_id" {
  description = "Storage for the disks."
  type        = string
  default     = "local-lvm"
}

variable "bridge" {
  description = "Network bridge of the VM."
  type        = string
  default     = "vmbr0"
}

variable "ipv4_address" {
  description = "Static IPv4 address in CIDR notation."
  type        = string

  validation {
    condition     = can(cidrnetmask(var.ipv4_address))
    error_message = "ipv4_address must be an IPv4 address with a prefix length."
  }
}

variable "ipv4_gateway" {
  description = "IPv4 default gateway."
  type        = string
}

variable "dns_servers" {
  description = "DNS servers of the VM."
  type        = list(string)
}

variable "inbound_rules" {
  description = "Traffic the firewall lets into the VM; everything else is dropped."
  type = list(object({
    comment = string
    source  = string
    macro   = optional(string)
    proto   = optional(string)
    dport   = optional(string)
  }))
}

variable "ssh_public_keys" {
  description = "SSH public keys authorized for root."
  type        = list(string)
}

variable "protected" {
  description = "Make any plan that destroys or replaces the VM fail."
  type        = bool
  default     = false
}
