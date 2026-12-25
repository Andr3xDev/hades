locals {
  # Wider than the home /24, so that clients that pick the longest prefix stay local at home.
  tailscale_home_route = "192.168.2.0/23"
}

# A tailnet already has a policy: importing it makes the first plan show what gets replaced.
import {
  to = tailscale_acl.this
  id = "acl"
}

# The whole tailnet policy: anything not granted here is denied.
resource "tailscale_acl" "this" {
  acl = jsonencode({
    tagOwners = {
      "tag:charon" = ["autogroup:admin"]
    }

    grants = [
      {
        src = ["autogroup:owner"]
        dst = ["autogroup:self"]
        ip  = ["*"]
      },
      {
        src = ["autogroup:owner"]
        dst = [local.tailscale_home_route]
        ip  = ["*"]
      },
    ]

    autoApprovers = {
      routes = {
        (local.tailscale_home_route) = ["tag:charon"]
      }
    }

    # Test sources cannot be autogroups, and user addresses stay out of this repository.
    tests = [
      {
        src  = "tag:charon"
        deny = ["192.168.2.20:8006", "192.168.2.65:22"]
      },
    ]
  })
}
