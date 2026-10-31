#!/bin/bash
cd /home/lenovo/c3_scratch/u8
for p in "smoke_nomtp smoke_mtp2" "smoke_nomtp smoke_mtp3" "smoke_mtp2 smoke_mtp3"; do
  set -- $p; echo "$1 vs $2"; python3 u8_consist.py $1 $2 | tr -d '\n'; echo
done
