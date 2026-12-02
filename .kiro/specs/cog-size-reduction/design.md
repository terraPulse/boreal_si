# Design Document

## Overview

Two small edits in existing Python modules (tabs for indentation). No new modules, no new dependencies.

1. `si_utils.write_cog`: add `PREDICTOR=YES` to the COG creation options. The GDAL COG driver maps this to predictor 2 (horizontal differencing) for integer types and predictor 3 (floating point) for Float32. Both are lossless. LZW stays as the compressor.
2. `calc_si.process_scene`: after the QA band is read and masked, return early when no pixel is valid.

## Architecture

`write_cog` is shared by `calc_si.py` (Int16 indices, Byte/UInt16 pixel_qa), `composite_si.py` (Int16 composites, Byte/UInt16 counts) and `calc_trend.py` (Float32 trends). Changing it once covers all outputs.

`process_scene` flow after the change:

1. `load_qa` and `mask_qa` (unchanged).
2. Compute `valid = ~mask_array & (qa_array != source.qa_nodata)`.
3. If `not valid.any()`, log and return `[]`.
4. Otherwise load bands, compute and write indices, pixel_qa and the item (unchanged).

## Components and Interfaces

### write_cog (si_utils.py)

Signature unchanged: `write_cog(array, gt, wkt, cog_file, nodata=NODATA)`.

```python
gdal.Translate(part, mem, format='COG',
			   creationOptions=['COMPRESS=LZW', 'PREDICTOR=YES', 'NUM_THREADS=ALL_CPUS'])
```

The docstring gains a sentence: the COG is LZW-compressed with a predictor (horizontal differencing for integers, floating point for Float32), which is lossless.

### process_scene (calc_si.py)

Signature and return type unchanged (`list` of item paths).

```python
qa_array, gt, wkt = load_qa(item_dict, source, qa_options)
mask_array = mask_qa(qa_array, source.qa_bits, SI_CALC_MASK)
if not (~mask_array & (qa_array != source.qa_nodata)).any():
	logger.info(f'Skipping {scene_id}: no valid pixels on {tile}')
	return []
```

Why the explicit `qa_nodata` comparison: `mask_qa` only tests the listed flag bits. HLS Fmask fill is 255, which has every bit set, so it is already masked. Landsat `qa_pixel` fill is 1 (fill bit only), which `SI_CALC_MASK` does not flag. Without the comparison, an all-fill Landsat scene would count as valid.

The caller `calc_index` already extends `item_files` with the returned list, so an empty list needs no change there.

## Data Models

None changed. STAC item, asset and collection structures stay the same.

## Error Handling

- The skip path does no I/O, so it cannot leave partial files.
- Failures in `load_qa` still propagate to the existing `except` in `calc_index`, which logs "Skipping ..." as a warning.
- `write_cog` keeps its `.part` temp file and cleanup.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: COG write round trip is lossless

For any Int16, UInt16, Byte or Float32 array, writing it with `write_cog` and reading it back yields an array equal to the input.

**Validates: Requirements 1.4**

### Property 2: Predictor matches data type

For any array written with `write_cog`, the output COG uses LZW compression, predictor 2 for integer types and predictor 3 for Float32.

**Validates: Requirements 1.1, 1.2, 1.3**

### Property 3: Scenes without valid pixels produce no output

For any QA array in which every pixel is either equal to `qa_nodata` or has a cloud, dilated_cloud or shadow flag set, `process_scene` returns an empty list and creates no file in the output directory.

**Validates: Requirements 2.1, 2.3, 2.4, 2.6**

## Testing Strategy

The repo has no test layout, so verification uses a throwaway script run from `/tmp`, not committed to the repo. It covers:

- Round trip and predictor metadata (`gdal.Open(...).GetMetadata('IMAGE_STRUCTURE')`, keys `COMPRESSION` and `PREDICTOR`) for small synthetic Int16, UInt16, Byte and Float32 arrays.
- `process_scene` with `load_qa` and `load_band` mocked: an all-fill QA array and an all-cloud QA array must return `[]`, write nothing, and never call `load_band`.
- A scene with at least one valid pixel still proceeds past the check (mocked `load_band`, expecting a call).

Property tests use small randomized inputs in the script, at least 100 iterations where cheap. The skipped-scene check is an example-based test with mocks because it involves file I/O.
