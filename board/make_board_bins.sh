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

BDENCODER="${BDENCODER:-/tmp/ath11k-bdencoder}"
if [ ! -s "$BDENCODER" ]; then
	curl -fsSL -o "$BDENCODER" \
		https://raw.githubusercontent.com/qca/qca-swiss-army-knife/master/tools/scripts/ath11k/ath11k-bdencoder
fi

for pair in "ipq5018:bdwlan.b10" "qcn6122:bdwlan.b60"; do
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
