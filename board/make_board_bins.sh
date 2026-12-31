#!/bin/sh
# Rebuild board-unicom_vs010.ipq5018 / .qcn6122 from the base64-stored stock
# board data (bdwlan.b10 = IPQ5018 2.4 GHz, bdwlan.b60 = QCN6102/QCN6122 5 GHz)
# with Qualcomm's ath11k-bdencoder.
#
# Board data (this directory) is per board model and ships in the firmware
# package. Calibration data is per unit: it lives in flash 0:ART (mtd13) and
# is read on the router at boot (11-ath11k-caldata) - it is NOT here and must
# be backed up from your own router.
set -e
cd "$(dirname "$0")"

for f in bdwlan.b10 bdwlan.b60; do
	[ -f "$f" ] || base64 -d "$f.b64" > "$f"
done

# The stock QCN6122 board data (bdwlan.b60) has ANTENNACHAIN_AXIS_Z = 0x03 at
# BDF offset 0x45c. WLAN.HK.2.7 QCN6122 firmware asserts on it
# (phyrf_bdf.c: axis_value == ANTENNACHAIN_AXIS_Z) and the 5 GHz radio never
# starts. Clear the field and update the 2-byte BDF checksum at 0xa exactly
# the way caldata.sh's caldata_patch_data "0000" 0x45c 0xa does.
python3 - bdwlan.b60 bdwlan.b60.patched <<'PY'
import sys
d = bytearray(open(sys.argv[1], "rb").read())
assert len(d) >= 0x460 and d[0x45c:0x460] == bytes([3, 0, 0, 0]), d[0x45c:0x460].hex()
d[0x45c:0x460] = bytes(4)
d[0xa] ^= 0x03          # xor of old data (03 00) ^ xor of new data (00 00)
open(sys.argv[2], "wb").write(d)
PY

BDENCODER="${BDENCODER:-/tmp/ath11k-bdencoder}"
if [ ! -s "$BDENCODER" ]; then
	curl -fsSL -o "$BDENCODER" \
		https://raw.githubusercontent.com/qca/qca-swiss-army-knife/master/tools/scripts/ath11k/ath11k-bdencoder
fi

for pair in "ipq5018:bdwlan.b10" "qcn6122:bdwlan.b60.patched"; do
	suffix="${pair%%:*}"
	src="${pair#*:}"
	cat > /tmp/map_${suffix}.json <<EOF
[
  {
    "board": [
      {
        "names": ["bus=ahb,qmi-chip-id=0,qmi-board-id=255", "variant=Unicom-VS010"],
        "data": "$PWD/$src"
      }
    ]
  }
]
EOF
	python3 "$BDENCODER" -c /tmp/map_${suffix}.json -o board-unicom_vs010.${suffix}
	python3 "$BDENCODER" -i board-unicom_vs010.${suffix}
	base64 board-unicom_vs010.${suffix} > board-unicom_vs010.${suffix}.b64
	rm -f board-unicom_vs010.${suffix}
done

rm -f bdwlan.b60.patched
