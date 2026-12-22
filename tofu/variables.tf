variable "state_passphrase" {
  description = "Passphrase used to encrypt OpenTofu state and plan files."
  type        = string
  sensitive   = true
}
