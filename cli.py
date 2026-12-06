import argparse
import getpass
import json
import sys
from pathlib import Path

from seqmcp.client import SequencingError, Vendor, local_files, status, sync
from seqmcp.vault import STATE, import_envelope, init_ingest_key, save


def main():
    parser = argparse.ArgumentParser(description="华大/擎科测序结果查询和下载")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("status", "orders", "samples", "download", "sync"):
        p = sub.add_parser(command)
        p.add_argument("--provider", required=True, choices=("bgi", "tsingke"))
        if command in ("orders", "sync"):
            p.add_argument("--since", default="")
            p.add_argument("--until", default="")
        if command in ("samples", "download"):
            p.add_argument("--order", default="" if command == "samples" else None, required=command == "download")
        if command == "samples":
            p.add_argument("--sample-name", default="")
        if command == "download":
            p.add_argument("--kind", choices=("results", "assembly", "combined"), default="results")
            p.add_argument("--force", action="store_true")
        if command == "sync":
            p.add_argument("--metadata-only", action="store_true")
    sub.add_parser("local")
    sub.add_parser("init-auth")
    p = sub.add_parser("import-session")
    p.add_argument("encrypted_file", type=Path)
    p = sub.add_parser("set-proxy")
    p.add_argument("proxy", help="如 http://127.0.0.1:7890；空字符串表示直连")
    args = parser.parse_args()
    try:
        if args.command == "init-auth":
            result = {"public_key_file": str(init_ingest_key())}
        elif args.command == "import-session":
            result = {"imported": import_envelope(args.encrypted_file)}
        elif args.command == "set-proxy":
            from urllib.parse import urlsplit
            if args.proxy and urlsplit(args.proxy).hostname not in ("localhost", "127.0.0.1", "::1"):
                raise SequencingError("invalid_proxy", "配置只接受本机代理")
            STATE.mkdir(parents=True, exist_ok=True)
            (STATE / "config.json").write_text(json.dumps({"proxy": args.proxy}))
            result = {"configured": True}
        elif args.command == "status":
            result = status(args.provider)
        elif args.command == "local":
            result = local_files()
        elif args.command == "sync":
            result = sync(args.provider, args.since, args.until, not args.metadata_only)
        else:
            with Vendor(args.provider) as api:
                if args.command == "orders":
                    result = api.orders(args.since, args.until)
                elif args.command == "samples":
                    result = api.samples(api.resolve_order(args.order) if args.order else None, args.sample_name)
                else:
                    result = api.download(args.order, args.kind, args.force)
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False, indent=2))
        return 0
    except SequencingError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": {"code": "internal_error", "message": type(exc).__name__}}))
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
