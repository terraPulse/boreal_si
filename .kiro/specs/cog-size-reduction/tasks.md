# Implementation Plan: COG Size Reduction

## Overview

Add a lossless predictor to every COG written by `write_cog`, and skip scenes with no valid pixels in `process_scene`. Verify with throwaway scripts in `/tmp`. The repo has no test layout, so no tests are added to the repo. The code changes were committed and pushed to `main` as da995c3.

## Tasks

- [x] 1. Add the predictor to write_cog
  - In `si_utils.py`, change `creationOptions` to `['COMPRESS=LZW', 'PREDICTOR=YES', 'NUM_THREADS=ALL_CPUS']`
  - Update the `write_cog` docstring to mention LZW with a predictor (horizontal differencing for integers, floating point for Float32), lossless
  - Keep tabs for indentation
  - _Requirements: 1.1, 1.2, 1.3, 1.5, 3.3_

- [x] 2. Skip scenes with no valid pixels in process_scene
  - In `calc_si.py`, right after `mask_array = mask_qa(...)`, return `[]` when `not (~mask_array & (qa_array != source.qa_nodata)).any()`
  - Log `f'Skipping {scene_id}: no valid pixels on {tile}'` at INFO level before returning
  - Place the check before `load_band` calls and any `write_cog` call
  - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.1, 3.2_

- [x] 3. Verify with throwaway scripts
  - [x] 3.1 Write `/tmp/verify_write_cog.py` (not in the repo) that checks write_cog
    - For synthetic Int16, UInt16, Byte and Float32 arrays, call `write_cog` into a temp dir, read back with GDAL and assert exact equality
    - Assert `GetMetadata('IMAGE_STRUCTURE')` shows `COMPRESSION=LZW` and `PREDICTOR` 2 for integer types and 3 for Float32
    - **Property 1: COG write round trip is lossless**
    - **Property 2: Predictor matches data type**
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.4**

  - [x] 3.2 Write `/tmp/verify_process_scene.py` to check process_scene skipping
    - Mock `load_qa` and `load_band` (and `lpdaac_access` if import needs it); use an all-`qa_nodata` array and an all-cloud array
    - Assert the return value is `[]`, the output dir stays empty, and `load_band` is not called
    - Add a Landsat-style case where fill is 1 (fill bit only) to confirm it is skipped
    - Add a case with one valid pixel and assert `load_band` is called
    - **Property 3: Scenes without valid pixels produce no output**
    - **Validates: Requirements 2.1, 2.3, 2.4, 2.5, 2.6**

  - [x] 3.3 Run both scripts and report results
    - Run both from `/tmp` with the project environment (set `PROJ_DATA` and `PROJ_LIB` if GDAL cannot find `proj.db`), fix any failure in tasks 1 or 2, then remove the scripts and temp files
    - _Requirements: 1.4, 2.4_

## Notes

- No changes to `calc_si_dps_job.py` or `composite_si_dps_jobs.py`.
- Item IDs, STAC properties, collection metadata, file names, nodata values and scale factors stay unchanged.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1", "2"] },
    { "id": 1, "tasks": ["3.1", "3.2"] },
    { "id": 2, "tasks": ["3.3"] }
  ]
}
```
