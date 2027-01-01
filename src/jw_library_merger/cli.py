"""Command line interface."""

import argparse
import sqlite3
import sys
import tempfile
from pathlib import Path

from .archive import Backup, MergeError
from .merge import merge_backups


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="jw-library-merger", description="Merge two JW Library backups into a new one."
    )
    parser.add_argument("first", type=Path, help="a .jwlibrary backup")
    parser.add_argument("second", type=Path, help="another .jwlibrary backup")
    parser.add_argument("output", type=Path, help="the merged backup to create")
    parser.add_argument("--force", action="store_true", help="overwrite an earlier output")
    return parser.parse_args(argv)


def run(args):
    report_path = args.output.with_suffix(".report.txt")
    if args.output.suffix.lower() != ".jwlibrary":
        raise MergeError("The output name has to end in .jwlibrary")
    if not args.output.parent.is_dir():
        raise MergeError(f"The folder {args.output.parent} does not exist")
    if args.output.resolve() in (args.first.resolve(), args.second.resolve()):
        raise MergeError("The output has to be a new file, not one of the two backups")
    if args.first.resolve() == args.second.resolve():
        raise MergeError("Both names point to the same backup")
    for path in (args.output, report_path):
        if path.exists() and not args.force:
            raise MergeError(f"{path} already exists. Use --force to overwrite it")

    with (
        Backup(args.first) as first,
        Backup(args.second) as second,
        tempfile.TemporaryDirectory(prefix="jwlmerge-") as work_dir,
    ):
        report = merge_backups(first, second, args.output, work_dir)
    text = report.text()
    report_path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Merged backup: {args.output}\nThis report:   {report_path}")


def main(argv=None):
    try:
        run(parse_args(argv))
    except MergeError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as error:
        print(f"Error: {error}. The two backups are unchanged", file=sys.stderr)
        return 1
    return 0
