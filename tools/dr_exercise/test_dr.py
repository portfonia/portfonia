import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import jwt

from control import advance, costs, report
from identity import ISSUER, handle, sessions
from prepare import prepare
from retrieve import BASE, META, check_staging, freshness, retrieve, safe, verify


class Exercise(unittest.TestCase):
    def test_cutoff_and_abort(self) -> None:
        history = [{"stage": "T0", "at": 100}]
        with self.assertRaises(ValueError):
            advance(history, "T4", 110)
        with self.assertRaises(ValueError):
            advance(history, "T1", 6100)
        advance(history, "CLOSED", 6101)
        history.append({"stage": "CLOSED", "at": 6101})
        advance(history, "T5", 7350)
        history.append({"stage": "T5", "at": 7350})
        result = report(history, 7500)
        self.assertIsNone(result["synthetic_recovery_s"])
        self.assertEqual(result["overrun_s"], 50)

    def test_approved_end_and_deadline(self) -> None:
        script = str(Path(__file__).with_name("control.py"))
        import time
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "dr-20261214-01"
            end = int(time.time()) + 3600

            def record(stage: str, gate: str, *args: str) -> int:
                return subprocess.run(
                    [
                        sys.executable,
                        script,
                        str(target),
                        stage,
                        "--confirm",
                        gate,
                        *args,
                    ],
                    capture_output=True,
                ).returncode

            self.assertNotEqual(record("T0", "wrong", "--approved-end", str(end)), 0)
            self.assertFalse(target.exists())
            self.assertEqual(record("T0", "approved", "--approved-end", str(end)), 0)
            self.assertEqual(int((target / "deadline").read_text()), end - 1200)
            self.assertEqual(record("T1", "inventory-copied"), 0)
            self.assertNotEqual(
                record("SEALED", "outbound-denied", "--deadline", str(end)), 0
            )
            self.assertEqual(
                record("SEALED", "outbound-denied", "--deadline", str(end - 1200)), 0
            )

    def test_staging_and_time(self) -> None:
        now = datetime(2026, 1, 2, tzinfo=timezone.utc)
        freshness("2026-01-01T11:00:00.123456789Z", now)
        with self.assertRaises(ValueError):
            freshness("2026-01-03T11:00:00Z", now)
        with self.assertRaises(ValueError):
            check_staging(Path("/"))

    def test_no_bill_is_unknown(self) -> None:
        self.assertIsNone(costs(3600, 7200, None)["net_usd"])
        with tempfile.TemporaryDirectory() as d:
            bill = Path(d) / "bill"
            bill.write_text('{"compute":"0.02","storage":0,"other":0,"network":"0.01"}')
            self.assertEqual(costs(3600, 7200, bill)["net_usd"], "0.03")

    def test_paths(self) -> None:
        for name in ["/foo", "../.env", "backend/../secret", "abc\\def"]:
            with self.assertRaises(ValueError):
                safe(name)

    def test_synthetic_identity(self) -> None:
        login = "/auth/v1/token?grant_type=password"
        refresh = "/auth/v1/token?grant_type=refresh_token"
        pwd = "fixture"

        def request(email: str) -> dict[str, object]:
            status, result = handle(
                "POST", login, dict(email=email, password=pwd), "", pwd
            )
            self.assertEqual(status, 200)
            assert isinstance(result, dict)
            return result

        first = request("a@example.com")
        other = request("b@example.com")
        _, keys = handle("GET", "/auth/v1/.well-known/jwks.json", {}, "", pwd)
        assert isinstance(keys, dict)
        key = jwt.PyJWK(keys["keys"][0]).key
        claims = jwt.decode(
            str(first["access_token"]),
            key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience="authenticated",
        )
        self.assertTrue(claims["amr"] and claims["session_id"])
        self.assertEqual(handle("GET", "/auth/v1/user", {}, "", pwd)[0], 401)
        self.assertEqual(handle("POST", login + "&extra=x", {}, "", pwd)[0], 403)
        self.assertEqual(handle("POST", "/auth/v1/recover", {}, "", pwd)[0], 403)
        self.assertEqual(
            handle(
                "POST",
                "/auth/v1/logout?scope=global",
                {},
                "Bearer " + str(first["access_token"]),
                pwd,
            )[0],
            204,
        )
        self.assertNotIn(first["refresh_token"], sessions)
        self.assertEqual(
            handle(
                "POST", refresh, {"refresh_token": str(first["refresh_token"])}, "", pwd
            )[0],
            400,
        )
        self.assertEqual(
            handle(
                "POST", refresh, {"refresh_token": str(other["refresh_token"])}, "", pwd
            )[0],
            200,
        )

    def test_tls_and_compose(self) -> None:
        import os
        import time

        original = Path.cwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                prepare("dr-20261214-01", int(time.time()) + 300)
                for kind, root, flag, name in [
                    ("edge", "phone", "-verify_ip", "10.77.88.1"),
                    ("issuer", "issuer", "-verify_hostname", "issuer.dr.test"),
                ]:
                    chain = f"tls/{kind}.crt"
                    args = [
                        "openssl",
                        "verify",
                        "-CAfile",
                        root + ".pem",
                        "-untrusted",
                        chain,
                        flag,
                    ]
                    subprocess.run([*args, name, chain], check=True)
                    wrong = "10.77.88.9" if kind == "edge" else "wrong.invalid"
                    self.assertNotEqual(
                        subprocess.run(
                            [*args, wrong, chain], capture_output=True
                        ).returncode,
                        0,
                    )
                Path("compose.dr.yml").write_bytes(
                    (original / "compose.dr.yml").read_bytes()
                )
                names = subprocess.check_output(
                    [
                        "docker",
                        "compose",
                        "--env-file",
                        "dr.env",
                        "-f",
                        "compose.dr.yml",
                        "config",
                        "--services",
                    ],
                    text=True,
                )
                self.assertEqual(
                    set(names.split()),
                    {"postgres", "redis", "backend", "frontend", "caddy"},
                )
            finally:
                os.chdir(original)

    def test_encrypted_batch(self) -> None:
        import os
        import secrets

        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            root = d / BASE[1:]
            for path in META:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
            data = b"PGDMP" + secrets.token_bytes(8192)
            dump = "db/sample.dump"
            (root / dump).write_bytes(data)
            (root / "db/ignore").write_bytes(b"unrelated")
            git = b"$ command\n# exit 0\nexample"
            (root / META[2]).write_bytes(git)
            (root / META[1]).write_text(
                json.dumps(
                    dict(
                        generated_at=now.isoformat(),
                        files={
                            "commands/portfonia-git.txt": [
                                len(git),
                                hashlib.sha256(git).hexdigest(),
                            ]
                        },
                    )
                )
            )
            (root / META[0]).write_text(
                json.dumps(
                    dict(
                        object="sample.dump",
                        size_bytes=len(data),
                        time_created=now.isoformat(),
                        md5=base64.b64encode(
                            hashlib.md5(data, usedforsecurity=False).digest()
                        ).decode(),
                    )
                )
            )
            code = "frontend/[id]/page.tsx"
            (root / code).parent.mkdir(parents=True)
            (root / code).write_text("synthetic")
            with patch.dict(
                os.environ,
                {
                    "RESTIC_PASSWORD": secrets.token_hex(),
                    "RESTIC_REPOSITORY": str(d / "repo"),
                    "RESTIC_CACHE_DIR": str(d / "cache"),
                },
            ):
                subprocess.run(["restic", "init", "--quiet"], check=True, cwd=d)
                out = subprocess.check_output(
                    [
                        "restic",
                        "backup",
                        "--host",
                        "exercise-host",
                        "--tag",
                        "exercise-tag",
                        "--json",
                        BASE[1:],
                    ],
                    cwd=d,
                )
                sid = json.loads(out.splitlines()[-1])["snapshot_id"]
                with self.assertRaises(ValueError):
                    retrieve(sid, d / "small", [code], 1, datetime.now(timezone.utc))
                retrieve(
                    sid,
                    d / "out",
                    [*META, dump, code],
                    1024**2,
                    datetime.now(timezone.utc),
                )
                self.assertFalse((d / "out/db/ignore").exists())
                (d / "out" / dump).write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                with self.assertRaises(ValueError):
                    verify(d / "out", now)


if __name__ == "__main__":
    unittest.main()
