#!/usr/bin/env python3
"""
kb_hard_delete.py — hard delete of ONE atom, the two-step write the plugin's skills use
(kb-edit "Hard delete"). It goes through ``kbapi`` → ``kbgraph.write.Session`` in process,
never through the MCP server (which is read-only).

    kb_hard_delete.py request  --uid <uid> --reason <text>   # prints the one-time token
    kb_hard_delete.py confirm  --uid <uid> --token <token>   # deletes; prints the tombstone
    common: [--backend <name>]

Not an op: never in an ops file or a batch with other changes. Operator audience only.
Exit 0 ok, 1 refused or failed, 2 config or live backend missing.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kbapi  # noqa: E402
import kblib  # noqa: E402


def _parser():
    ap = argparse.ArgumentParser(description="Hard delete one atom (request, then confirm).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("request", "confirm"):
        p = sub.add_parser(name)
        p.add_argument("--uid", required=True)
        p.add_argument("--backend", choices=kbapi.BACKENDS)
        if name == "request":
            p.add_argument("--reason", required=True)
        else:
            p.add_argument("--token", required=True)
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    summary = {"subcommand": args.cmd, "uid": args.uid}
    try:
        if client is None:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        if args.cmd == "request":
            summary["token"] = client.request_hard_delete(args.uid, args.reason)
            summary["scope"] = {"uid": args.uid, "single_use": True, "minutes": 15,
                                "reason": args.reason}
        else:
            summary.update(client.confirm_hard_delete(args.uid, args.token))
        code = kblib.EXIT_OK
    except kblib.KblibError as e:
        code, summary["error"] = e.exit_code, str(e)
    except NotImplementedError as e:
        code, summary["error"] = kblib.EXIT_STOP, f"live backend not available: {e}"
    except kbapi.KbapiError as e:
        code, summary["error"] = kblib.EXIT_FAIL, f"{type(e).__name__}: {e}"
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
