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

run "guest" {
  command = apply
  assert {
    condition     = [for r in oci_core_security_list.dr.ingress_security_rules : [r.protocol, r.source, r.tcp_options[0].min, r.tcp_options[0].max] if r.protocol != "1"] == [["6", "192.0.2.1/32", 22, 22]]
    error_message = "Only the NAS may reach SSH; the phone arrives over Tailscale."
  }
  assert {
    condition     = oci_core_instance.dr.shape_config[0].ocpus == 1 && oci_core_instance.dr.shape_config[0].memory_in_gbs == 6 && tostring(oci_core_instance.dr.source_details[0].boot_volume_size_in_gbs) == "47" && oci_core_instance.dr.preserve_boot_volume == false
    error_message = "One A1 1/6 with a 47 GB boot volume deleted on terminate."
  }
  assert {
    condition     = length(oci_core_security_list.dr.egress_security_rules) == 1 && one(oci_core_security_list.dr.egress_security_rules).protocol == "all"
    error_message = "Outbound stays open: no egress sealing."
  }
}

run "reject_broad_source" {
  command = plan
  variables { nas_ip = "0.0.0.0/0" }
  expect_failures = [var.nas_ip]
}
