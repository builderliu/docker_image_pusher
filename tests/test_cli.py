import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docker_image_pusher.cli import main  # noqa: E402
from docker_image_pusher.core import active_lines, parse_manifest, target_image  # noqa: E402


def run_cli(*argv, env=None):
    proc = subprocess.run(
        [sys.executable, "-m", "docker_image_pusher", *argv],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
    )
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else None


class ParseManifestTest(unittest.TestCase):
    def test_comments_platform_digest_and_duplicates(self):
        lines = [
            "# comment",
            "",
            "alpine",
            "--platform=linux/arm64 xiaoyaliu/alist",
            "--platform linux/amd64 xhofe/alist:latest",
            "docker.io/valkey/valkey:9@sha256:" + "a" * 64,
            "ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0@sha256:" + "b" * 64,
        ]
        specs = parse_manifest(lines)
        self.assertEqual(len(specs), 5)
        self.assertEqual(specs[0].target_name, "alpine")
        self.assertEqual(specs[1].platform, "linux/arm64")
        # alist under two namespaces -> both get namespace prefix
        self.assertEqual(specs[1].target_name, "linux_arm64_xiaoyaliu_alist")
        self.assertEqual(specs[2].target_name, "linux_amd64_xhofe_alist:latest")
        self.assertEqual(specs[3].digest, "sha256:" + "a" * 64)
        self.assertEqual(specs[3].target_name, "valkey:9")
        self.assertEqual(specs[4].target_name, "postgres:14-vectorchord0.4.3-pgvectors0.2.0")

    def test_three_part_private_registry(self):
        specs = parse_manifest(["k8s.gcr.io/kube-state-metrics/kube-state-metrics:v2.0.0"])
        self.assertEqual(specs[0].namespace, "kube-state-metrics")
        self.assertEqual(specs[0].target_name, "kube-state-metrics:v2.0.0")

    def test_target_image(self):
        spec = parse_manifest(["nginx:alpine"])[0]
        self.assertEqual(
            target_image(spec, "registry.cn-shanghai.aliyuncs.com", "lgn"),
            "registry.cn-shanghai.aliyuncs.com/lgn/nginx:alpine",
        )

    def test_active_lines(self):
        self.assertEqual(active_lines("# a\n\n  # b\nnginx\n"), ["nginx"])


class CliTest(unittest.TestCase):
    def test_help(self):
        code, data = run_cli("help")
        self.assertEqual(code, 0)
        self.assertIn("commands", data)
        self.assertEqual(set(data["commands"]), {"help", "list", "validate", "add", "sync", "status"})
        self.assertIn("ALIYUN_REGISTRY", data["environment"])
        self.assertIn("0", data["exit_codes"])

        code, detail = run_cli("help", "sync")
        self.assertEqual(code, 0)
        self.assertEqual(detail["name"], "sync")
        self.assertIn("--dry-run", detail["arguments"])

        code, err = run_cli("help", "nope")
        self.assertEqual(code, 2)
        self.assertIn("unknown command", err["error"])

    def test_list_real_manifest(self):
        code, data = run_cli("list", "--registry", "registry.cn-shanghai.aliyuncs.com", "--namespace", "lgn")
        self.assertEqual(code, 0)
        self.assertIsInstance(data, list)
        self.assertTrue(any(item["target_name"] == "immich-server:v3" for item in data))
        self.assertTrue(
            any(
                item["target"] == "registry.cn-shanghai.aliyuncs.com/lgn/valkey:9"
                for item in data
            )
        )

    def test_validate(self):
        code, data = run_cli("validate", "nginx:alpine", "--platform=linux/arm64 alpine")
        self.assertEqual(code, 0)
        self.assertEqual([item["target_name"] for item in data], ["nginx:alpine", "linux_arm64_alpine"])

    def test_add_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "images.txt"
            manifest.write_text("# header\nnginx:alpine\n", encoding="utf-8")
            code, data = run_cli("add", "--manifest", str(manifest), "nginx:alpine", "redis:7")
            self.assertEqual(code, 0)
            self.assertEqual(data["added"], ["redis:7"])
            self.assertEqual(data["skipped"], ["nginx:alpine"])
            self.assertEqual(active_lines(manifest.read_text(encoding="utf-8")), ["nginx:alpine", "redis:7"])

    def test_sync_dry_run(self):
        code, data = run_cli("sync", "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(data["dry_run"])
        self.assertTrue(data["manifest"].endswith("images.txt"))
        self.assertIn(data["action"], ("commit_and_push", "push", "workflow_dispatch"))

    def test_sync_local_dry_run(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ALIYUN_")}
        code, data = run_cli(
            "sync", "--local", "--dry-run",
            "--image", "nginx:alpine",
            "--registry", "registry.cn-shanghai.aliyuncs.com",
            "--namespace", "lgn",
            env=env,
        )
        self.assertEqual(code, 0)
        self.assertTrue(data["local"])
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["results"][0]["status"], "dry_run")
        self.assertEqual(
            data["results"][0]["target"],
            "registry.cn-shanghai.aliyuncs.com/lgn/nginx:alpine",
        )

    def test_sync_local_missing_config(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ALIYUN_")}
        code, data = run_cli("sync", "--local", "--image", "nginx:alpine", env=env)
        self.assertEqual(code, 2)
        self.assertIn("ALIYUN_REGISTRY", data["missing"])

    def test_status(self):
        code, data = run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("id", data)
        self.assertIn("status", data)


if __name__ == "__main__":
    unittest.main()
