# Requirements Document

## Introduction

The boreal_si_calc outputs are too large: 21 tiles failed DPS STAC ingestion because their catalogs exceed 500 items. This feature reduces output size in two ways. It adds a lossless predictor to every COG written by `write_cog`, and it skips scenes that have no valid pixel on the tile. Item IDs, STAC properties, collection metadata, file names, nodata values, scale factors, and the composite and trend algorithms do not change.

## Glossary

- **COG_Writer**: The function `write_cog` in `si_utils.py`, shared by `calc_si.py`, `composite_si.py` and `calc_trend.py`.
- **Scene_Processor**: The function `process_scene` in `calc_si.py`.
- **QA_Array**: The source QA band of a scene, warped to the tile grid.
- **QA_Nodata**: The `qa_nodata` value of the source, which marks fill pixels in the QA_Array.
- **Valid_Pixel**: A pixel that is not equal to QA_Nodata and has none of the cloud, dilated_cloud or shadow QA flags set. Snow and water pixels are Valid_Pixels.
- **Predictor**: The GDAL COG creation option `PREDICTOR=YES`, which selects horizontal differencing for integer data and the floating-point predictor for Float32 data.

## Requirements

### Requirement 1: Lossless predictor in COG output

**User Story:** As a pipeline operator, I want smaller COG files, so that catalogs stay within the size DPS can ingest.

#### Acceptance Criteria

1. WHEN THE COG_Writer writes an array, THE COG_Writer SHALL create the COG with LZW compression and the Predictor enabled.
2. WHEN THE COG_Writer writes an Int16, UInt16 or Byte array, THE COG_Writer SHALL produce a COG whose TIFF predictor is horizontal differencing.
3. WHEN THE COG_Writer writes a Float32 array, THE COG_Writer SHALL produce a COG whose TIFF predictor is floating point.
4. WHEN a COG written by THE COG_Writer is read back, THE COG_Writer output SHALL contain pixel values identical to the input array.
5. THE COG_Writer docstring SHALL state that the COG uses LZW compression with the Predictor.

### Requirement 2: Skip scenes with no valid pixels

**User Story:** As a pipeline operator, I want scenes without usable pixels on a tile to produce no output, so that catalogs contain fewer items.

#### Acceptance Criteria

1. WHEN THE Scene_Processor has loaded the QA_Array, THE Scene_Processor SHALL determine whether the scene has at least one Valid_Pixel before loading any index band.
2. IF the scene has no Valid_Pixel, THEN THE Scene_Processor SHALL log at INFO level that the scene is skipped because it has no valid pixels on the tile, naming the scene ID and the tile.
3. IF the scene has no Valid_Pixel, THEN THE Scene_Processor SHALL return an empty list.
4. IF the scene has no Valid_Pixel, THEN THE Scene_Processor SHALL write no index COG, no pixel_qa COG and no item JSON file.
5. WHEN the scene has at least one Valid_Pixel, THE Scene_Processor SHALL write the same files and item as before this change.
6. THE Scene_Processor SHALL count pixels equal to QA_Nodata as not valid, regardless of their QA flag bits.

### Requirement 3: Compatibility with existing outputs

**User Story:** As a maintainer, I want the change confined to size reduction, so that existing results and metadata stay compatible.

#### Acceptance Criteria

1. THE System SHALL keep item IDs, STAC properties, collection metadata, output file names, nodata values and scale factors unchanged.
2. THE System SHALL keep the composite and trend algorithms unchanged.
3. THE System SHALL use LZW as the only compression method.
