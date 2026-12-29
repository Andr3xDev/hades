variable "hosts" {
  description = "Guests of the Ansible inventory, by name."
  type        = map(object({ ansible_host = string }))
}
