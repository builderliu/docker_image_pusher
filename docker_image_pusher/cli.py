"""Command-line interface designed for both humans and AI agents.

All commands emit JSON on stdout. Exit codes:
  0 - success
  1 - operation failed
  2 - configuration or input error
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import (
    Config,
    active_lines,
    parse_manifest,
    read_manifest,
    sync_all,
)

DEFAULT_MANIFEST = "images.txt"


def _emit(payload: object, code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST,
        help=f"镜像清单路径 (默认 {DEFAULT_MANIFEST})",
    )
    common.add_argument("--registry", help="覆盖 ALIYUN_REGISTRY")
    common.add_argument("--namespace", help="覆盖 ALIYUN_NAME_SPACE")

    parser = argparse.ArgumentParser(
        prog="docker_image_pusher",
        description="同步 Docker 镜像到阿里云镜像仓库（输出 JSON，便于 AI 调用）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", parents=[common], help="列出清单中的镜像及计算后的目标名")

    validate = sub.add_parser("validate", parents=[common], help="解析镜像引用并预览目标名")
    validate.add_argument("images", nargs="+", help="镜像引用，可带 tag/@sha256/--platform")

    add = sub.add_parser("add", parents=[common], help="向清单追加镜像（自动去重）")
    add.add_argument("images", nargs="+", help="要追加的镜像引用")

    sync = sub.add_parser("sync", parents=[common], help="拉取、打标、推送到阿里云")
    sync.add_argument("--image", nargs="+", help="只同步指定镜像，不读取清单")
    sync.add_argument("--dry-run", action="store_true", help="仅预览目标名，不执行 docker 命令")
    sync.add_argument("--no-login", action="store_true", help="跳过 docker login（已登录时使用）")

    return parser


def cmd_list(args: argparse.Namespace) -> int:
    path = Path(args.manifest)
    if not path.is_file():
        return _emit({"error": f"manifest not found: {path}"}, 2)
    specs = parse_manifest(active_lines(read_manifest(args.manifest)))
    return _emit([spec.to_dict(args.registry or "", args.namespace or "") for spec in specs])


def cmd_validate(args: argparse.Namespace) -> int:
    specs = parse_manifest(args.images)
    return _emit([spec.to_dict(args.registry or "", args.namespace or "") for spec in specs])


def cmd_add(args: argparse.Namespace) -> int:
    path = Path(args.manifest)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    existing = set(active_lines(text))
    added, skipped = [], []
    for image in args.images:
        line = image.strip()
        if not line or line.lstrip().startswith("#"):
            skipped.append(image)
        elif line in existing:
            skipped.append(image)
        else:
            added.append(line)
            existing.add(line)

    if added:
        with path.open("a", encoding="utf-8") as f:
            if text and not text.endswith("\n"):
                f.write("\n")
            for line in added:
                f.write(line + "\n")
    return _emit({"manifest": str(path), "added": added, "skipped": skipped})


def cmd_sync(args: argparse.Namespace) -> int:
    config = Config.from_env()
    if args.registry:
        config.registry = args.registry
    if args.namespace:
        config.namespace = args.namespace

    if args.image:
        specs = parse_manifest(args.image)
    else:
        path = Path(args.manifest)
        if not path.is_file():
            return _emit({"error": f"manifest not found: {path}"}, 2)
        specs = parse_manifest(active_lines(read_manifest(args.manifest)))

    if not specs:
        return _emit({"ok": True, "dry_run": args.dry_run, "count": 0, "results": []})

    if not args.dry_run:
        missing = [
            name
            for name, value in (
                ("ALIYUN_REGISTRY", config.registry),
                ("ALIYUN_NAME_SPACE", config.namespace),
                ("ALIYUN_REGISTRY_USER", config.user),
                ("ALIYUN_REGISTRY_PASSWORD", config.password),
            )
            if not value
        ]
        if missing:
            return _emit({"error": "missing environment variables", "missing": missing}, 2)

    results = sync_all(
        specs,
        config,
        dry_run=args.dry_run,
        login=not args.no_login,
    )
    all_ok = all(r["status"] in ("ok", "dry_run") for r in results)
    return _emit(
        {
            "ok": all_ok,
            "dry_run": args.dry_run,
            "count": len(results),
            "results": results,
        },
        0 if all_ok else 1,
    )


def main(argv: Optional[list] = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "list": cmd_list,
        "validate": cmd_validate,
        "add": cmd_add,
        "sync": cmd_sync,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
