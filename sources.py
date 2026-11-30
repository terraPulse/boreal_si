"""Dataset configurations for boreal_si: the Landsat and HLS inputs, and the boreal_si outputs in DPS STAC."""
from dataclasses import dataclass

COMMON_BANDS = ('blue', 'green', 'red', 'nir08', 'swir16', 'swir22')
COMMON_VIS = ('NDVI', 'NDWI', 'NDMI', 'EVI', 'SAVI', 'MSAVI', 'NBR2', 'TVI')
ALL_VIS = COMMON_VIS + ('NDSI',)

# DPS STAC. MAAP deploys an algorithm as <name>_<number> (e.g. boreal_si_calc_1218), and DPS names the
# collection {username}__{deployed name}__{version}, so the number is not known in advance. Datasets in
# DPS STAC are therefore found by pattern in the user's DPS catalog (si_utils.resolve_collection).
DPS_STAC_URL = 'https://dps-stac.maap-project.org'
DPS_USER = 'pswang'
LANDSAT_VI_PATTERN = 'pswang__boreal_si_calc*__main'
# Both composite datasets are written by the one composite_si.py algorithm (boreal_si_composite), so
# they share its DPS collection(s). The pattern matches the current pswang__boreal_si_composite__main and
# any numbered collection from a later registration (pswang__boreal_si_composite_<n>__main). The two
# datasets are told apart by boreal_si:source_collection, and their item ids differ (_lc2 for Landsat).
COMPOSITE_PATTERN = 'pswang__boreal_si_composite*__main'

_COMPOSITE_DESCRIPTION = ('Per-year median, maximum and count of valid acquisitions of spectral indices on '
						  'boreal tiles, in EPSG:4326 at 0.00025 degrees. Each item is one statistic (property '
						  'boreal_si:composite, e.g. "Median of 07-01:08-31", "Maximum of 07-01:08-31" or "Count '
						  'of valid scenes, 07-01:08-31") of one index for one tile and year, with the '
						  'index as its only asset. Median and maximum are Int16 (scale 0.0001, nodata -19999); '
						  'count is Int16 with nodata 0. Composited from ')


@dataclass(frozen=True)
class SourceConfig:
	"""Everything that differs between datasets."""
	stac_url: str
	collections: tuple
	band_assets: dict   # STAC collection id -> {common band name: asset key}
	qa_asset: str
	qa_bits: dict       # mask name -> bit position in the QA band
	qa_nodata: int
	band_nodata: int
	scale_factor: float        # value = scale_factor * DN + offset
	offset: float
	val_min: int        # valid DN range (inclusive)
	val_max: int
	# Optional: search CMR's granule API directly instead of the STAC API (one request per collection
	# for all years, instead of one or more per year). STAC collection id -> (CMR short name, version).
	cmr_provider: str = None
	cmr_collections: dict = None
	# Optional: collections whose id is only known as a pattern. collections and band_assets then hold
	# the single placeholder '*', which si_utils.resolve_collection replaces with the one collection in
	# the DPS user catalog of collection_user whose id matches collection_pattern (fnmatch syntax).
	collection_user: str = None
	collection_pattern: str = None
	# Optional: CQL2-JSON filter added to every STAC search of this dataset. When set, every collection
	# that matches collection_pattern is searched (the filter tells the datasets in them apart);
	# without it exactly one collection must match.
	stac_filter: dict = None
	# Optional, for datasets that boreal_si writes: metadata of the STAC Collection that the writing
	# script puts its items in, dict(id, title, description, license); the value written to the
	# boreal_si:source_collection property of its items; and a suffix for its item ids.
	collection_meta: dict = None
	source_collection_label: str = None
	item_id_suffix: str = ''
	# Optional: a dataset made of other datasets in SOURCES, listed from highest to lowest priority.
	# si_utils.search_dataset_items keeps, for each tile, year, index and boreal_si:composite value, the
	# item of the first dataset in this list that has one. It is not searched directly.
	combine: tuple = None


SOURCES = {
	# Landsat Collection 2 Level-2 surface reflectance; QA_PIXEL bits
	'landsat-sr': SourceConfig(
		stac_url='https://landsatlook.usgs.gov/stac-server',
		collections=('landsat-c2l2-sr',),
		band_assets={'landsat-c2l2-sr': {b: b for b in COMMON_BANDS}},
		qa_asset='qa_pixel',
		qa_bits={'fill': 0, 'dilated_cloud': 1, 'cloud': 3, 'shadow': 4, 'snow': 5, 'water': 7},
		qa_nodata=1, band_nodata=0,
		scale_factor=0.0000275, offset=-0.2, val_min=7273, val_max=43636),
	# Landsat indices written by calc_si.py (algorithm boreal_si_calc) and published by DPS STAC. Each item
	# is one scene on one tile, with one asset per index (key = index name) and the scene's qa_pixel band
	# as asset pixel_qa.
	'landsat-vi': SourceConfig(
		stac_url=DPS_STAC_URL,
		collections=('*',),
		band_assets={'*': {vi: vi for vi in ALL_VIS}},
		collection_user=DPS_USER, collection_pattern=LANDSAT_VI_PATTERN,
		qa_asset='pixel_qa',
		qa_bits={'fill': 0, 'dilated_cloud': 1, 'cloud': 3, 'shadow': 4, 'snow': 5, 'water': 7},
		qa_nodata=1, band_nodata=-19999,
		scale_factor=0.0001, offset=0.0, val_min=-10000, val_max=10000),
	# HLS v2.0 (Landsat L30 + Sentinel-2 S30); Fmask bits, 'dilated_cloud' = adjacent to cloud/shadow
	'hls-sr': SourceConfig(
		stac_url='https://cmr.earthdata.nasa.gov/stac/LPCLOUD',
		collections=('HLSL30_2.0', 'HLSS30_2.0'),
		band_assets={
			'HLSL30_2.0': dict(zip(COMMON_BANDS, ('s3_B02', 's3_B03', 's3_B04', 's3_B05', 's3_B06', 's3_B07'))),
			'HLSS30_2.0': dict(zip(COMMON_BANDS, ('s3_B02', 's3_B03', 's3_B04', 's3_B8A', 's3_B11', 's3_B12'))),
		},
		qa_asset='Fmask',
		qa_bits={'cirrus': 0, 'cloud': 1, 'dilated_cloud': 2, 'shadow': 3, 'snow': 4, 'water': 5},
		qa_nodata=255, band_nodata=-9999,
		scale_factor=0.0001, offset=0.0, val_min=0, val_max=10000),
	# HLS v2.0 vegetation indices (VI) products; Fmask bits as for hls-sr
	'hls-vi': SourceConfig(
		stac_url='https://cmr.earthdata.nasa.gov/stac/LPCLOUD',
		collections=('HLSL30_VI_2.0', 'HLSS30_VI_2.0'),
		band_assets={
			'HLSL30_VI_2.0': dict(zip(COMMON_VIS, ('s3_NDVI', 's3_NDWI', 's3_NDMI', 's3_EVI', 's3_SAVI', 's3_MSAVI', 's3_NBR2', 's3_TVI'))),
			'HLSS30_VI_2.0': dict(zip(COMMON_VIS, ('s3_NDVI', 's3_NDWI', 's3_NDMI', 's3_EVI', 's3_SAVI', 's3_MSAVI', 's3_NBR2', 's3_TVI'))),
		},
		qa_asset='s3_Fmask',
		qa_bits={'cirrus': 0, 'cloud': 1, 'dilated_cloud': 2, 'shadow': 3, 'snow': 4, 'water': 5},
		qa_nodata=255, band_nodata=-19999,
		scale_factor=0.0001, offset=0.0, val_min=-10000, val_max=10000,
		cmr_provider='LPCLOUD',
		cmr_collections={'HLSL30_VI_2.0': ('HLSL30_VI', '2.0'), 'HLSS30_VI_2.0': ('HLSS30_VI', '2.0')}),
	# Composites written by composite_si.py and published by DPS STAC: one item per tile, year, index and
	# statistic, with the index as its only asset and no QA band. Separate datasets from the ones they are
	# composited from; composite_si.py's OUTPUT_DATASET says which input writes which.
	'landsat-vi-composite': SourceConfig(
		stac_url=DPS_STAC_URL,
		collections=('*',),
		band_assets={'*': {vi: vi for vi in ALL_VIS}},
		collection_user=DPS_USER, collection_pattern=COMPOSITE_PATTERN,
		stac_filter={'op': '=', 'args': [{'property': 'boreal_si:source_collection'}, 'landsat-vi']},
		qa_asset=None, qa_bits={}, qa_nodata=None, band_nodata=-19999,
		scale_factor=0.0001, offset=0.0, val_min=-10000, val_max=10000,
		source_collection_label='landsat-vi', item_id_suffix='_lc2',    # lc2 = Landsat Collection 2
		collection_meta=dict(
			id='landsat-vi-composite', title='Boreal Landsat spectral index composites', license='proprietary',
			description=_COMPOSITE_DESCRIPTION + 'landsat-vi, the Landsat Collection 2 Level-2 indices of '
												 'boreal_si_calc.')),
	'hls-vi-composite': SourceConfig(
		stac_url=DPS_STAC_URL,
		collections=('*',),
		band_assets={'*': {vi: vi for vi in COMMON_VIS}},
		collection_user=DPS_USER, collection_pattern=COMPOSITE_PATTERN,
		stac_filter={'op': '=', 'args': [{'property': 'boreal_si:source_collection'}, 'HLSL30_VI_2.0,HLSS30_VI_2.0']},
		qa_asset=None, qa_bits={}, qa_nodata=None, band_nodata=-19999,
		scale_factor=0.0001, offset=0.0, val_min=-10000, val_max=10000,
		# The same values as the HLS composites already in DPS STAC: ids <tile>_<year>_<INDEX>_<stat>.
		source_collection_label='HLSL30_VI_2.0,HLSS30_VI_2.0', item_id_suffix='',
		collection_meta=dict(
			id='hls-vi-composite', title='Boreal HLS spectral index composites', license='proprietary',
			description=_COMPOSITE_DESCRIPTION + 'hls-vi, the HLS v2.0 vegetation indices (HLSL30_VI, HLSS30_VI) '
												 'of LP DAAC.')),
	# HLS and Landsat composites together, for analyses over the whole record (Landsat from 2000, HLS from
	# 2013). Where both have an item for the same tile, year, index and statistic (2013-2015 today), the
	# HLS one is used. The choice is made per index from the items that exist, so an index that only one
	# dataset has (NDSI is Landsat only until HLS NDSI composites are published) comes from that one.
	'combined-vi-composite': SourceConfig(
		stac_url=DPS_STAC_URL,
		collections=('*',),
		band_assets={'*': {vi: vi for vi in ALL_VIS}},
		collection_user=DPS_USER, collection_pattern=COMPOSITE_PATTERN,
		qa_asset=None, qa_bits={}, qa_nodata=None, band_nodata=-19999,
		scale_factor=0.0001, offset=0.0, val_min=-10000, val_max=10000,
		combine=('hls-vi-composite', 'landsat-vi-composite')),
}
