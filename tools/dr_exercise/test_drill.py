"""Offline checks of the merged drill compose configuration."""

import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any
import unittest

KIT = Path(__file__).resolve().parent
REPO = KIT.parents[1]
TS_IP = "100.64.0.10"
PLACEHOLDERS = (
    "OPENROUTER_API_KEY",
    "TAVILY_API_KEY",
    "PARALLEL_API_KEY",
    "EXA_API_KEY",
    "RESEND_API_KEY",
    "RESEND_ALL_ACCESS_API_KEY",
    "PADDLE_WEBHOOK_SECRET",
    "GITHUB_TOKEN",
    "SUPABASE_SERVICE_ROLE_KEY",
)


class Drill(unittest.TestCase):
    def config(self) -> dict[str, Any]:
        # Same layout as the guest: repository compose and .env side by side.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "docker-compose.yml").write_bytes(
                (REPO / "docker-compose.yml").read_bytes()
            )
            (root / ".env").write_text(
                "DB_PASSWORD=x\nSUPABASE_ANON_KEY=anon\n"
                "SUPABASE_PROJECT_HOST=ref.example.invalid\n"
                "SUPABASE_URL=https://ref.example.invalid\n"
                "OPENROUTER_API_KEY=real\n"
            )
            out = subprocess.check_output(
                ["docker", "compose", "-f", "docker-compose.yml"]
                + ["-f", str(KIT / "compose.drill.yml"), "config", "--format", "json"],
                cwd=root,
                text=True,
                env={"PATH": "/usr/bin:/bin", "HOME": d, "DRILL_TS_IP": TS_IP},
            )
        services: dict[str, Any] = json.loads(out)["services"]
        return services

    def test_frontend_only_on_tailscale_address(self) -> None:
        web = self.config()["frontend"]
        self.assertEqual(
            [(p["host_ip"], p["published"], p["target"]) for p in web["ports"]],
            [(TS_IP, "80", 3000)],
        )
        args = web["build"]["args"]
        self.assertEqual(
            args["NEXT_PUBLIC_SUPABASE_URL"], "https://ref.example.invalid"
        )

    def test_backend_points_at_drill_and_disables_side_effects(self) -> None:
        env = self.config()["backend"]["environment"]
        self.assertEqual(env["APP_BASE_URL"], f"http://{TS_IP}")
        self.assertEqual(env["FRONTEND_URL"], f"http://{TS_IP}")
        for key in PLACEHOLDERS:
            self.assertEqual(env[key], "disabled", key)
        # Settings checks the Paddle key prefix; empty disables the client.
        self.assertEqual(env["PADDLE_API_KEY"], "")


if __name__ == "__main__":
    unittest.main()
