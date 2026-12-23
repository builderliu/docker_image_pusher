"""Manifest parsing and target-name computation.

Rules mirror .github/workflows/docker.yaml so previews match the actual
GitHub Actions sync result. No Docker commands are executed locally.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable, List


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


