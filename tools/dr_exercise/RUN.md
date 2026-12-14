# Synthetic P1 operator record

Copy to the private controller workspace outside source control. Record UTC in ISO 8601 and use one writer. Keep a protected offline copy of deadlines and the recovery inventory on the phone. Do not record credentials, user data, request bodies, state files or keys here.

Use this form only with generated A/B fixtures and mock authentication. Never create platform accounts for this test. For live recovery, use the private control document and the owner’s existing account.

## Decision before T0

- Run ID, reviewed revision, approvals, owner, operator, cleanup contact, approved start/end, cost ceiling and currency
- Region, compartment, availability domain, image, shape and storage, spare quota and monthly usage, predicted incremental charges, backup policy check
- Independent console sign-in and recovery authority, T3 reconnect over Tailscale, one-use ephemeral auth key ready, phone Tailscale IPv4, blocked relay region IDs, fixed SSH source, no route conflict
- Cold build and recovery time budget, timer and two independent alarms, evidence directory, previous run residue check

Any missing decision blocks T0. Stop verification at the earlier of the approved cutoff and minute 100. Stop immediately on unexpected traffic, isolation loss, budget risk, data mismatch or loss of the recovery path. Allow 20 minutes for cleanup within the approved window. Keep recording overruns.

## Event log

| Check | Expected | Actual and UTC | Private evidence reference |
|---|---|---|---|
| T0 | New ledger and both alarms set before creation | | |
| T1 | Exact new IDs copied off host, guest key checked, synthetic input pinned | | |
| Build | ARM image IDs, install and build seconds, memory and storage fit | | |
| SEALED | Only tailscaled leaves the host, blocked relays unreachable, no container egress or metadata, SSH works, tailscaled disabled for reboot, absolute timer active | | |
| T2 | Empty target, PG16 restore, revisions match, two decrypted witnesses | | |
| T3 | Phone peer path (direct or allowed relay), T3 reconnection, HTTP health | | |
| T4 | Fixture A sees only A, fixture B only B, no anonymous access, logout verified | | |
| CLOSED | Automatic or manual cutoff, phone allow-list empty, node gone from the tailnet, no listeners | | |
| T5 | Verified zero residue independently, phone cleanup complete | | |

Record disconnect, timer expiry, reboot and phone takeover separately. Mark any omitted test as unverified. A failed run must still reach cleanup. Attach discrepancies, responsible person and retest date.

## Inventory and cost

Record request IDs, instance, boot volume, VNIC, IP, subnet, route, gateway, security list, VCN and any unexpected resources. For each, keep creation and confirmed release UTC and evidence of independent reconciliation. Record peak CPU, memory and swap, minimum free disk, transfer sizes, network deltas and sampler gaps.

Record instance and boot volume seconds, OCPU-hours, memory GB-hours and storage GB-hours. Keep estimated cost separate from observed compute, storage, network and other USD, shared costs, missing attribution and corrections. Check again after 24 hours. Record reconciliation owner and closure time. Do not keep resources to await the bill.
