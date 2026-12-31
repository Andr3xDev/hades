variable "node_name" {
  description = "Proxmox node that runs the container."
  type        = string
}

variable "hostname" {
  description = "Hostname of the container."
  type        = string
}

variable "vm_id" {
  description = "Proxmox ID of the container."
  type        = number
}

variable "template_file_id" {
  description = "ID of the Debian container template."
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

variable "swap_mb" {
  description = "Swap in MB."
  type        = number
  default     = 512
}

variable "disk_gb" {
  description = "Root disk size in GB."
  type        = number
}

variable "datastore_id" {
  description = "Storage for the root disk."
  type        = string
  default     = "local-lvm"
}

variable "bridge" {
  description = "Network bridge of the container."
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
  description = "DNS servers of the container."
  type        = list(string)
}

variable "inbound_rules" {
  description = "Traffic the firewall lets into the container, dropping the rest; null for no firewall."
  type = list(object({
    comment = string
    source  = string
    macro   = optional(string)
    proto   = optional(string)
    dport   = optional(string)
  }))
  default = null
}

variable "ssh_public_keys" {
  description = "SSH public keys authorized for root."
  type        = list(string)
}

variable "protected" {
  description = "Make any plan that destroys or replaces the container fail."
  type        = bool
  default     = false
}
