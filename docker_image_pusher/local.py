"""Local Docker execution mode, suited for hosts with Docker installed (e.g. eraze).

Uses the same manifest parsing as the GitHub Actions workflow, so target image
names are identical in both modes.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import List, Sequence

from .core import ImageSpec, target_image


@dataclass
class Config:
    registry: str
    namespace: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            registry=os.environ.get("ALIYUN_REGISTRY", "").strip(),
            namespace=os.environ.get("ALIYUN_NAME_SPACE", "").strip(),
            user=os.environ.get("ALIYUN_REGISTRY_USER", "").strip(),
            password=os.environ.get("ALIYUN_REGISTRY_PASSWORD", ""),
        )

    def missing(self) -> List[str]:
        return [
            name
            for name, value in (
                ("ALIYUN_REGISTRY", self.registry),
                ("ALIYUN_NAME_SPACE", self.namespace),
                ("ALIYUN_REGISTRY_USER", self.user),
                ("ALIYUN_REGISTRY_PASSWORD", self.password),
            )
            if not value
        ]


def docker_login(
    registry: str,
    user: str,
    password: str,
    attempts: int = 3,
    retry_delay: int = 10,
) -> tuple:
    """Log in to the registry with retries; password is passed via stdin."""
    last_error = ""
    for attempt in range(1, attempts + 1):
        proc = subprocess.run(
            ["docker", "login", "--username", user, "--password-stdin", registry],
            input=password,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
        if proc.returncode == 0:
            return True, ""
        last_error = (proc.stderr or proc.stdout).strip()
        if attempt < attempts:
            time.sleep(retry_delay)
    return False, last_error


def _extract_digest(output: str) -> str:
    match = re.search(r"digest:\s*(sha256:[0-9a-f]+)", output)
    return match.group(1) if match else ""


def sync_spec(
    spec: ImageSpec,
    registry: str = "",
    namespace: str = "",
    dry_run: bool = False,
) -> dict:
    """Pull, tag, push and clean up one image; return a structured result."""
    target = target_image(spec, registry, namespace)
    result = {
        "source": spec.raw,
        "target": target,
        "status": "dry_run" if dry_run else "ok",
        "digest": "",
        "error": "",
    }
    if dry_run:
        return result

    steps = (
        ("pull", ["docker", "pull", spec.raw]),
        ("tag", ["docker", "tag", spec.image, target]),
        ("push", ["docker", "push", target]),
    )
    for step, cmd in steps:
        proc = subprocess.run(
            cmd, text=True, encoding="utf-8", errors="replace", capture_output=True
        )
        if proc.returncode != 0:
            result["status"] = "failed"
            result["error"] = f"{step}: {(proc.stderr or proc.stdout).strip()}"
            return result
        if step == "push":
            result["digest"] = _extract_digest(proc.stdout)

    for ref in (spec.image, target):
        subprocess.run(["docker", "rmi", ref], text=True, capture_output=True)
    return result


def sync_local(
    specs: Sequence[ImageSpec],
    config: Config,
    dry_run: bool = False,
    login: bool = True,
) -> List[dict]:
    """Log in once and sync all specs, continuing past individual failures."""
    if not dry_run and login:
        ok, error = docker_login(config.registry, config.user, config.password)
        if not ok:
            return [
                {
                    "source": spec.raw,
                    "target": target_image(spec, config.registry, config.namespace),
                    "status": "failed",
                    "digest": "",
                    "error": f"login: {error}",
                }
                for spec in specs
            ]
    return [
        sync_spec(spec, config.registry, config.namespace, dry_run=dry_run)
        for spec in specs
    ]
