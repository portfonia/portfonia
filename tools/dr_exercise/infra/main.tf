terraform {
  required_version = ">= 1.9, < 2"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "= 7.30.0"
    }
  }
}
variable "region" { type = string }
provider "oci" {
  region = var.region
}
variable "run" {
  type = string
  validation {
    condition     = can(regex("^dr-[0-9]{8}-[0-9]{2}$", var.run))
    error_message = "Use dr-YYYYMMDD-NN."
  }
}
variable "compartment" { type = string }
variable "ad" { type = string }
variable "image" { type = string }
variable "ssh_public_key" { type = string }
variable "nas_ip" {
  type = string
  validation {
    condition     = can(cidrnetmask(format("%s/32", var.nas_ip)))
    error_message = "One NAS IPv4 address required."
  }
}
variable "phone_ip" {
  type = string
  validation {
    condition     = can(cidrnetmask(format("%s/32", var.phone_ip)))
    error_message = "One phone UDP source IPv4 required."
  }
}
variable "install" {
  type    = bool
  default = false
}
locals {
  tags = { DRExerciseId = var.run }
}
resource "oci_core_vcn" "dr" {
  compartment_id = var.compartment
  display_name   = var.run
  cidr_blocks    = ["10.87.0.0/24"]
  freeform_tags  = local.tags
}
resource "oci_core_internet_gateway" "dr" {
  compartment_id = var.compartment
  vcn_id         = oci_core_vcn.dr.id
  display_name   = var.run
  freeform_tags  = local.tags
  enabled        = true
}
resource "oci_core_route_table" "dr" {
  compartment_id = var.compartment
  vcn_id         = oci_core_vcn.dr.id
  display_name   = var.run
  freeform_tags  = local.tags
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.dr.id
  }
}
resource "oci_core_security_list" "dr" {
  compartment_id = var.compartment
  vcn_id         = oci_core_vcn.dr.id
  display_name   = var.run
  freeform_tags  = local.tags
  ingress_security_rules {
    protocol = "6"
    source   = format("%s/32", var.nas_ip)
    tcp_options {
      min = 22
      max = 22
    }
  }
  ingress_security_rules {
    protocol = "17"
    source   = format("%s/32", var.phone_ip)
    udp_options {
      min = 51820
      max = 51820
    }
  }
  # IPv4 path MTU feedback only. No echo or additional transport services.
  ingress_security_rules {
    protocol = "1"
    source   = "0.0.0.0/0"
    icmp_options {
      type = 3
      code = 4
    }
  }
  dynamic "egress_security_rules" {
    for_each = var.install ? [80, 443] : []
    content {
      protocol    = "6"
      destination = "0.0.0.0/0"
      tcp_options {
        min = egress_security_rules.value
        max = egress_security_rules.value
      }
    }
  }
}
resource "oci_core_subnet" "dr" {
  compartment_id    = var.compartment
  vcn_id            = oci_core_vcn.dr.id
  cidr_block        = "10.87.0.0/24"
  route_table_id    = oci_core_route_table.dr.id
  security_list_ids = [oci_core_security_list.dr.id]
  display_name      = var.run
  freeform_tags     = local.tags
}
resource "oci_core_instance" "dr" {
  availability_domain = var.ad
  compartment_id      = var.compartment
  display_name        = var.run
  freeform_tags       = local.tags
  shape               = "VM.Standard.A1.Flex"
  shape_config {
    ocpus         = 1
    memory_in_gbs = 6
  }
  source_details {
    source_type             = "image"
    source_id               = var.image
    boot_volume_size_in_gbs = 47
  }
  preserve_boot_volume = false
  create_vnic_details {
    subnet_id        = oci_core_subnet.dr.id
    assign_public_ip = true
    freeform_tags    = local.tags
  }
  instance_options { are_legacy_imds_endpoints_disabled = true }
  metadata = { ssh_authorized_keys = trimspace(var.ssh_public_key) }
}
output "inventory" {
  value = {
    run      = var.run
    instance = oci_core_instance.dr.id
    boot     = oci_core_instance.dr.boot_volume_id
    ip       = oci_core_instance.dr.public_ip
    vcn      = oci_core_vcn.dr.id
    subnet   = oci_core_subnet.dr.id
    gateway  = oci_core_internet_gateway.dr.id
    route    = oci_core_route_table.dr.id
    rules    = oci_core_security_list.dr.id
    install  = var.install
  }
}
