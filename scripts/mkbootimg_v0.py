#!/usr/bin/env python3
"""Minimal pure-Python Android boot image v0 packager (page_size=4096)
Compatible with Smartisan R1 QC_Reference_Phone ABL."""

import argparse
import hashlib
import struct


def pad(data: bytes, page_size: int = 4096) -> bytes:
    rem = len(data) % page_size
    return data if rem == 0 else data + b"\x00" * (page_size - rem)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--ramdisk", default=None)
    ap.add_argument("--cmdline", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--page-size", type=int, default=4096)
    ap.add_argument("--base", type=lambda x: int(x, 0), default=0x0)
    ap.add_argument("--kernel-offset", type=lambda x: int(x, 0), default=0x00008000)
    ap.add_argument("--ramdisk-offset", type=lambda x: int(x, 0), default=0x01000000)
    ap.add_argument("--tags-offset", type=lambda x: int(x, 0), default=0x00000100)
    args = ap.parse_args()

    kernel = open(args.kernel, "rb").read()
    ramdisk = open(args.ramdisk, "rb").read() if args.ramdisk else b""
    cmdline = args.cmdline.encode("ascii")
    if len(cmdline) >= 512:
        raise ValueError(f"cmdline too long ({len(cmdline)} >= 512)")

    hdr = bytearray(args.page_size)
    struct.pack_into(
        "<8s10I",
        hdr,
        0,
        b"ANDROID!",
        len(kernel),
        args.base + args.kernel_offset,
        len(ramdisk),
        args.base + args.ramdisk_offset,
        0,  # second_size
        0,  # second_addr
        args.base + args.tags_offset,
        args.page_size,
        0,  # header_version = 0 (required by QC_Reference_Phone ABL)
        0,  # os_version
    )
    # cmdline [64:576]
    hdr[64 : 64 + len(cmdline)] = cmdline

    # SHA-1 id field [576:608]
    h = hashlib.sha1()
    h.update(kernel)
    h.update(struct.pack("<I", len(kernel)))
    h.update(ramdisk)
    h.update(struct.pack("<I", len(ramdisk)))
    h.update(b"")
    h.update(struct.pack("<I", 0))
    digest = h.digest()
    hdr[576 : 576 + len(digest)] = digest

    out = bytes(hdr) + pad(kernel, args.page_size) + (pad(ramdisk, args.page_size) if ramdisk else b"")
    with open(args.output, "wb") as f:
        f.write(out)
    print(f"Wrote {args.output}: {len(out)} bytes (kernel={len(kernel)}, ramdisk={len(ramdisk)}, hdr_ver=0)")


if __name__ == "__main__":
    main()
