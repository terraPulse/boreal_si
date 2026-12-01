import os
import argparse
import logging
import numpy as np
import numexpr as ne
from stac_output import write_multi_asset_item, write_stac_catalog
from tile_utils import tile_bounds, search_bounds
from sources import SOURCES
from si_utils import (open_stac_client, DEFAULT_MASK, SI_CALC_MASK, INDEX_BANDS, INDEX_EQUATIONS, parse_indices, make_warp_options,
                      load_qa, mask_qa, load_band, write_cog)


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
logger = logging.getLogger("boreal_si")

import lpdaac_access  # logs in and sets up S3 credentials and GDAL config on import; refreshes them during long runs

SEARCH_PAD = 0.0125           # bbox padding for the scene search (degrees)

# Metadata of the STAC Collection that DPS publishes as pswang__boreal_si_calc__<version>.
STAC_COLLECTION = dict(
	id='boreal_si_calc',    # replaced by DPS with {username}__{algorithm_name}__{algorithm_version}
	title='Boreal per-scene spectral indices',
	description='Per-scene spectral indices (NDVI, EVI, SAVI, MSAVI, NDWI, NDMI, NBR2, TVI, NDSI) on boreal '
				'tiles, from Landsat Collection 2 Level-2 or HLS v2.0 surface reflectance, in EPSG:4326 at '
				'0.00025 degrees. Each item is one scene on one tile, with one Int16 COG asset per index '
				'(scale 0.0001, nodata -19999) and the source QA band as the pixel_qa asset.',
	license='proprietary',
)



def compute_index(equation, input_arrays, mask_array, tgt_source):
	"""Evaluate an index and return a scaled Int16 array with all invalid pixels set to NODATA."""
	result = ne.evaluate(equation, local_dict=input_arrays) / tgt_source.scale_factor
	invalid = np.isnan(result) | mask_array | (result > tgt_source.val_max) | (result < tgt_source.val_min)
	return np.where(invalid, tgt_source.band_nodata, result).astype(np.int16)


def process_scene(item_dict, source, tgt_source, tile, year, equations, bands, band_options, qa_options, output):
	"""Compute every index for one scene and write one STAC item for the scene.

	The item <tile>_<year>_<scene_id>.json has one asset per index (key = index name, e.g. NDVI) and the
	source QA band as asset pixel_qa, so that one item holds everything composite_si.py needs for a scene.
	Return the list of item paths written (one, or none if the item could not be written).
	"""
	scene_id = item_dict['id']
	collection = item_dict.get('collection')
	if collection not in source.band_assets:
		raise KeyError(f"unexpected collection '{collection}'")
	assets = source.band_assets[collection]
	date_str = item_dict['properties']['datetime'][:10]
	qa_array, gt, wkt = load_qa(item_dict, source, qa_options)
	mask_array = mask_qa(qa_array, source.qa_bits, SI_CALC_MASK)
	if not (~mask_array & (qa_array != source.qa_nodata)).any():
		logger.info(f'Skipping {scene_id}: no valid pixels on {tile}')
		return []
	input_arrays = {band: load_band(item_dict, assets[band], source, band_options) for band in bands}
	base = f'{output}/{tile}_{year}_{scene_id}'
	stac_assets = {}
	for si, equation in equations.items():
		output_array = compute_index(equation, input_arrays, mask_array, tgt_source)
		cog_file = f'{base}_{si}.tif'
		write_cog(output_array, gt, wkt, cog_file, tgt_source.band_nodata)
		stac_assets[si] = dict(path=cog_file, scale=tgt_source.scale_factor, nodata=tgt_source.band_nodata,
							   data_type='int16', title=f'{si} {scene_id}',
							   description=f'{si} scaled by {tgt_source.scale_factor}')
	# Save the QA band itself, so that the flags not masked above (snow, water, ...) can be applied later.
	qa_file = f'{base}_pixel_qa.tif'
	write_cog(qa_array, gt, wkt, qa_file, source.qa_nodata)
	stac_assets['pixel_qa'] = dict(path=qa_file, scale=1, nodata=source.qa_nodata, data_type=str(qa_array.dtype),
								   title=f'{source.qa_asset} {scene_id}',
								   description=f'{source.qa_asset} QA bits of the source scene, unchanged')
	del qa_array
	try:
		return [write_multi_asset_item(f'{base}.json', tile, year, scene_id, date_str, 'None', collection,
									   stac_assets, {'boreal_si:indices': list(equations),
													 'boreal_si:scale_factor': tgt_source.scale_factor})]
	except Exception as err:
		logger.error(f'STAC item failed for {base}.json: {err}')
		return []


def calc_index(tile, indices, ys, ye, ds, de, src, output):
	source = SOURCES[src]
	tgt_source = SOURCES[src.replace('sr','vi')]
	index_names = parse_indices(indices)
	xmin, ymin, xmax, ymax = tile_bounds(tile)
	equations = {i: INDEX_EQUATIONS[i] for i in index_names}
	bands = sorted({b for i in index_names for b in INDEX_BANDS[i]})
	band_options = make_warp_options(tile, source.band_nodata)
	qa_options = make_warp_options(tile, source.qa_nodata)
	search_bbox = search_bounds(tile, SEARCH_PAD)    # padded, but never past (-180, -90, 180, 90)
	os.makedirs(output, exist_ok=True)

	catalog = open_stac_client(source.stac_url)
	item_files = []
	for year in range(ys, ye + 1):
		query = catalog.search(collections=list(source.collections), datetime=f'{year}-{ds}/{year}-{de}',
							   limit=100, bbox=search_bbox)
		for page_dict in query.pages_as_dicts():
			for item_dict in page_dict['features']:
				scene_id = item_dict['id']
				logger.info(f'Found {scene_id} for {tile},{year}')
				lpdaac_access.refresh_s3_credentials()
				try:
					item_files.extend(process_scene(item_dict, source, tgt_source, tile, year, equations, bands,
													band_options, qa_options, output))
				except Exception as err:
					logger.warning(f'Skipping {scene_id}: {err}')
	try:
		write_stac_catalog(output, 'Boreal SI Outputs', [p for p in item_files if os.path.exists(p)],
						   collection=STAC_COLLECTION)
	except Exception as err:
		logger.error(f'STAC catalog failed: {err}')


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument('--tile', type=str, required=True)
	parser.add_argument('--indices', type=str, required=False, default=','.join(INDEX_EQUATIONS))
	parser.add_argument('--ys', type=int, required=True)
	parser.add_argument('--ye', type=int, required=True)
	parser.add_argument('--ds', type=str, required=True)
	parser.add_argument('--de', type=str, required=True)
	parser.add_argument('--src', type=str.lower, choices=['landsat-sr','hls-sr'], required=True)
	parser.add_argument('--output', type=str, required=True)
	
	args = parser.parse_args()
	if not args.indices.strip():    # DPS passes an empty string when no indices are given
		args.indices = parser.get_default('indices')
	if args.ys > args.ye:
		parser.error('--ys must be <= --ye')
	calc_index(args.tile, args.indices, args.ys, args.ye, args.ds, args.de, args.src, args.output)


if __name__ == '__main__':
	main()
