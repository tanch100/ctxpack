"""Command line entry point."""
import argparse
import os
import shutil
import subprocess
import sys

from . import __version__
from .core import pack

PRESETS = {  # rough usable context sizes, leaving room for the answer
    "claude": 180_000, "gpt": 120_000, "gemini": 900_000, "small": 32_000, "tiny": 8_000,
}


def parse_budget(value):
    v = value.strip().lower()
    if v in PRESETS:
        return PRESETS[v]
    mult = 1
    if v.endswith("k"):
        mult, v = 1_000, v[:-1]
    elif v.endswith("m"):
        mult, v = 1_000_000, v[:-1]
    try:
        n = int(float(v) * mult)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"budget must be a number like 50000, 50k, 1m or one of: {', '.join(PRESETS)}")
    if n <= 0:
        raise argparse.ArgumentTypeError("budget must be positive")
    return n


def copy_to_clipboard(text):
    for cmd in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-b", "-i"], ["clip"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True, timeout=10)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="ctxpack",
        description="Pack a repository into one LLM-ready file that fits your token budget.")
    p.add_argument("path", nargs="?", default=".", help="repository folder (default: .)")
    p.add_argument("-o", "--output", help="write to this file (default: stdout)")
    p.add_argument("-b", "--budget", type=parse_budget,
                   help="max tokens, e.g. 50k, 200000, or a preset: " + ", ".join(PRESETS))
    p.add_argument("-f", "--focus", help='what you are working on, e.g. "auth login" — related files rank first')
    p.add_argument("-t", "--task", help="instructions to put at the top, e.g. \"Fix the login bug\"")
    p.add_argument("-i", "--include", action="append", default=[], metavar="GLOB", help="only these paths (repeatable)")
    p.add_argument("-x", "--exclude", action="append", default=[], metavar="GLOB", help="skip these paths (repeatable)")
    p.add_argument("--format", choices=["markdown", "xml"], default="markdown", help="output format")
    p.add_argument("--no-outlines", action="store_true", help="omit files that don't fit instead of outlining them")
    p.add_argument("--no-git", action="store_true", help="walk the folder instead of asking git for the file list")
    p.add_argument("--no-redact", action="store_true", help="don't redact API keys and private keys")
    p.add_argument("-c", "--copy", action="store_true", help="copy the result to the clipboard")
    p.add_argument("--stats", action="store_true", help="show the ranking instead of the packed output")
    p.add_argument("--version", action="version", version=f"ctxpack {__version__}")
    args = p.parse_args(argv)

    if not os.path.isdir(args.path):
        print(f"ctxpack: not a directory: {args.path}", file=sys.stderr)
        return 2

    if args.output:  # don't pack our own previous output on the next run
        out_rel = os.path.relpath(os.path.abspath(args.output), os.path.abspath(args.path))
        if not out_rel.startswith(".."):
            args.exclude.append(out_rel.replace(os.sep, "/"))

    doc, ranked, meta = pack(
        args.path, budget=args.budget, focus=args.focus, include=args.include,
        exclude=args.exclude, fmt=args.format, outlines=not args.no_outlines,
        use_git=not args.no_git, redact_secrets=not args.no_redact, instructions=args.task)

    if not ranked:
        print("ctxpack: no text files found to pack", file=sys.stderr)
        return 1

    if args.stats:
        print(f"{'mode':<8} {'tokens':>8} {'score':>7}  path")
        for e in ranked:
            why = f"  ({', '.join(e.reasons)})" if e.reasons else ""
            print(f"{e.mode:<8} {e.tokens:>8,} {e.score:>7.1f}  {e.path}{why}")
    elif args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(doc)
    elif not args.copy:
        sys.stdout.write(doc + "\n")

    if args.copy and not args.stats:
        if not copy_to_clipboard(doc):
            print("ctxpack: no clipboard tool found (pbcopy, wl-copy, xclip, xsel, clip)", file=sys.stderr)
            return 1

    summary = (f"ctxpack: {meta['files']} files → {meta['full']} full, {meta['outline']} outline, "
               f"{meta['omitted']} omitted · ~{meta['tokens']:,} tokens"
               + (f" (budget {args.budget:,})" if args.budget else "")
               + f" · repo is ~{meta['repo_tokens']:,} tokens")
    if meta["redactions"]:
        summary += f" · {meta['redactions']} secret(s) redacted"
    if args.output:
        summary += f" · wrote {args.output}"
    elif args.copy:
        summary += " · copied to clipboard"
    print(summary, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
