"""Owner-only CLI: python -m app.saved_jobs --help. No web routes are exposed."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .config import Settings
from .job_store import JobStore


def mark_as_downloaded(path: Path):
    """Add the mark Windows gives internet downloads, so Office opens a visitor's file in Protected View."""
    # Absolute, or a one-letter file name would be read as a drive.
    with open(f"{path.resolve()}:Zone.Identifier", "w") as mark:
        mark.write("[ZoneTransfer]\nZoneId=3\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect the private local job-description archive.")
    subcommands = parser.add_subparsers(dest="command", required=True)
    listing = subcommands.add_parser("list", help="List saved upload metadata")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--offset", type=int, default=0)
    show = subcommands.add_parser("show", help="Show metadata and extracted text")
    show.add_argument("id")
    export = subcommands.add_parser("export", help="Export an original file or extracted text without overwriting")
    export.add_argument("id")
    export.add_argument("output", type=Path)
    export.add_argument("--text", action="store_true")
    delete = subcommands.add_parser("delete", help="Permanently remove one saved upload")
    delete.add_argument("id")
    args = parser.parse_args(argv)
    store = JobStore(Settings().resolved_job_storage_path)
    try:
        store.initialize()
        if args.command == "list":
            print(json.dumps(store.list_uploads(args.limit, args.offset), indent=2, ensure_ascii=True))
        elif args.command == "delete":
            if not store.delete_upload(args.id):
                parser.exit(1, "Upload not found.\n")
            print("Deleted saved upload.")
        else:
            document = store.get_upload(args.id, include_file=args.command == "export" and not args.text)
            if document is None:
                parser.exit(1, "Upload not found.\n")
            if args.command == "show":
                print(json.dumps(document, indent=2, ensure_ascii=True))
            else:
                content = document["extracted_text"].encode("utf-8") if args.text else document["original_file"]
                with args.output.open("xb") as output:
                    output.write(content)
                if not args.text and sys.platform == "win32":
                    try:
                        mark_as_downloaded(args.output)
                    except OSError:
                        # Only NTFS drives can hold the mark; an unmarked visitor's file is not left behind.
                        args.output.unlink()
                        parser.exit(1, "Export failed: this drive cannot mark the file as downloaded. "
                                       "Export to an NTFS drive, or use --text.\n")
                print(f"Exported to {args.output}")
                if not args.text:
                    print("This file came from a visitor. Keep it in Protected View: do not enable editing or macros.")
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Archive command failed: {exc}\n")


if __name__ == "__main__":
    main()
