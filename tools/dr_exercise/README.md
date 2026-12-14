# Portfonia L3-d rehearsal kit (#918)

**P1 only.** No Drive token, real login or production data. Run from a clean checkout of the reviewed revision. A separate owner decision is required for provisioning, the phone ingress exception and each run. No application deployment or change to standing backup jobs. The private DR_Exercise control document governs timing, identity, stop conditions and custody. No Mac is required. Keep all state, configuration, logs, plans, certs and private keys out of Git and chat.

## Which identity to use

| Run | Identity and data | Acceptance |
|---|---|---|
| Synthetic P1 (this kit) | Two disposable fixtures generated on the isolated guest. No platform signup, real credentials, Drive access or production data. | Both local witnesses and the negative checks in RUN.md. |
| Live L3-d (separate procedure) | The owner signs in to their existing account through the restored application using the original identity project. Do not create users or seed holdings. | Verify the existing mapping, decryption and pre-backup holdings, portfolio summary, available history and anonymous API denial. No cross-user test. |

Never use the P1 ledger's phone-both-pass gate, seed command, mock identity or network policy for live recovery. Before live use, validate the restricted upstream and a session-local logout with the restored SDK. The current default sign-out can invalidate the owner's other sessions. Do not trigger it without specific approval. Do not record personal data or session material.

## Before requesting the two-hour window

* Controller: Linux, Python 3.10+, SSH, OCI CLI, Terraform 1.12.2 and OCI provider 7.30.0. Use the existing authorized account profile on the NAS. Verify compartment, region, quota, billing, spare ARM capacity, available storage, no automatic backups or inherited production permissions, and a second way to reach the console from the phone. Reserve a new private run directory outside Git. Copy RUN.md there for evidence. Require a single writer.
* Phone: the phone already runs Tailscale for T3, so the guest joins the same tailnet and needs no second VPN, certificate or public inbound port. Verify T3 Connect reconnects with the Mac offline and independent OCI sign-in/MFA works from the phone. Record the approved NAS source IPv4 for SSH. Before T1 the owner creates one **ephemeral, pre-approved, single-use** auth key that expires within the window (a tag is optional; the guest firewall already blocks every guest-initiated tailnet connection) and delivers it through the private secret channel, never chat. Record the phone's own Tailscale IPv4 (`100.x`). From private controls, write blocked-derp (relay region IDs hosted on the Portfonia production VM, one per line) and, on the NAS, blocked-relay with every IPv4 of those regions from `tailscale debug derp-map`, one per line.
* Choose an unused run ID, a new SSH keypair and a current 24.04 ARM image with a 47 GB boot volume. Check 10.87.0.0/24 and 172.29.81.0/24 do not overlap local routes. No DNS changes. Keep a protected offline copy of IDs and deadlines on the phone. Arrange an independent operator alarm at cutoff and a second at release. If a permission, exit path or time estimate is missing, stop here.
* Offline checks from this directory with the backend virtualenv on PATH: Python, PyJWT, cryptography, restic 0.19.1, Docker Compose v2+, openssl and PG16 with pg_virtualenv. Use disposable credentials only.

```sh
python -m unittest -v test_dr
pg_virtualenv -t -v 16 bash test_postgres.sh
# Linux with user namespaces, iproute2, nft, Caddy and curl
bash test_routes.sh
export TF_DATA_DIR="$(mktemp -d)"
terraform -chdir=infra init -backend=false -lockfile=readonly
terraform -chdir=infra validate
terraform -chdir=infra test # mock provider, local state only
unset TF_DATA_DIR
```

## Controller sequence

Use UTC. Set KIT to this absolute directory and RUN to a fresh dr-YYYYMMDD-NN. In a private working directory, run the following **only after approval**. Reopen existing ledgers via status. Never retry T0, import an existing instance or recreate missing resources blindly. control.py records operator evidence, it cannot prove provider state.

```sh
umask 077
python "$KIT/control.py" "$RUN" T0 --confirm approved --approved-end "${APPROVED_RELEASE_EPOCH:?}"
python "$KIT/control.py" "$RUN" status
mkdir "$RUN/infra"
cp "$KIT/infra/main.tf" "$KIT/infra/.terraform.lock.hcl" "$RUN/infra/"
```

In the copied infra directory create terraform.tfvars with region (from private controls), run, compartment, ad, image, ssh_public_key (public text), and nas_ip (one IPv4 address without mask). Keep install at its default false. Set TF_DATA_DIR outside any shared state or use a fresh directory. Never reuse a workspace. Review every plan and the active provider profile. Do not use an auto-approval option.

```sh
terraform init -lockfile=readonly
terraform plan -var=install=true -out=create.plan
# Expect exactly six new resources, a single A1 1/6 and no replacement.
terraform apply create.plan
terraform output -json inventory
```

Copy IDs to the offline record immediately. On any error check work requests, tags and attached boot volumes even if no state was written. No parallel retry. Verify the guest host key independently. At T1 record inventory-copied. For subsequent stages run `python "$KIT/control.py" "$RUN" STAGE --confirm GATE` from the private parent. The status output gives the **original** epoch deadline. Never reset it. Use a matching per-run known_hosts with strict verification.

## Fresh guest only

Only on the disposable guest, install Docker Engine with Compose plugin, curl, iptables, nftables, Tailscale from its official package repository, python3-cryptography, python3-jwt, openssl and a 2 GiB swap file on the boot disk. Check free space and outbound rules. Copy a clean `git archive HEAD tools/dr_exercise backend frontend` from the reviewed commit into /opt/pfdr/source. Copy source/tools/dr_exercise/* into /opt/pfdr (not into source/frontend). Build sets mode 0644 on the non-secret fixture.py so the unprivileged API container can read the bind mount. Run from /opt/pfdr as root with umask 077 and a private directory. After independently verifying the instance ID against inventory, write only the run ID to /run/pfdr-target. A reboot invalidates this marker. Never put it on the NAS.

1. Copy blocked-derp, blocked-relay and the owner's one-use key (as ts.key, 0600) to /opt/pfdr and run `bash p1.sh join`. It blocks those relays and tailnet SSH before contacting Tailscale, checks every blocked region is fully covered (otherwise logs out and stops), joins as the run ID with DNS and routes refused, deletes the key and records the guest's Tailscale IPv4 in ts.ip. Then run `bash p1.sh build`. Record the image IDs, elapsed time and architecture. Keep one lightweight guest resource sampler from bootstrap onwards (set deadline to the original cutoff before invoking sample.py in a private sampling directory). Save stdout outside the guest at least at each stage. No data or secrets before sealing.
2. On the **controller**, plan again with install=false. Require only the removal of the temporary HTTP (TCP 80) egress rule. TCP 443 and UDP stay open at the security list because Tailscale needs them; the guest firewall restricts both to tailscaled. Apply that reviewed plan and verify the live list matches. Stop on drift. Never reopen installation access.
3. Copy the controller ledger file RUN/deadline as /opt/pfdr/controller.deadline over verified SSH. It reserves 20 minutes before the earlier of the approved release and T0+120 minutes. Check iptables and nft image rules, including any final INPUT reject. On the guest run `bash p1.sh seal EPOCH` with the exact close_by_utc_epoch. Check the normalized UTC calendar and inserted INPUT exceptions. Never flush the image rules. It creates one-use settings and installs a timer before filtering traffic. Confirm timer, firewall, that tailscaled is disabled for the next boot, that only tailscaled (and the resolver to the instance DNS) can leave the host, no outbound connectivity from a disposable app container (including metadata), that the blocked relay addresses are unreachable, and no public UI listeners. For a negative probe use connection-only tests, never fetch metadata or contact production. Confirm SSH still works. Record SEALED / outbound-denied with `--deadline EPOCH` matching the guest timer. Test disconnection by leaving the tunnel open after the synthetic checks, disconnecting SSH and waiting for the original timer. Allow enough time for confirmation and release. If the phone tests cannot finish first, mark incomplete. After expiry check the listener and peer are gone and reboot cannot reopen them. Use the independent phone console for takeover and cleanup. Never extend the run.
4. `bash p1.sh restore` creates a synthetic source on PG16, seeds A/B via ORM, dumps and restores to a separate empty target, compares migration heads and checks decrypted values with a read-only transaction. Stop on any failure. Record T2 / restore-matched. Never substitute a real archive or environment.
5. Put only the phone's Tailscale IPv4 in phone.ip. Run `bash p1.sh open`. The five application services are complemented by a temporary **loopback-only** Python identity fixture. Phone access is plain HTTP on the guest's Tailscale address: the app on port 80 and the fixture on 8443. Tailscale already encrypts the hop, so no certificate is created for or installed on the phone. The only certificate is the backend's internal issuer hop, generated on the guest and never copied out. No external identity provider is enabled.
6. Phone: keep Tailscale on as usual. Confirm T3 reconnects while Safari is open. Open http://GUEST-TS-IP/api/health and /login, and while a page is loading run `bash p1.sh path`: it requires an active phone peer and fails on a blocked relay. Record the printed path. Record T3 / http-healthy.
7. Use the disposable password in phone.password via the approved secret channel, never chat. Visit /login in private Safari. For a@example.com verify /portfolio, /holdings and /api/me and /api/holdings show only Exercise A (11 shares, USD 110). Refresh and log out. Clear site data and repeat for b@example.com, Exercise B (22, USD 220). Confirm the open script passed the direct anonymous holdings 401 and HTTP probes. After logout reload the protected page and verify return to login. Refresh revocation is verified separately in the fixture test. Safari redirect alone proves neither revocation nor a 401. Never paste response bodies. Record T4 / phone-both-pass only with both sets of evidence. This is synthetic recovery only.
8. Always close, even after interrupted setup. Stop phone access first with `bash p1.sh close`: it empties the phone allow-list (open phone sessions are cut too), logs the guest out of the tailnet (the ephemeral node disappears), stops the auth listener and removes the containers. If teardown fails it keeps the Compose inputs; run close again. Confirm the node no longer appears in the tailnet and clear Safari site data. On failure or loss of SSH revoke access and terminate from the controller/console without waiting for the guest; the ephemeral node then expires by itself. Record CLOSED / access-revoked. Never infer release from SSH failure.

## Reclamation and reconciliation

From this run's infra directory, check IDs against inventory and the phone record. Run `terraform plan -destroy -out=release.plan`, verify the exact run and no unrelated resource, then `terraform apply release.plan`. When state is missing, use the phone console to remove only verified new resources. Terminate instance **and delete its boot volume**, verify VNIC and temporary IP release, then remove subnet, route, gateway, security list and VCN. Compare pre/post resource lists including stray volumes, backups and partial requests. If the controller disappears, the phone owner takes over and the old writer stays stopped. Keep tracking failures through actual release. No bill wait on live infrastructure. Record T5 / zero-residue only after both cloud and device checks.

Save UTC checkpoints, transfer sizes, peak CPU, minimum free space/memory, swap peak, NIC counter deltas, abnormal exits, exact instance and volume lifetimes and deviations. Use `control.py RUN cost --cpu-seconds N --volume-seconds M` for provisioned units. Reconcile resource-level OCI Cost Reports after 24 hours including late corrections. Supply --bill FILE with attributed USD net amounts keyed by compute, storage, network and other. Omitted means unknown. Record shared unattributed charges separately, compare to the approved ceiling and close the accounting item only when reconciled.

## Boundaries before live recovery

This P1 kit cannot authorize production recovery. It tests a loopback upstream only. Original project login remains unimplemented: in a live run the browser and both application containers talk to the original identity project directly over its own public HTTPS, so no self-made certificate is needed there either. The order here applies only to synthetic data. Never reuse this identity fixture, keys or network rules in a live run.

## Selective retrieval (separate gate)

retrieve.py is for offline fixtures or separately authorized read-only staging. Run in the bounded private no-swap unit from the control document, with maintenance excluded. Supply RESTIC_REPOSITORY, RESTIC_PASSWORD_FILE and RCLONE_CONFIG through restricted paths. Export DR_SNAPSHOT_ROOT (absolute mirror path in the snapshot), DR_HOST, DR_TAG, DR_STAGE and DR_APP (relative to the mirror, including files/ and trailing slash) from the private inventory. Defaults select only the synthetic layout. During authorized preparation check a sample only. At live T1 pin the full ID of the latest eligible pre-T0 snapshot, inspect host/tag/time and manifest, then use fresh targets for --metadata, --code-list FILE (reviewed relative paths) and --dump NAME, each with --limit-mib. Confirm SHA-256 after SSH transfer before promoting any partial copy. It never exports the production environment. No real data belongs in P1. Deployment, live provider access and production recovery require a separate decision.
