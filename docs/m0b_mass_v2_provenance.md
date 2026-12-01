# m0b-mass v2 battery provenance (PRISSUE-74)

The four v2 manifests (`docs/m0b_mass_v2_full{,_nat}_{on,off}.json`,
~39k lines generated) are intentionally NOT committed. This file records
how to regenerate them bit-identically.

## Generating commands (repo root)

```sh
# breakdown-free ambient (Task-3 condition)
python scripts/gen_mass_battery.py --n-per-cell 50 --n-clean 300 --seed 1 \
  --battery-id m0b-mass-v2-full-off --manifest docs/m0b_mass_v2_full_off.json \
  --out artifacts/m0b_mass_v2_full_off.parquet
python scripts/gen_mass_battery.py --n-per-cell 50 --n-clean 300 --seed 1 \
  --sink-all-quality --couple-loss \
  --battery-id m0b-mass-v2-full-on --manifest docs/m0b_mass_v2_full_on.json \
  --out artifacts/m0b_mass_v2_full_on.parquet
# production ambient (naturals ON)
python scripts/gen_mass_battery.py --n-per-cell 50 --n-clean 300 --seed 1 \
  --natural-breakdowns \
  --battery-id m0b-mass-v2-fullnat-off --manifest docs/m0b_mass_v2_fullnat_off.json \
  --out artifacts/m0b_mass_v2_fullnat_off.parquet
python scripts/gen_mass_battery.py --n-per-cell 50 --n-clean 300 --seed 1 \
  --sink-all-quality --couple-loss --natural-breakdowns \
  --battery-id m0b-mass-v2-fullnat-on --manifest docs/m0b_mass_v2_fullnat_on.json \
  --out artifacts/m0b_mass_v2_fullnat_on.parquet
```

Seed: `1` for all four (master_seed field). 700 fault + 300 clean episodes
per arm (7 families x 2 rungs x 50/cell). Shards: 3 x `--shard-eps 400`
(default).

## Code version

`scripts/gen_mass_battery.py` at branch HEAD `ed988ce` (blob `db93427`),
which adds the `--natural-breakdowns` passthrough (default off). The two
breakdown-free manifests were generated before that flag existed, when
`enable_natural_breakdown=False` was hard-coded — behaviorally identical
to the current default-off (`git diff ca0d1b9 ed988ce` on the script is
flag-only, 7 lines).

## sha256 of the removed manifests (as generated)

- `docs/m0b_mass_v2_full_off.json`:
  `fc826b50dcba5ce374320881d242a7b0d86668dcb239c1db8f0e925fde805cb3`
- `docs/m0b_mass_v2_full_on.json`:
  `0137c6622c3ea3664854742c5ba016e5f88408be4d02f368683790253ac6d567`
- `docs/m0b_mass_v2_fullnat_off.json`:
  `c056b10e02dc281f1189b61f7b56ca8efdbc90512cda35d662d976a5937ff5ca`
- `docs/m0b_mass_v2_fullnat_on.json`:
  `972ae80cadb862ab7faa35916e240440985682ddf8a383cb98016193cbdf0ea1`

## Verified lineage (not just asserted)

- Fault/clean episode lists identical OFF vs ON (both ambients).
- OFF vs ON differ in exactly 200/700 rows: 100 quality `sink_all` +
  100 loss `couple_loss` (verified by row diff).
- The v2 verdict (SCOPED) and its SCOPE-flip reasoning live in the docs PR;
  this branch carries only manifests-by-provenance + comparison script.
