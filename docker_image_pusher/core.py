"""Core logic for parsing image manifests and syncing images to Aliyun.

This mirrors the shell logic in .github/workflows/docker.yaml so local CLI runs
and GitHub Actions produce identical target image names.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence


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


@dataclass
class ImageSpec:
    raw: str
    image: str
    source: str
    digest: str
    platform: str
    namespace: str
    image_name: str
    image_name_tag: str
    target_name: str

    def to_dict(self, registry: str = "", namespace: str = "") -> dict:
        return {
            "raw": self.raw,
            "image": self.image,
            "platform": self.platform,
            "namespace": self.namespace,
            "digest": self.digest,
            "target": target_image(self, registry, namespace),
            "target_name": self.target_name,
        }


def active_lines(text: str) -> List[str]:
    """Return non-empty, non-comment lines from manifest text."""
    return [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def read_manifest(path: str = "images.txt") -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _split_line(line: str) -> tuple:
    """Return (image_ref, platform) from a manifest line."""
    tokens = line.split()
    if not tokens:
        return "", ""
    image = tokens[-1]
    platform = ""
    for index, token in enumerate(tokens):
        if token.startswith("--platform="):
            platform = token.split("=", 1)[1]
            break
        if token == "--platform" and index + 1 < len(tokens):
            platform = tokens[index + 1]
            break
    return image, platform.split()[0] if platform else ""


def _strip_digest(image: str) -> tuple:
    """Return (image_without_digest, digest)."""
    if "@" in image:
        base, digest = image.split("@", 1)
        return base, digest
    return image, ""


def _namespace_of(source: str) -> str:
    """Extract the registry namespace using the same rules as the workflow."""
    parts = source.split("/")
    if len(parts) == 3:
        return parts[1]
    if len(parts) == 2:
        return parts[0]
    return ""


def parse_manifest(lines: Iterable[str]) -> List[ImageSpec]:
    """Parse manifest lines into ImageSpec objects with target names resolved.

    Two passes reproduce the workflow's duplicate-name detection: images with
    the same name under different namespaces get the namespace prepended.
    """
    raw_lines = [
        line
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    ]

    seen_namespaces = {}
    duplicates = set()
    for line in raw_lines:
        image, _ = _split_line(line)
        source, _ = _strip_digest(image)
        image_name_tag = source.rsplit("/", 1)[-1]
        image_name = image_name_tag.split(":", 1)[0]
        namespace_key = _namespace_of(source) + "_"
        if image_name in seen_namespaces:
            if seen_namespaces[image_name] != namespace_key:
                duplicates.add(image_name)
        else:
            seen_namespaces[image_name] = namespace_key

    specs = []
    for line in raw_lines:
        image, platform = _split_line(line)
        if not image:
            continue
        source, digest = _strip_digest(image)
        image_name_tag = source.rsplit("/", 1)[-1]
        namespace = _namespace_of(source)
        image_name = image_name_tag.split(":", 1)[0]
        platform_prefix = platform.replace("/", "_") + "_" if platform else ""
        namespace_prefix = (namespace + "_") if (image_name in duplicates and namespace) else ""
        target_name = f"{platform_prefix}{namespace_prefix}{image_name_tag}"
        specs.append(
            ImageSpec(
                raw=line.strip(),
                image=image,
                source=source,
                digest=digest,
                platform=platform,
                namespace=namespace,
                image_name=image_name,
                image_name_tag=image_name_tag,
                target_name=target_name,
            )
        )
    return specs


def target_image(spec: ImageSpec, registry: str = "", namespace: str = "") -> str:
    registry = registry or os.environ.get("ALIYUN_REGISTRY", "")
    namespace = namespace or os.environ.get("ALIYUN_NAME_SPACE", "")
    parts = [p.strip("/") for p in (registry, namespace, spec.target_name) if p]
    return "/".join(parts)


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
        proc = subprocess.run(cmd, text=True, capture_output=True)
        if proc.returncode != 0:
            result["status"] = "failed"
            result["error"] = f"{step}: {(proc.stderr or proc.stdout).strip()}"
            return result
        if step == "push":
            result["digest"] = _extract_digest(proc.stdout)

    for ref in (spec.image, target):
        subprocess.run(["docker", "rmi", ref], text=True, capture_output=True)
    return result


def sync_all(
    specs: Sequence[ImageSpec],
    config: Config,
    dry_run: bool = False,
    login: bool = True,
) -> List[dict]:
    """Log in once and sync all specs, continuing past individual failures."""
    if not dry_run and login:
        ok, error = docker_login(
            config.registry, config.user, config.password
        )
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
