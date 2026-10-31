#!/bin/bash
cd /home/lenovo/c3_scratch/u8
for p in "smoke_mtp2 smoke_mtp2b" "smoke_nomtp smoke_nomtpb"; do
  set -- $p; [ -d $2 ] || continue; echo "$1 vs $2"; python3 u8_consist.py $1 $2 | tr -d '\n'; echo
done
