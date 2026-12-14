# Portfonia L3-d recovery drill (#918)

Rebuild Portfonia from the offsite backup on one disposable machine while the production VM and the Mac are treated as lost. The NAS drives every step. The owner accepts on the iPhone over Tailscale with the existing account. Paths, addresses, IDs and credentials come from the private DR_Exercise control document, never from this repository or chat.

Each live run needs the owner's approval at the time. If something breaks mid-run, stop and decide then.

## Offline checks

```sh
python -m unittest -v test_drill        # needs docker compose (config only)
export TF_DATA_DIR="$(mktemp -d)"
terraform -chdir=infra init -backend=false -lockfile=readonly
terraform -chdir=infra validate
terraform -chdir=infra test             # mock provider, no tenancy access
```

## Run

Write down the UTC start time (T0) before step 1.

1. **Machine (NAS).** Copy `infra/` to a fresh private directory. Create terraform.tfvars with region, run (dr-YYYYMMDD-NN), compartment, ad, image (Ubuntu 24.04 ARM), ssh_public_key and nas_ip (the NAS public IPv4). `terraform init -lockfile=readonly`, `terraform plan -out=create.plan`, review, `terraform apply create.plan`, `terraform output -json inventory`.
2. **Backup (NAS).** With the restic repository and password from the private controls, pick the latest snapshot and restore only the Portfonia database dump, its metadata and the application tree (including `.env`, excluding `.data/`) into a new temporary directory. Note the dump time from the metadata. Copy the application tree, the dump and this kit to the guest under /opt/drill over SSH, then delete the temporary directory.
3. **Guest setup.** Install Docker Engine with the Compose plugin and Tailscale from their official repositories. The owner creates a one-use, ephemeral, pre-approved auth key; join with `tailscale up --auth-key=file:KEYFILE --hostname=RUN --accept-dns=false`, then delete the key file.
4. **Restore (guest).** From the restored tree, run `bash /opt/drill/kit/drill.sh /opt/drill/portfonia.dump`. It builds the images, restores the dump into the empty database, checks the migration revisions without migrating, prints user and holding counts, starts only backend and frontend with paid, mail and service keys disabled, and checks `/api/health` (200) and anonymous `/api/holdings` (401). It ends with the address to open.
5. **Acceptance (iPhone).** With Tailscale on as usual, open the printed address in a private Safari tab, sign in with the existing account, check holdings and portfolio against what existed before the backup, then close the tab without pressing logout (logout signs out every device). Write down the acceptance time (T4).
6. **Teardown (NAS).** `tailscale logout` on the guest, then `terraform destroy` from the run directory, and confirm no resource tagged with the run ID remains.

Record: T0, T4, T4 − T0, dump time, data gap (T0 − dump time), counts, the restored commit if known, anything that failed. Check the tenancy cost report once afterwards; the expected increment is zero.
