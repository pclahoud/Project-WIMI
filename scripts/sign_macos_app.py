"""Sign a built WIMI.app inside out, with the Hardened Runtime (#274).

Called by build_macos.sh when WIMI_SIGN_IDENTITY is set. Apple discourages
`codesign --deep` for signing, and it gets PyInstaller bundles wrong: they carry
hundreds of dylibs, the Qt frameworks and QtWebEngineProcess.app, a nested
bundle with its own executable. So every piece of code is signed on its own,
deepest first, then every nested bundle deepest first, then the app last. A
bundle's seal lists the signatures of what is inside it, so signing the outside
before the inside would leave a seal that no longer matches.

What gets which signature:

- Every Mach-O file that is not a symlink: the identity and the Hardened
  Runtime, no entitlements. That covers the dylibs, the Python extension
  modules and whisper-cli.
- Every nested .framework: the same, signed as a bundle.
- Every nested .app (QtWebEngineProcess.app) and the app itself: the same plus
  entitlements.plist. Chromium's renderer needs allow-jit and
  allow-unsigned-executable-memory as much as the main process does.

Symlinks are skipped, never followed. The bundle holds over a thousand of them
(Qt's Versions/Current, and PyInstaller's links from Contents/Resources into
Contents/Frameworks), and each points at a real file that is signed once in its
own place.

The identity "-" signs ad hoc, still with the Hardened Runtime. That cannot be
notarized and is only for trying the entitlements on the build machine before a
Developer ID certificate exists. --timestamp is left off for it, because the
timestamp server only stamps a real identity's signature.

Ad hoc needs one more thing, and only ad hoc. The Hardened Runtime turns on
library validation: a process may load only libraries signed by its own team.
An ad hoc signature has no team, so whisper-cli, which carries no entitlements,
refused its own libwhisper.1.dylib ("mapping process and mapped file
(non-platform) have different Team IDs", measured on an M1, macOS 26.5.1). So
under "-" a standalone executable is also signed with entitlements.plist, whose
disable-library-validation lets it load them. Under a Developer ID every file
carries the same team and whisper-cli needs nothing.

`plan_signing` is pure (it reads the tree and runs nothing) so the order can be
tested without codesign.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

# Mach-O thin (32 and 64 bit, both byte orders) and fat headers.
_MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
}
_BUNDLE_SUFFIXES = (".app", ".framework")


def is_macho(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return False
    if len(head) < 8 or head[:4] not in _MACHO_MAGICS:
        return False
    if head[:4] in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
        # A Java class file shares the fat magic. A fat Mach-O's next word is
        # its architecture count, which is small; a class file's is its version.
        order = "big" if head[:4] == b"\xca\xfe\xba\xbe" else "little"
        return 0 < int.from_bytes(head[4:8], order) < 20
    return True


_MH_EXECUTE = 2


def _thin_filetype(head: bytes) -> int | None:
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf"):
        return int.from_bytes(head[12:16], "big")
    if head[:4] in (b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        return int.from_bytes(head[12:16], "little")
    return None


def is_executable(path: Path) -> bool:
    """A standalone program (MH_EXECUTE) rather than a library.

    Read from the Mach-O header, not the file mode: every Qt framework binary
    carries an execute bit and is a library all the same.
    """
    with open(path, "rb") as fh:
        head = fh.read(16)
        if head[:4] in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
            # Fat: every slice has the same filetype, so read the first. Its
            # offset is the third word of the first fat_arch, always big-endian.
            fh.seek(8 + 8)
            offset = int.from_bytes(fh.read(4), "big")
            fh.seek(offset)
            head = fh.read(16)
    return _thin_filetype(head) == _MH_EXECUTE


def plan_signing(app: Path) -> list[tuple[Path, str]]:
    """Return (path, kind) in signing order.

    kind is 'code' (a library), 'exe' (a standalone program), 'bundle' (a
    nested .framework) or 'app' (a nested .app, or the app itself, which is
    always last). Only 'app', and 'exe' under an ad hoc identity, get
    entitlements.
    """
    app = Path(app)
    code: list[Path] = []
    bundles: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(app, followlinks=False):
        here = Path(dirpath)
        for name in list(dirnames):
            sub = here / name
            if sub.is_symlink():
                continue
            if name.endswith(_BUNDLE_SUFFIXES):
                bundles.append(sub)
        for name in filenames:
            f = here / name
            if f.is_symlink() or not f.is_file():
                continue
            if is_macho(f):
                code.append(f)

    def depth_first(p: Path) -> tuple[int, str]:
        return (-len(p.relative_to(app).parts), str(p))

    plan = [(p, "exe" if is_executable(p) else "code")
            for p in sorted(code, key=depth_first)]
    for b in sorted(bundles, key=depth_first):
        plan.append((b, "app" if b.suffix == ".app" else "bundle"))
    plan.append((app, "app"))
    return plan


def codesign_args(identity: str, entitlements: Path | None) -> list[str]:
    args = ["codesign", "--force", "--options", "runtime", "--sign", identity]
    if identity != "-":
        args.append("--timestamp")
    if entitlements is not None:
        args += ["--entitlements", str(entitlements)]
    return args


def sign(app: Path, identity: str, entitlements: Path) -> int:
    plan = plan_signing(app)
    counts = {"code": 0, "exe": 0, "bundle": 0, "app": 0}
    for path, kind in plan:
        wants = kind == "app" or (kind == "exe" and identity == "-")
        ents = entitlements if wants else None
        result = subprocess.run(
            codesign_args(identity, ents) + [str(path)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(f"[ERROR] codesign failed on {path.relative_to(app.parent)}",
                  file=sys.stderr)
            print(result.stderr.strip(), file=sys.stderr)
            return 1
        counts[kind] += 1
    print(f"Signed {counts['code']} libraries, {counts['exe']} programs, "
          f"{counts['bundle']} frameworks and {counts['app']} apps "
          f"(the last is WIMI.app).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("app", type=Path)
    parser.add_argument("--identity", required=True,
                        help='"Developer ID Application: ..." or "-" for ad hoc')
    parser.add_argument("--entitlements", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true",
                        help="print the order and sign nothing")
    args = parser.parse_args(argv)
    if not args.app.is_dir() or args.app.suffix != ".app":
        parser.error(f"{args.app} is not an .app bundle")
    if not args.entitlements.is_file():
        parser.error(f"{args.entitlements} does not exist")
    if args.dry_run:
        for path, kind in plan_signing(args.app):
            print(f"{kind:6} {path.relative_to(args.app.parent)}")
        return 0
    return sign(args.app, args.identity, args.entitlements)


if __name__ == "__main__":
    sys.exit(main())
