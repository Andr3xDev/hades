# Base images are pinned: to upgrade, change the URL and the checksum together.
# overwrite = false skips the upstream size check, so a plan still works after
# the mirror prunes an old release. The checksum already pins the content.

# VM disks are created straight from this image through import_from.
# The "import" content type must be enabled on the storage.
resource "proxmox_download_file" "debian_13_cloud_image" {
  node_name    = local.node_name
  datastore_id = "hdd"
  content_type = "import"

  url                = "https://cloud.debian.org/images/cloud/trixie/20261217-2695/debian-13-genericcloud-amd64-20261217-2695.qcow2"
  checksum           = "95353a3ba8480eb3560ccbb6cff82738d9d0fb066cc30fff9ce8d6978468f8cb82d5b935b8f150d3f481f33dba62be6b2236e7a79111e33569762269867a2e42"
  checksum_algorithm = "sha512"
  overwrite          = false
}

resource "proxmox_download_file" "debian_13_lxc_template" {
  node_name    = local.node_name
  datastore_id = "hdd"
  content_type = "vztmpl"

  url                = "https://download.proxmox.com/images/system/debian-13-standard_13.6-1_amd64.tar.zst"
  checksum           = "4c0c27ca6ceab5ef0b84db57825a00f26157ef1854bafe97297813e1cbe8ecb8cc9c453cab6b3b0efe1ba193a50c47ece1e41d950e411b8730b835b71e9e754b"
  checksum_algorithm = "sha512"
  overwrite          = false
}
