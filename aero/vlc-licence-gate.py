#!/usr/bin/env python3
"""
VLCKit licence gate — SUB-1.

Every VLC module exports  _vlc_entry_license__<name>  whose body loads a pointer to
its licence string and returns it. Disassembling each entry point and reading the
string is authoritative: it reports what is actually linked into the shipped binary,
independent of docs, build flags or intent.

PASS = every module in every shipped slice is LGPL. Any GPL module means the combined
dylib is effectively GPLv2+, which a closed-source app may not convey.

Usage:  vlc-licence-gate.py <binary> [--expect-total N]
Exit:   0 = PASS, 1 = FAIL (GPL present / parse gap / unexpected licence)
"""
import re
import subprocess
import sys

LABEL = re.compile(r"^_(vlc_entry_license__\S+):$")
# arm64 comments with ';', x86_64 with '##' — match the payload either way.
LITERAL = re.compile(r'literal pool for: "(.*)"')

# --- the vlc_entry_license gate's BLIND SPOT -------------------------------
# Contribs (FFmpeg, libzvbi, ...) export no vlc_entry_license symbol, so the
# module sweep above cannot see them. Verified 2026-07-16: the shipped 3.6.0
# binary carried GPL code from libzvbi in BOTH slices while reporting a clean
# 235-LGPL module set. These are defined (T) symbols traced back to specific
# GPL-licensed source files; their presence means GPL code is being conveyed.
FORBIDDEN_SYMBOLS = {
    # libzvbi — LGPL library with GPL files mixed in. Aero uses no subtitles,
    # so the build disables zvbi outright rather than patching five files.
    "_vbi_decode_teletext_8301_cni": "libzvbi packet-830.c (GPL-2 ONLY)",
    "_vbi_decode_teletext_8302_pdc": "libzvbi packet-830.c (GPL-2 ONLY)",
    "_vbi_caption_init":             "libzvbi caption.c (GPL)",
    "_vbi_decode_caption":           "libzvbi caption.c (GPL)",
    "_vbi_export_new":               "libzvbi export.c (GPL)",
    "_vbi_export_stdio":             "libzvbi export.c (GPL)",
}
# Any zvbi code at all should be gone once --disable-zvbi lands; catch stragglers.
FORBIDDEN_PREFIXES = {"_vbi_": "libzvbi (contains GPL files; must not be linked)"}


def slices_of(binary):
    out = subprocess.run(["lipo", "-info", binary], capture_output=True, text=True).stdout
    # "Architectures in the fat file: <path> are: x86_64 arm64"  |  "Non-fat file: <path> is architecture: arm64"
    if "are:" in out:
        return out.split("are:")[1].split()
    if "is architecture:" in out:
        return out.split("is architecture:")[1].split()
    sys.exit(f"cannot parse lipo output: {out!r}")


INSN = re.compile(r"^([0-9a-f]{8,16})\t")
ANY_LABEL = re.compile(r"^_(\S+):$")


def symbols(binary, arch):
    """symbol name -> address. NOTE: many symbols share an address (see ICF below)."""
    out = subprocess.run(["nm", "-a", "-arch", arch, binary], capture_output=True, text=True).stdout
    syms = {}
    for ln in out.splitlines():
        if "vlc_entry_license__" not in ln:
            continue
        parts = ln.split()
        if len(parts) >= 3:
            syms[parts[2].lstrip("_")] = int(parts[0], 16)
    return syms


def licences_by_address(binary, arch):
    """
    Map each entry-point ADDRESS to its licence string.

    Keyed by address, not by label, because the linker applies IDENTICAL CODE FOLDING:
    every vlc_entry_license__* body is the same three instructions (adrp/add/ret)
    returning a pointer to a licence string, so all modules sharing a licence fold to
    ONE address carrying many symbol aliases. Observed on our own arm64 build: 243
    symbols -> 3 distinct addresses (234 LGPL + 8 GPL + 1). otool prints a label for
    only one alias per address, so a label-keyed parser goes blind on ~240 of them.
    """
    proc = subprocess.Popen(
        ["otool", "-tV", "-arch", arch, binary],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
    )
    by_addr = {}
    awaiting_addr = False      # saw a label, next insn line gives its address
    cur_is_entry = False
    cur_addr = None
    for line in proc.stdout:
        line = line.rstrip("\n")
        m = ANY_LABEL.match(line)
        if m:
            cur_is_entry = m.group(1).startswith("vlc_entry_license__")
            awaiting_addr = True
            cur_addr = None
            continue
        i = INSN.match(line)
        if not i:
            continue
        if awaiting_addr:
            cur_addr = int(i.group(1), 16)
            awaiting_addr = False
        if cur_is_entry and cur_addr is not None:
            lit = LITERAL.search(line)
            if lit:
                by_addr[cur_addr] = lit.group(1)
                cur_is_entry = False     # first literal in the body is the licence
    proc.wait()
    return by_addr


def classify(s):
    if "Lesser General Public License" in s:
        return "LGPL"
    if "General Public License" in s:
        return "GPL"
    return "OTHER"


def defined_symbols(binary, arch):
    """Symbols DEFINED here (T/t/D/d), not merely referenced (U)."""
    out = subprocess.run(["nm", "-a", "-arch", arch, binary], capture_output=True, text=True).stdout
    defined = set()
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 3 and parts[1] in ("T", "t", "D", "d"):
            defined.add(parts[2])
    return defined


def check_contribs(binary, arch):
    """The gate's blind spot: GPL code inside contribs, which export no licence symbol."""
    defined = defined_symbols(binary, arch)
    problems = []
    for sym, origin in FORBIDDEN_SYMBOLS.items():
        if sym in defined:
            problems.append(f"{sym}  <- {origin}")
    for prefix, origin in FORBIDDEN_PREFIXES.items():
        n = sum(1 for s in defined if s.startswith(prefix))
        if n:
            problems.append(f"{n} defined {prefix}* symbols  <- {origin}")
    return problems


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    binary = sys.argv[1]
    expect_total = None
    if "--expect-total" in sys.argv:
        expect_total = int(sys.argv[sys.argv.index("--expect-total") + 1])

    ok = True
    print(f"binary: {binary}")
    for arch in slices_of(binary):
        syms = symbols(binary, arch)              # name -> address
        by_addr = licences_by_address(binary, arch)  # address -> licence string

        # resolve every SYMBOL through its address, so folded aliases are covered
        lic = {name: by_addr[addr] for name, addr in syms.items() if addr in by_addr}
        buckets = {"LGPL": [], "GPL": [], "OTHER": []}
        for name, s in lic.items():
            buckets[classify(s)].append(name)

        missing = set(syms) - set(lic)     # a symbol we could not read = a hole in the gate
        print(f"\n=== arch {arch} ===")
        print(f"  vlc_entry_license symbols : {len(syms)}")
        print(f"  distinct entry addresses  : {len(set(syms.values()))}  (identical code folding)")
        print(f"  licences read             : {len(lic)}")
        print(f"  LGPL                      : {len(buckets['LGPL'])}")
        print(f"  GPL                       : {len(buckets['GPL'])}")
        print(f"  OTHER                     : {len(buckets['OTHER'])}")

        if buckets["GPL"]:
            ok = False
            print("  !! GPL MODULES PRESENT (blocks distribution):")
            for n in sorted(buckets["GPL"]):
                print(f"       {n.replace('vlc_entry_license__', '')}")
        if buckets["OTHER"]:
            ok = False
            print("  !! UNRECOGNISED LICENCE:")
            for n in sorted(buckets["OTHER"]):
                print(f"       {n}: {lic[n]!r}")
        if missing:
            ok = False
            print(f"  !! {len(missing)} symbol(s) whose licence could not be read — gate is blind here:")
            for n in sorted(missing):
                print(f"       {n}")
        if expect_total is not None and len(syms) != expect_total:
            ok = False
            print(f"  !! expected {expect_total} modules, found {len(syms)}")

        # The blind spot — contribs carry no licence symbol, so check them explicitly.
        problems = check_contribs(binary, arch)
        print(f"  contrib GPL check         : {'CLEAN' if not problems else 'FAILED'}")
        for p in problems:
            ok = False
            print(f"       !! {p}")

    print("\n" + ("PASS — all modules LGPL, contribs clean, in every slice" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
