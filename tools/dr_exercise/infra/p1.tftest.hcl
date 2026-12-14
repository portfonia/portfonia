# In-memory tests only. The mock provider cannot access a tenancy.
mock_provider "oci" {}

variables {
  region         = "fixture"
  compartment    = "fixture"
  run            = "dr-20261214-01"
  ad             = "fixture"
  image          = "fixture"
  ssh_public_key = "fixture"
  nas_ip         = "192.0.2.1"
}

run "bootstrap" {
  command = apply
  variables { install = true }
  assert {
    condition     = length(oci_core_security_list.dr.egress_security_rules) == 3
    error_message = "Expect temporary install access plus the Tailscale path."
  }
  assert {
    condition     = toset([for rule in oci_core_security_list.dr.egress_security_rules : rule.protocol == "6" ? tostring(rule.tcp_options[0].min) : rule.protocol]) == toset(["80", "443", "17"])
    error_message = "Install adds only TCP 80 to TCP 443 and UDP."
  }
}

run "sealed" {
  command = apply
  # Tailscale needs outbound HTTPS and UDP. The guest firewall limits both to
  # tailscaled; the security list only removes plain HTTP after installation.
  assert {
    condition     = toset([for rule in oci_core_security_list.dr.egress_security_rules : rule.protocol]) == toset(["6", "17"]) && length(oci_core_security_list.dr.egress_security_rules) == 2
    error_message = "Sealed egress keeps only HTTPS and UDP for Tailscale."
  }
  assert {
    condition     = alltrue([for rule in oci_core_security_list.dr.egress_security_rules : rule.protocol != "6" || (rule.tcp_options[0].min == 443 && rule.tcp_options[0].max == 443)])
    error_message = "No TCP egress other than 443 after installation."
  }
  assert {
    condition     = toset([for rule in oci_core_security_list.dr.ingress_security_rules : rule.source if rule.protocol != "1"]) == toset(["192.0.2.1/32"])
    error_message = "Only the NAS may connect from the internet. The phone arrives over Tailscale."
  }
  assert {
    condition     = length([for rule in oci_core_security_list.dr.ingress_security_rules : rule if rule.protocol == "17"]) == 0
    error_message = "No inbound UDP rule."
  }
  assert {
    condition     = alltrue([for rule in oci_core_security_list.dr.ingress_security_rules : rule.protocol == "1" || (rule.protocol == "6" && rule.tcp_options[0].min == 22 && rule.tcp_options[0].max == 22)])
    error_message = "The NAS may reach SSH only."
  }
  assert {
    condition     = oci_core_instance.dr.shape_config[0].ocpus == 1 && oci_core_instance.dr.shape_config[0].memory_in_gbs == 6 && tostring(oci_core_instance.dr.source_details[0].boot_volume_size_in_gbs) == "47" && oci_core_instance.dr.preserve_boot_volume == false
    error_message = "Check the machine and volume budget."
  }
}

run "reject_broad_source" {
  command = plan
  variables { nas_ip = "0.0.0.0/0" }
  expect_failures = [var.nas_ip]
}
