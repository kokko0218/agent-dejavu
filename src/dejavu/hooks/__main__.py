"""Dispatch the dejavu-hook console command."""

import argparse

from . import claude, codex


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dejavu-hook")
    parser.add_argument("provider", choices=("claude", "codex"))
    args = parser.parse_args(argv)
    return {"claude": claude.main, "codex": codex.main}[args.provider]()


if __name__ == "__main__":
    raise SystemExit(main())
