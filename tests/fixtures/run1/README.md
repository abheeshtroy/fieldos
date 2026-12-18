# Run 1 fixture: Richmond-area hospitals

The two public source files from the M0 candidate A practice run, copied exactly as published.

- `file1_cms_richmond_area.csv`: 12 rows from CMS "Hospital General Information" (Aug 2026), first 11 columns.
- `file2_hifld_richmond_area.csv`: 23 rows from HIFLD hospitals (last updated 2020), some columns dropped.

This is a regression fixture, not proof of anything: the engine should reproduce a result we already understand. 35 input records in total.

`outcomes.csv` is run 1's hand-made answer: what happened to each of the 35 input records (used, merged, split, excluded, unresolved), with the output records it went to and the reason. Converted from run 1's `row_disposition.csv` into the format `fieldos import-outcomes` reads. Records are picked by ID (`Facility ID` in CMS, `ID` in HIFLD).
