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


def put(name: str, data: bytes, mode: int = 0o600) -> None:
    with Path(name).open("xb") as f:
        f.write(data)
    os.chmod(name, mode)


def certs(name: str, deadline: int) -> None:
    start = datetime.fromtimestamp(time.time() - 30, timezone.utc)
    end = datetime.fromtimestamp(deadline, timezone.utc)
    label = "phone" if name == "edge" else "issuer"
    names: list[x509.GeneralName]
    constraints: list[x509.GeneralName]
    if label == "phone":
        names = [x509.IPAddress(ip_address(ip)) for ip in ("10.77.88.1", "10.77.88.3")]
        constraints = [
            x509.IPAddress(ip_network(ip)) for ip in ("10.77.88.1/32", "10.77.88.3/32")
        ]
    else:
        names = [x509.DNSName("issuer.dr.test")]
        constraints = [x509.DNSName("issuer.dr.test")]
    chain = []
    parent = None
    signer = None
    for depth in (2, 1, 0):
        key = ec.generate_private_key(ec.SECP256R1())
        cn = f"DR {label} {depth} {secrets.token_hex(4)}"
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
                x509.NameConstraints(constraints, None), True
            )
        if depth == 0:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(names), False
            ).add_extension(
                x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False
            )
        certificate = builder.sign(signer or key, hashes.SHA256())
        chain.append(certificate.public_bytes(serialization.Encoding.PEM))
        if depth == 2 and label == "phone":
            put("phone.cer", certificate.public_bytes(serialization.Encoding.DER))
        parent, signer = subject, key
    put(label + ".pem", chain[0], 0o644)
    put("tls/" + name + ".crt", chain[2] + chain[1])
    # Only leaf keys are serialized.
    put(
        "tls/" + name + ".key",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def prepare(run: str, deadline: int) -> None:
    if (
        not re.fullmatch("dr-[0-9]{8}-[0-9]{2}", run)
        or not time.time() < deadline <= time.time() + 6000
    ):
        raise ValueError("Invalid run or cutoff")
    os.umask(0o077)
    Path("tls").mkdir(mode=0o700)
    certs("edge", deadline)
    certs("issuer", deadline)
    put("deadline", str(deadline).encode())
    put("dr.env", f"DR_RUN={run}\nDB_PASSWORD={secrets.token_hex(24)}\n".encode())
    put("phone.password", secrets.token_urlsafe(16).encode())
    put(
        "subjects.json",
        json.dumps({f"{k}@example.com": str(uuid4()) for k in "ab"}).encode(),
    )
    settings = {
        "APP_ENV": "p1",
        "APP_SECRET_KEY": secrets.token_hex(32),
        "APP_BASE_URL": "https://10.77.88.1",
        "FRONTEND_URL": "https://10.77.88.1",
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
    prepare(sys.argv[1], int(sys.argv[2]))
