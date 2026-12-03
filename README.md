# boreal_si

Spectral-index tools for a geographic tile, designed to run as MAAP DPS jobs. There are two scripts:

| Script | What it does | Input `--src` |
|---|---|---|
| `calc_si.py` | Computes per-scene spectral indices (NDVI, EVI, …) from surface reflectance. | `landsat-sr`, `hls-sr` |
| `composite_si.py` | Builds per-year median and maximum composites of precomputed index (VI) products. | `landsat-vi`, `hls-vi` |
| `calc_trend.py` | Fits per-pixel linear trends to the yearly median or maximum composites. | `hls-vi-composite`, `landsat-vi-composite`, `combined-vi-composite` |

Each result is an Int16 Cloud Optimized GeoTIFF with a STAC item. Each job also writes one STAC catalog.

## Workflow
Trends of HLS vegetation indices (`--src hls-vi`, then `hls-vi-composite`): HLS VI scenes are masked and composited per year by `composite_si.py`, and `calc_trend.py` fits a per-pixel linear trend to the yearly composites. The figure source and the vector versions (PDF, SVG) are in `figures/`.

![Workflow from HLS VI query to annual composites to per-pixel trends](figures/hls_trend_workflow_horizontal.png)

## Setup

```bash
bash build_env.sh   # updates the 'python' conda env from dependencies.yml
```

Both scripts import `lpdaac_access.py` when they start. It reads `EARTHDATA_USERNAME` and `EARTHDATA_PASSWORD` from the MAAP secrets, logs in with `earthaccess`, gets temporary S3 credentials for LP DAAC and sets the GDAL options. The scripts therefore need to run in an environment where the MAAP secrets are available. HLS data is read from S3 with those credentials.

The temporary S3 credentials last about an hour. Both scripts check their age before reading each scene and get new ones when they are older than 50 minutes (`S3_CREDENTIAL_MAX_AGE` in `lpdaac_access.py`). If a refresh fails, a warning is logged and the old credentials are kept.

Landsat Collection 2 data is read from the requester-pays `usgs-landsat` S3 bucket, so the environment needs AWS credentials that can pay for those requests.

The temporary LP DAAC keys are set only for the `/vsis3/lp-prod-protected/` and `/vsis3/lp-prod-public/` paths (GDAL path-specific options). Reads from other buckets, such as `usgs-landsat` and the DPS outputs in `maap-ops-workspace` that `composite_si.py` reads for `landsat-vi`, use the job's own AWS role.

## Usage

### Per-scene indices (`calc_si.py`)

DPS (positional arguments):

```bash
bash run_calc.sh <tile> <indices> <start_year> <end_year> <start_date> <end_date> <src>
bash run_calc.sh 150W65N NDVI,EVI,NBR2 1990 2000 07-01 08-31 landsat-sr
bash run_calc.sh 14975W6525N NDVI 2020 2022 07-01 08-31 hls-sr
```

Directly:

```bash
python calc_si.py --tile 150W65N --indices NDVI,EVI --ys 1990 --ye 2000 \
    --ds 07-01 --de 08-31 --src landsat-sr --output ./output
```

| Argument | Required | Description |
|---|---|---|
| `--tile` | yes | Tile id; see [Tiles](#tiles). |
| `--indices` | no | Comma-separated index names, case-insensitive. Default: all indices in [Indices](#indices). |
| `--ys`, `--ye` | yes | First and last year (inclusive). |
| `--ds`, `--de` | yes | First and last day of the search window as `MM-DD`, applied to every year. |
| `--src` | yes | `landsat-sr` or `hls-sr`. |
| `--output` | yes | Output directory; created if missing. |

### Composites (`composite_si.py`)

DPS:

```bash
bash run_composite.sh <tile> <indices> <start_year> <end_year> <start_date> <end_date> <src>
bash run_composite.sh 150W65N NDVI,NDWI 2015 2020 07-01 08-31 hls-vi
```

Directly:

```bash
python composite_si.py --tile 150W65N --indices NDVI,NDWI --ys 2015 --ye 2020 \
    --ds 07-01 --de 08-31 --src hls-vi --output ./output
```

The arguments are the same as for `calc_si.py`, except that `--src` is `landsat-vi` or `hls-vi`. The default `--indices` is `NDVI,NDWI,NDMI,EVI,SAVI,MSAVI,NBR2,TVI`. NDSI is not available, because the VI products don't contain it.

The MAAP OGC runner calls the run scripts with named inputs instead (`run_calc.sh --tile 155W59N --indices NDVI,NDWI --ys 2000 --ye 2015 --ds 07-01 --de 08-31 --src landsat-sr`). When the first argument starts with `--`, the scripts pass all arguments through to the Python script unchanged; otherwise they read the 7 positional arguments above. A missing `--indices` uses the default list.

Both run scripts write to `./output` in the working directory.

### Trends (`calc_trend.py`)

DPS:

```bash
bash run_trend.sh <tile> <indices> <start_year> <end_year> <start_date> <end_date> <stat> <src> [n_min]
bash run_trend.sh 179W52N NDVI,EVI 2013 2026 07-01 08-31 med hls-vi-composite
bash run_trend.sh 179W52N NDVI 2000 2026 07-01 08-31 max combined-vi-composite 15
```

Directly:

```bash
python calc_trend.py --tile 179W52N --indices NDVI,EVI --ys 2013 --ye 2026 --ds 07-01 --de 08-31 \
    --stat med --src hls-vi-composite --output ./output
```

`--stat` is `med` or `max`, and `--ds`/`--de` select the composites of that window (`boreal_si:composite`, e.g. `Median of 07-01:08-31`). `--src` is a composite dataset from `sources.py`. The default `--indices` is `NDVI,NDWI,NDMI,EVI,SAVI,MSAVI,NBR2,TVI`; `--ye - --ys` must be at least 2. `--n_min` (default 10) is the minimum number of years with a valid value for a pixel to get a trend; it must be at least 3 and at most `ye - ys + 1`. An empty `--n_min` (as DPS passes for an unset optional input) uses the default. As with `run_composite.sh`, the MAAP OGC runner's named inputs are passed through unchanged.

`calc_trend.py` is based on [boreal_ndvi_trend.py](https://github.com/terraPulse/boreal_ndvi_trend/blob/main/boreal_ndvi_trend.py), with these differences:

- It uses one composite per year (for each index and statistic) instead of every acquisition.
- It reads no QA band, because the composites are already masked.
- It finds the composites in DPS STAC with `si_utils.search_dataset_items` instead of `earthaccess` or a file list. For `combined-vi-composite`, HLS composites are used where both exist.
- It takes `--stat` to fit trends to the median or the maximum composites.

The fit and its outputs are the same: per pixel, an ordinary least squares line `value = intercept + slope * year` with the two-sided p-value of the slope. Unlike the original, which needed every year from `ys` to `ye`, a pixel gets a trend when at least `--n_min` years have a valid value; years without a composite are skipped. Composites are read in 8 threads (`READ_THREADS`) and held as float32 (about 64 MB per year on a 1° tile).

## Tiles

Tiles are named by their upper-left (north-west) corner:

| Format | Example | Corner | Size |
|---|---|---|---|
| 1 degree | `150W65N` | 150° W, 65° N | 1° × 1° |
| 15 minute | `14975W6525N` | 149.75° W, 65.25° N | 0.25° × 0.25° |

In the 15-minute format the numbers are degrees × 100: five digits for the longitude and four for the latitude. Every output is in EPSG:4326 at 0.00025° (about 28 m). A 1° tile is 4000 × 4000 pixels and a 15-minute tile is 1000 × 1000.

## Sources

Defined in `sources.py` (`SOURCES`).

| `--src` | Used by | STAC API | Collections | Data |
|---|---|---|---|---|
| `landsat-sr` | `calc_si.py` | `https://landsatlook.usgs.gov/stac-server` | `landsat-c2l2-sr` | Landsat Collection 2 Level-2 surface reflectance |
| `hls-sr` | `calc_si.py` | `https://cmr.earthdata.nasa.gov/stac/LPCLOUD` | `HLSL30_2.0`, `HLSS30_2.0` | HLS v2.0 surface reflectance |
| `landsat-vi` | `composite_si.py`, output scaling of `calc_si.py` | `https://dps-stac.maap-project.org` | `pswang__boreal_si_calc_<n>__main`, looked up at run time | Landsat indices written by `calc_si.py` (algorithm `boreal_si_calc`) |
| `landsat-vi-composite` | written by `composite_si.py --src landsat-vi` | `https://dps-stac.maap-project.org` | `pswang__boreal_si_composite*__main`, looked up at run time; filter `boreal_si:source_collection = 'landsat-vi'` | Per-year median, maximum and count of `landsat-vi` |
| `hls-vi-composite` | written by `composite_si.py --src hls-vi` | `https://dps-stac.maap-project.org` | `pswang__boreal_si_composite*__main`, looked up at run time; filter `boreal_si:source_collection = 'HLSL30_VI_2.0,HLSS30_VI_2.0'` | Per-year median, maximum and count of `hls-vi` |
| `combined-vi-composite` | for analyses over the whole record | `https://dps-stac.maap-project.org` | `landsat-vi-composite` and `hls-vi-composite` | HLS composites where both exist, otherwise Landsat |
| `hls-vi` | `composite_si.py`, output scaling of `calc_si.py` | `https://cmr.earthdata.nasa.gov/stac/LPCLOUD` | `HLSL30_VI_2.0`, `HLSS30_VI_2.0` | HLS v2.0 vegetation indices |

For `hls-vi`, `composite_si.py` does not use the STAC API. It searches CMR's granule API (`https://cmr.earthdata.nasa.gov/search/granules.umm_json`) directly, with one request per collection that covers the `--ds` to `--de` window of every year (up to 2000 granules per page). A 14-year job therefore sends 2 search requests instead of about 30. The results are the same scenes and asset links as the STAC search. This is set by `cmr_provider` and `cmr_collections` in `sources.py`; sources without them (`landsat-vi`) still use the STAC API, one search per year.

Before searching, each `composite_si.py` job waits a random 0 to 2 minutes (`SEARCH_START_JITTER`), so that many jobs started together do not search at the same moment.

STAC and CMR searches wait and retry when the server throttles them. CMR answers requests over its rate limit with HTTP 429 and a `Retry-After` header ([CMR request moderation](https://cmr.earthdata.nasa.gov/search/site/docs/search/api.html#request-moderation)). `open_stac_client` and `search_cmr_by_year` in `si_utils.py` wait at least the time in that header. While the failures continue, the wait also grows as 2, 4, 8, … seconds up to 120 s, plus random jitter of up to 50% so that parallel jobs do not retry at the same moment. It retries up to 30 times, so a persistent throttle is waited out for about 50 minutes. HTTP 500, 502, 503 and 504 and connection errors are retried the same way. Each wait is logged as a warning. If all retries fail, the job stops with an error.

For each source, `sources.py` defines the band or index assets, the QA asset and bits, the nodata values, `scale_factor` and `offset` (value = `scale_factor` × DN + `offset`), and the valid DN range (`val_min` to `val_max`).

`calc_si.py` reads the bands of the `-sr` source. It writes its results using the scale, valid range and nodata of the matching `-vi` source (`landsat-sr` → `landsat-vi`, `hls-sr` → `hls-vi`). Index values are therefore stored as `index / scale_factor` (that is, index × 10000) in Int16, truncated toward zero. Results outside `val_min` to `val_max` (−10000 to 10000) become nodata (−19999).

`calc_si.py` sets pixels flagged in QA as cloud, cloud-adjacent (dilated cloud) or cloud shadow to nodata (`SI_CALC_MASK` in `si_utils.py`). Snow/ice and water pixels are kept, and the scene's QA band is saved as a separate `_pixel_qa` COG so that those flags can be applied later. `composite_si.py` sets pixels flagged as cloud, cloud-adjacent, cloud shadow, snow/ice or water to nodata (`DEFAULT_MASK`).

## Indices

Index names are case-insensitive on the command line and are written in upper case in outputs.

| Name | Equation (surface reflectance) |
|---|---|
| `NDVI` | (nir08 − red) / (nir08 + red) |
| `EVI` | 2.5 (nir08 − red) / (nir08 + 6 red − 7.5 blue + 1) |
| `SAVI` | 1.5 (nir08 − red) / (nir08 + red + 0.5) |
| `MSAVI` | 0.5 (2 nir08 + 1 − √((2 nir08 + 1)² − 8 (nir08 − red))) |
| `NDWI` | (green − nir08) / (green + nir08) |
| `NDMI` | (nir08 − swir16) / (nir08 + swir16) |
| `NBR2` | (swir16 − swir22) / (swir16 + swir22) |
| `TVI` | 0.5 (120 (nir08 − green) − 200 (red − green)) |
| `NDSI` | (green − swir16) / (green + swir16) |

The equations and band lists are defined in `si_utils.py` (`INDEX_EQUATIONS`, `INDEX_BANDS`).

**NDSI is not fully supported yet.** `calc_si.py` now keeps snow/ice pixels and saves the QA band, so NDSI is computed over snow. `composite_si.py` still masks snow/ice, and the HLS-VI products have no NDSI.

## Outputs

All index COGs are Int16 and LZW-compressed, with nodata −19999. The exceptions are the `_cnt` composite counts and the `_pixel_qa` QA bands (see below). `composite_si.py` writes a STAC item next to each COG, with the same name and a `.json` extension. `calc_si.py` writes one STAC item per scene (see below).

`calc_si.py`, for each scene and index:

- `<tile>_<year>_<scene_id>.json`: one STAC item for the scene, with one asset per index (key = index name, e.g. `NDVI`) and the asset `pixel_qa`. Its properties are `boreal_si:tile`, `boreal_si:year`, `boreal_si:source_item` (the Landsat or HLS scene id), `boreal_si:source_collection`, `boreal_si:indices` and `boreal_si:scale_factor`.
- `<tile>_<year>_<scene_id>_<INDEX>.tif`
- `<tile>_<year>_<scene_id>_pixel_qa.tif`, once per scene: the source QA band (`qa_pixel` for `landsat-sr`, `Fmask` for `hls-sr`) warped to the tile grid, with its original values and data type (UInt16 for Landsat, Byte for HLS) and the source's QA nodata (1 for Landsat, 255 for HLS). The bit meanings are in `qa_bits` in `sources.py`. Its raster `scale` is 1.

`composite_si.py`, for each year and index (per-pixel statistic over all usable scenes in the window, ignoring masked pixels):

- `<tile>_<year>_<INDEX>_med.tif`: median, truncated toward zero to an integer.
- `<tile>_<year>_<INDEX>_max.tif`: maximum.
- `<tile>_<year>_<INDEX>_cnt.tif`: number of valid acquisitions used for each pixel. Int16 with nodata 0 (not −19999) and no scaling, so its STAC raster `scale` is 1.

`composite_si.py` works on acquisitions, not granules. One HLS overpass is split over several MGRS tiles, so a 1° tile gets up to 4 granules per acquisition (for 167W65N in 2020, 138 granules in 52 acquisitions). Granules with the same sensor and acquisition time in their id are mosaicked into one array with a single `gdal.Warp`. Each acquisition is therefore counted once in the median, maximum and count, also where adjacent MGRS tiles overlap. For `landsat-vi`, Landsat scenes of one overpass (same sensor, path and date in `boreal_si:source_item`, different rows) are merged the same way. Items of neighbouring tiles that the padded search box finds are dropped by their `boreal_si:tile`.

MAAP deploys a registered algorithm under a numbered name (for example `boreal_si_calc_1218`), and DPS STAC names the collection after it (`pswang__boreal_si_calc_1218__main`). The number is not known in advance and may change when the algorithm is registered again. For `landsat-vi`, `composite_si.py` therefore lists the collections in the DPS user catalog (`https://dps-stac.maap-project.org/catalogs/user-pswang/collections`) once at start-up and uses the one whose id matches `LANDSAT_VI_PATTERN` (`pswang__boreal_si_calc*__main`, in `sources.py`). If none or more than one matches, the job stops with an error that lists the collections it found.

For each year the QA (Fmask) mask of an acquisition is read once and reused for every index, kept as packed bits. An acquisition with no usable pixel in the tile (all cloud, or outside the tile) is skipped for the remaining indices without reading them. Acquisitions are read from S3 in `READ_THREADS` (8) parallel threads. These reads do not go to CMR, so they do not count toward its search rate limit. Each warp also overlaps reading and warping (`multithread=True`). `lpdaac_access.py` sets `GDAL_HTTP_MERGE_CONSECUTIVE_RANGES=YES` and a 256 MB `CPL_VSIL_CURL_CACHE_SIZE`, and COGs are compressed with all CPUs (`NUM_THREADS=ALL_CPUS`).

The median, maximum and count are computed from the sorted Int16 values of each pixel in blocks of rows, without masked arrays (about 6 times faster than `np.ma.median`, with identical results). The block size is chosen from the number of acquisitions so that the arrays stay within `MEMORY_BUDGET` (10 GiB, in `composite_si.py`). On a 1° tile, 150 acquisitions measured a peak of about 9 GiB, which leaves room for the reads in flight on a 16 GiB machine. Above about 320 acquisitions per tile and year the held arrays alone exceed the budget, and a warning is logged. A pixel with no valid observation is nodata. In `composite_si.py` a pixel is masked when it is flagged in QA or outside `val_min` to `val_max`.

The composites are their own datasets in `sources.py`, separate from the datasets they are composited from: `composite_si.py` writes `landsat-vi-composite` from `landsat-vi` and `hls-vi-composite` from `hls-vi` (`OUTPUT_DATASET`), and its STAC Collection takes the title and description of that dataset. Each composite item's `boreal_si:composite` property names its statistic and window, for example `Median of 07-01:08-31`, `Maximum of 07-01:08-31` or `Count of valid scenes, 07-01:08-31`.

Both composite datasets come from the one `boreal_si_composite` algorithm, so DPS STAC publishes them into the same collection (`{username}__{algorithm_name}__{algorithm_version}`; it ignores the collection id that the job writes). They are told apart by `boreal_si:source_collection`: `landsat-vi` for Landsat composites and `HLSL30_VI_2.0,HLSS30_VI_2.0` for HLS composites. DPS STAC keys items by their id within a collection, and a later job replaces an item with the same id. The COG and JSON file names are the same for both sources (`<tile>_<year>_<INDEX>_<stat>`), but the Landsat item ids end in `_lc2` (`<tile>_<year>_<INDEX>_<stat>_lc2`), so both can be kept for the years that both cover. HLS item ids are unchanged, matching the HLS composites already published. To select one of them:

```python
client.search(collections=['pswang__boreal_si_composite__main'],
              filter={'op': '=', 'args': [{'property': 'boreal_si:source_collection'}, 'landsat-vi']},
              filter_lang='cql2-json')
```

`combined-vi-composite` combines the two composite datasets for analyses that span the whole record (Landsat from 2000, HLS from 2013). `si_utils.search_dataset_items(name, tile, ys, ye)` returns the items of a dataset for one tile and a range of years as `(dataset name, item)` pairs. It searches DPS STAC by the tile's bbox (shrunk by 0.001° so that neighbouring tiles do not match) and the years' datetime range, which DPS STAC answers from its indexes in about a second, and then keeps the items whose `boreal_si:tile` and `boreal_si:year` match. A filter on those two properties instead was slow enough to time out (HTTP 503). For `combined-vi-composite` it searches `hls-vi-composite` and then `landsat-vi-composite` (`combine` in `sources.py`, highest priority first) and keeps one item per year, `boreal_si:index` and `boreal_si:composite`: the HLS one where both have it (2013–2015), otherwise the Landsat one. The choice is made per index from the items that exist, so NDSI, which only the Landsat composites have for now, comes from Landsat; once HLS NDSI composites are published, HLS takes over NDSI for the overlapping years without a code change.

The pattern `COMPOSITE_PATTERN` (`pswang__boreal_si_composite*__main`) also matches a numbered collection that a later registration creates (for example `pswang__boreal_si_composite_1300__main`). For datasets with a filter, every matching collection is searched, so HLS composites in the old collection and Landsat composites in a new one are both found.

`calc_trend.py`, for each tile, index and statistic:

- `<tile>_<ys>_<ye>_<src>_<INDEX>_<stat>_slope.tif`: slope in index units per year (Float32, nodata −19999).
- `<tile>_<ys>_<ye>_<src>_<INDEX>_<stat>_intercept.tif`: intercept in index units at year 0 (Float32, nodata −19999).
- `<tile>_<ys>_<ye>_<src>_<INDEX>_<stat>_pval.tif`: two-sided p-value of the slope (Float32, nodata −19999).
- `<tile>_<ys>_<ye>_<src>_<INDEX>_<stat>_num.tif`: number of years with a valid value (UInt16, nodata 0).
- `<tile>_<ys>_<ye>_<src>_<INDEX>_<stat>.json`: one STAC item with the four files as assets `slope`, `intercept`, `pval` and `num`. Its properties are `boreal_si:tile`, `boreal_si:index`, `boreal_si:composite`, `boreal_si:source_collection` (set from `--src`: `landsat-vi` for `landsat-vi-composite`, `HLSL30_VI_2.0,HLSS30_VI_2.0` for `hls-vi-composite`, and `landsat-vi,HLSL30_VI_2.0,HLSS30_VI_2.0` for `combined-vi-composite`, whatever years the composites found cover), `boreal_si:start_year`, `boreal_si:end_year` and `boreal_si:min_years` (the `--n_min` used), with `start_datetime` and `end_datetime` spanning the years (start of the first window to end of the last) and `datetime` equal to `end_datetime`.

For each job, `catalog.json` is a self-contained STAC catalog with one STAC Collection (`collection.json`) that links all items written by the job. All links and asset hrefs are relative, as the [DPS STAC ingestion](https://docs.maap-project.org/en/develop/technical-tutorials/dps-tutorial/dps-stac-metadata/) requires. DPS publishes the items in the collection `{username}__{algorithm_name}__{algorithm_version}` (for example `pswang__boreal_si_calc_1218__main` and `pswang__boreal_si_composite__main`), with the title, description and license from `STAC_COLLECTION` in `calc_si.py`, and for composites from `collection_meta` of the output dataset in `sources.py`. DPS rewrites the asset hrefs to absolute `s3://maap-ops-workspace/...` URLs and adds its own `maap-dps:*` properties and a `dps-metadata` asset.

Each STAC item uses the projection and raster extensions, with raster `scale` equal to `scale_factor` (0.0001), and these properties:

| Property | Value |
|---|---|
| `boreal_si:tile` | Tile id. |
| `boreal_si:year` | Year. |
| `boreal_si:index` | Index name. |
| `boreal_si:composite` | `None` for per-scene outputs. For composites a description such as `Median of 07-01:08-31`. |
| `boreal_si:scale_factor` | The source's `scale_factor`. |
| `boreal_si:source_item` | Source scene id, or `Composite`. |
| `boreal_si:source_collection` | Source STAC collection (comma-separated for composites). |

The item `datetime` is the scene's acquisition date for per-scene outputs. For composites it is the first day of the search window (`<year>-<ds>`).

If a scene has a missing or unreadable asset, it is skipped with a warning and the job continues. If a STAC item cannot be written, an error is logged and the COG is kept.

## Files

| File | Purpose |
|---|---|
| `calc_si.py` | Scene search, index calculation, COG and STAC writing (per scene) |
| `composite_si.py` | Median and maximum composites of VI products |
| `calc_trend.py` | Per-pixel linear trends of the yearly composites |
| `sources.py` | Source configurations (`SOURCES`, `SourceConfig`) |
| `si_utils.py` | Index definitions, QA masking, warping, band loading, COG writing |
| `tile_utils.py` | Tile id parsing and bounds |
| `stac_output.py` | STAC item and catalog generation |
| `lpdaac_access.py` | Earthdata login, LP DAAC S3 credentials (refreshed every 50 minutes) and GDAL options; logs in on import |
| `run_calc.sh` | DPS entry point for `calc_si.py` |
| `run_composite.sh` | DPS entry point for `composite_si.py` |
| `run_trend.sh` | DPS entry point for `calc_trend.py` |
| `build_env.sh` | Conda environment update |
| `dependencies.yml` | Conda dependencies |
