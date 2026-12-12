#!/bin/bash
# Runs INSIDE the repair Job, against the Longhorn volume handed in as a RAW BLOCK
# device (volumeMode: Block), so kubelet never tries -- and fails -- to fsck+mount it.
#   MODE=diagnose  e2fsck -fn only. Read-only. Always exits 0 and prints RESULT.
#   MODE=preen     e2fsck -f -p (fixes only what is safe); must end clean.
#   MODE=repair    preen, then -f -y if preen exits with the "uncorrected" bit; must end clean.
# e2fsck exit codes: 0 clean, 1 corrected, 2 corrected+reboot, 4 uncorrected, 8 operational, 16 usage, 32 cancelled.
set -u
DEV="${DEVICE:-/dev/fsck-target}"
MODE="${MODE:-diagnose}"

[ -b "$DEV" ] || { echo "FSCK_REPAIR result=failed reason=not_a_block_device dev=$DEV"; exit 1; }
command -v e2fsck >/dev/null || { echo "FSCK_REPAIR result=failed reason=e2fsck_missing"; exit 1; }
case "$MODE" in diagnose|preen|repair) ;; *) echo "FSCK_REPAIR result=failed reason=bad_mode mode=$MODE"; exit 1 ;; esac

echo "FSCK_REPAIR phase=before mode=$MODE dev=$DEV"
e2fsck -f -n "$DEV"; before=$?
echo "FSCK_REPAIR phase=before rc=$before"
if [ "$MODE" = "diagnose" ]; then
  if [ "$before" -eq 0 ]; then echo "FSCK_REPAIR result=clean"; else echo "FSCK_REPAIR result=errors rc=$before"; fi
  exit 0
fi
if [ "$before" -eq 0 ]; then echo "FSCK_REPAIR result=clean_nothing_to_do"; exit 0; fi

e2fsck -f -p "$DEV"; rc=$?
echo "FSCK_REPAIR phase=preen rc=$rc"
if [ $((rc & 4)) -ne 0 ] || [ $((rc & 8)) -ne 0 ]; then
  if [ "$MODE" = "repair" ]; then
    e2fsck -f -y "$DEV"; rc=$?
    echo "FSCK_REPAIR phase=yes rc=$rc"
  fi
fi

e2fsck -f -n "$DEV"; after=$?
echo "FSCK_REPAIR phase=after rc=$after"
if [ "$after" -eq 0 ]; then echo "FSCK_REPAIR result=repaired"; exit 0; fi
echo "FSCK_REPAIR result=failed reason=still_inconsistent rc=$after"
exit 1
