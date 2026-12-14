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
  phone_ip       = "192.0.2.2"
}

run "bootstrap" {
  command = apply
  variables { install = true }
  assert {
    condition     = length(oci_core_security_list.dr.egress_security_rules) == 2
    error_message = "Expect temporary install access."
  }
}

run "sealed" {
  command = apply
  assert {
    condition     = length(oci_core_security_list.dr.egress_security_rules) == 0
    error_message = "Default must deny egress."
  }
  assert {
    condition     = toset([for rule in oci_core_security_list.dr.ingress_security_rules : rule.source if rule.protocol != "1"]) == toset(["192.0.2.1/32", "192.0.2.2/32"])
    error_message = "Only two specific hosts may connect."
  }
  assert {
    condition     = oci_core_instance.dr.shape_config[0].ocpus == 1 && oci_core_instance.dr.shape_config[0].memory_in_gbs == 6 && tostring(oci_core_instance.dr.source_details[0].boot_volume_size_in_gbs) == "47" && oci_core_instance.dr.preserve_boot_volume == false
    error_message = "Check the machine and volume budget."
  }
}

run "reject_broad_source" {
  command = plan
  variables { phone_ip = "0.0.0.0/0" }
  expect_failures = [var.phone_ip]
}
