"""Create single-run P1 settings. Never read a deployment environment."""

from datetime import datetime, timezone
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from uuid import uuid4

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


# Tailscale CGNAT range. The guest address comes from `tailscale ip -4`.
TAILNET = ip_network("100.64.0.0/10")


def put(name: str, data: bytes, mode: int = 0o600) -> None:
    with Path(name).open("xb") as f:
        f.write(data)
    os.chmod(name, mode)


def issuer_cert(deadline: int) -> None:
    """Backend-only TLS for the synthetic issuer hop. Never sent to the phone.

    The API settings require an https SUPABASE_URL, so the loopback identity
    fixture needs a certificate inside the guest. The phone and browser use
    plain HTTP over Tailscale and trust nothing new.
    """
    start = datetime.fromtimestamp(time.time() - 30, timezone.utc)
    end = datetime.fromtimestamp(deadline, timezone.utc)
    chain = []
    parent = None
    signer = None
    for depth in (2, 1, 0):
        key = ec.generate_private_key(ec.SECP256R1())
        cn = f"DR issuer {depth} {secrets.token_hex(4)}"
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)])
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(parent or subject)
            .serial_number(x509.random_serial_number())
            .public_key(key.public_key())
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(
                x509.BasicConstraints(depth > 0, depth - 1 if depth else None), True
            )
            .add_extension(
                x509.KeyUsage(
                    True, False, False, False, False, depth > 0, depth > 0, False, False
                ),
                True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    (signer or key).public_key()
                ),
                False,
            )
        )
        if depth == 1:
            builder = builder.add_extension(
                x509.NameConstraints([x509.DNSName("issuer.dr.test")], None), True
            )
        if depth == 0:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("issuer.dr.test")]), False
            ).add_extension(
                x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False
            )
        certificate = builder.sign(signer or key, hashes.SHA256())
        chain.append(certificate.public_bytes(serialization.Encoding.PEM))
        parent, signer = subject, key
    put("issuer.pem", chain[0], 0o644)
    put("tls/issuer.crt", chain[2] + chain[1])
    # Only the leaf key is serialized.
    put(
        "tls/issuer.key",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def prepare(run: str, deadline: int, ts_ip: str) -> None:
    if (
        not re.fullmatch("dr-[0-9]{8}-[0-9]{2}", run)
        or not time.time() < deadline <= time.time() + 6000
        or ip_address(ts_ip) not in TAILNET
    ):
        raise ValueError("Invalid run, cutoff or Tailscale address")
    os.umask(0o077)
    Path("tls").mkdir(mode=0o700)
    issuer_cert(deadline)
    put("deadline", str(deadline).encode())
    put(
        "dr.env",
        f"DR_RUN={run}\nDR_TS_IP={ts_ip}\nDB_PASSWORD={secrets.token_hex(24)}\n".encode(),
    )
    put("phone.password", secrets.token_urlsafe(16).encode())
    put(
        "subjects.json",
        json.dumps({f"{k}@example.com": str(uuid4()) for k in "ab"}).encode(),
    )
    settings = {
        "APP_ENV": "p1",
        "APP_SECRET_KEY": secrets.token_hex(32),
        "APP_BASE_URL": f"http://{ts_ip}",
        "FRONTEND_URL": f"http://{ts_ip}",
        "OPENROUTER_API_KEY": "disabled",
        "TAVILY_API_KEY": "disabled",
        "RESEND_API_KEY": "disabled",
        "PRIMARY_LLM_MODEL": "disabled",
        "LOW_COST_LLM_MODEL": "disabled",
        "EMAIL_FROM": "p1@example.com",
        "EMAIL_REPLY_TO": "p1@example.com",
        "ADMIN_ID": str(uuid4()),
        "DEV_USER_EMAIL": "unused@example.com",
        "ADMIN_API_TOKEN": secrets.token_hex(24),
        "HOLDINGS_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "SUPABASE_ANON_KEY": "synthetic",
        "SUPABASE_SERVICE_ROLE_KEY": "invalid",
    }
    put("api.env", "".join(f"{k}={v}\n" for k, v in settings.items()).encode())


if __name__ == "__main__":
    prepare(sys.argv[1], int(sys.argv[2]), sys.argv[3])
