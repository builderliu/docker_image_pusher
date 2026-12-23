"""Command-line interface designed for both humans and AI agents.

The actual image sync runs in GitHub Actions; this CLI manages the manifest,
triggers the workflow, and reports run status. All commands emit JSON on stdout.

Exit codes:
  0 - success
  1 - operation failed
  2 - configuration or input error
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from . import actions
from .core import active_lines, parse_manifest, read_manifest

DEFAULT_MANIFEST = "images.txt"

HELP_DATA = {
    "name": "docker-image-pusher",
    "description": "通过 GitHub Actions 将镜像同步到阿里云镜像仓库（输出 JSON，便于 AI 调用）",
    "invocation": "dip <command> [options]",
    "workflow": "提交 images.txt 或 workflow_dispatch 触发 .github/workflows/docker.yaml，由远端 runner 执行 docker pull/tag/push",
    "common_options": {
        "--manifest": f"镜像清单路径 (默认 {DEFAULT_MANIFEST})",
        "--registry": "预览目标名时覆盖 ALIYUN_REGISTRY",
        "--namespace": "预览目标名时覆盖 ALIYUN_NAME_SPACE",
    },
    "commands": {
        "help": {
            "description": "返回 JSON 格式的命令说明（AI 发现入口）",
            "arguments": {"topic": "可选，只返回指定命令的说明"},
            "example": "dip help sync",
        },
        "list": {
            "description": "列出清单中的镜像及计算后的目标名（不触发同步）",
            "arguments": {},
            "example": "dip list",
        },
        "validate": {
            "description": "解析镜像引用并预览目标名，不写文件",
            "arguments": {"images": "一个或多个镜像引用，可带 tag/@sha256/--platform"},
            "example": "dip validate --platform=linux/arm64 alpine",
        },
        "add": {
            "description": "向清单追加镜像（自动去重，不触发同步）",
            "arguments": {"images": "一个或多个镜像引用"},
            "example": "dip add ghcr.io/immich-app/immich-server:v3",
        },
        "sync": {
            "description": "触发 GitHub Actions 同步清单中的镜像；清单有改动时自动提交并推送",
            "arguments": {
                "--wait": "等待 Action 运行结束并返回最终状态",
                "--dry-run": "只预览将采用的触发方式和清单，不执行 git/gh",
                "--message": "清单有改动时使用的 commit 信息",
            },
            "example": "dip add nginx:alpine && dip sync --wait",
        },
        "status": {
            "description": "查询最近一次（或指定）GitHub Actions 运行状态",
            "arguments": {"run-id": "可选，指定 run ID"},
            "example": "dip status",
        },
    },
    "environment": {
        "ALIYUN_REGISTRY": "远端 Action 从 GitHub Secrets 读取；本机仅用于 list/validate 预览完整目标名",
        "ALIYUN_NAME_SPACE": "同上",
    },
    "exit_codes": {
        "0": "成功",
        "1": "操作失败",
        "2": "配置或输入错误",
    },
}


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
    common.add_argument("--registry", help="预览目标名时覆盖 ALIYUN_REGISTRY")
    common.add_argument("--namespace", help="预览目标名时覆盖 ALIYUN_NAME_SPACE")

    parser = argparse.ArgumentParser(
        prog="dip",
        description="通过 GitHub Actions 同步 Docker 镜像到阿里云（输出 JSON，便于 AI 调用）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    help_cmd = sub.add_parser("help", help="输出 JSON 格式的命令说明")
    help_cmd.add_argument("topic", nargs="?", help="只查看指定命令的说明")

    sub.add_parser("list", parents=[common], help="列出清单中的镜像及计算后的目标名")

    validate = sub.add_parser("validate", parents=[common], help="解析镜像引用并预览目标名")
    validate.add_argument("images", nargs="+", help="镜像引用，可带 tag/@sha256/--platform")

    add = sub.add_parser("add", parents=[common], help="向清单追加镜像（自动去重）")
    add.add_argument("images", nargs="+", help="要追加的镜像引用")

    sync = sub.add_parser("sync", parents=[common], help="触发 GitHub Actions 同步")
    sync.add_argument("--wait", action="store_true", help="等待 Action 运行结束并返回最终状态")
    sync.add_argument("--dry-run", action="store_true", help="只预览触发方式，不执行 git/gh")
    sync.add_argument("--message", default="chore: sync images", help="清单改动时的 commit 信息")

    status = sub.add_parser("status", help="查询 GitHub Actions 运行状态")
    status.add_argument("run_id", nargs="?", help="指定 run ID，默认最近一次")

    return parser


def cmd_help(args: argparse.Namespace) -> int:
    if not args.topic:
        return _emit(HELP_DATA)
    if args.topic not in HELP_DATA["commands"]:
        return _emit(
            {"error": f"unknown command: {args.topic}", "commands": list(HELP_DATA["commands"])},
            2,
        )
    return _emit(
        {
            "name": args.topic,
            **HELP_DATA["commands"][args.topic],
            "common_options": HELP_DATA["common_options"],
        }
    )


def _manifest_path(value: str) -> str:
    """Resolve the default manifest against the project root for global calls."""
    path = Path(value)
    if path.is_absolute() or value != DEFAULT_MANIFEST:
        return str(path)
    return str(Path(actions.repo_root()) / DEFAULT_MANIFEST)


def cmd_list(args: argparse.Namespace) -> int:
    manifest = _manifest_path(args.manifest)
    path = Path(manifest)
    if not path.is_file():
        return _emit({"error": f"manifest not found: {path}"}, 2)
    specs = parse_manifest(active_lines(read_manifest(manifest)))
    return _emit([spec.to_dict(args.registry or "", args.namespace or "") for spec in specs])


def cmd_validate(args: argparse.Namespace) -> int:
    specs = parse_manifest(args.images)
    return _emit([spec.to_dict(args.registry or "", args.namespace or "") for spec in specs])


def cmd_add(args: argparse.Namespace) -> int:
    path = Path(_manifest_path(args.manifest))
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
    manifest = _manifest_path(args.manifest)
    path = Path(manifest)
    if not path.is_file():
        return _emit({"error": f"manifest not found: {path}"}, 2)
    try:
        result = actions.trigger(
            manifest,
            message=args.message,
            dry_run=args.dry_run,
        )
        if args.wait and not args.dry_run and result.get("run"):
            result["run"] = actions.wait_for_run(result["run"]["id"])
    except actions.ActionError as exc:
        return _emit({"error": str(exc)}, 1)
    return _emit(result)


def cmd_status(args: argparse.Namespace) -> int:
    try:
        return _emit(actions.latest_run(args.run_id))
    except actions.ActionError as exc:
        return _emit({"error": str(exc)}, 1)


def main(argv: Optional[list] = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "help": cmd_help,
        "list": cmd_list,
        "validate": cmd_validate,
        "add": cmd_add,
        "sync": cmd_sync,
        "status": cmd_status,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
