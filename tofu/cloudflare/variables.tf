variable "hosts" {
  description = "Machines to name, each with its LAN address in ansible_host."
  type        = map(object({ ansible_host = string }))
}
