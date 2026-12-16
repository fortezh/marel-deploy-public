#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GUI_DIR="${REPO_ROOT}/winpe-gui"
OUT_DIR="${GUI_DIR}/build"
OUT_BIN="${OUT_DIR}/marel-gui.exe"
OUT_SHA="${OUT_BIN}.sha256"

mkdir -p "${OUT_DIR}"

cd "${GUI_DIR}"
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -ldflags="-H=windowsgui -s -w" -o "${OUT_BIN}" .

SHA_HEX="$(sha256sum "${OUT_BIN}" | awk '{print $1}')"
printf "%s  marel-gui.exe\n" "${SHA_HEX}" > "${OUT_SHA}"

SIZE_BYTES="$(stat -c '%s' "${OUT_BIN}")"
echo "Built: ${OUT_BIN}"
echo "Size:  ${SIZE_BYTES} bytes ($(awk "BEGIN {printf \"%.2f\", ${SIZE_BYTES}/1048576}") MiB)"
echo "SHA256: ${SHA_HEX}"

python3 - "${OUT_BIN}" <<'PY'
import struct
import sys

data = open(sys.argv[1], "rb").read()
pe_off = struct.unpack_from("<I", data, 0x3C)[0]
assert data[pe_off:pe_off+4] == b"PE\x00\x00", "Invalid PE header"
num_sec = struct.unpack_from("<H", data, pe_off + 6)[0]
opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
opt_off = pe_off + 24
magic = struct.unpack_from("<H", data, opt_off)[0]
assert magic == 0x20B, f"Expected PE32+ (0x20B), got {hex(magic)}"
imp_rva = struct.unpack_from("<I", data, opt_off + 112 + 8)[0]
sec_off = opt_off + opt_sz

sections = []
for i in range(num_sec):
    s = sec_off + i * 40
    vsz, va, rsz, ra = struct.unpack_from("<IIII", data, s + 8)
    sections.append((va, max(vsz, rsz), ra))

def rva_to_off(rva: int) -> int:
    for va, sz, ra in sections:
        if va <= rva < va + sz:
            return ra + (rva - va)
    raise ValueError(f"Unmapped RVA {hex(rva)}")

def read_cstr(off: int) -> str:
    end = data.find(b"\x00", off)
    return data[off:end].decode("ascii", errors="replace")

dlls = []
if imp_rva:
    cur = rva_to_off(imp_rva)
    while True:
        ilt, ts, fc, name_rva, iat = struct.unpack_from("<IIIII", data, cur)
        if ilt == 0 and name_rva == 0 and iat == 0:
            break
        dlls.append(read_cstr(rva_to_off(name_rva)))
        cur += 20

print("PE Imported DLLs:", ", ".join(dlls) if dlls else "(none)")
PY
