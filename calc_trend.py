"""Per-pixel linear trends of yearly spectral index composites (median or maximum) from DPS STAC.

For each index, one composite per year (written by composite_si.py) is read for the tile, and an
ordinary least squares line value = intercept + slope * year is fitted per pixel. The statistics are
the same as in boreal_ndvi_trend.py. The composites are already masked (QA flags and valid range), so
no QA band is read. Outputs per tile, index and statistic: slope, intercept, p-value and number of
years, as COGs, with one STAC item.
"""
import os
import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from osgeo import gdal
from scipy import stats
from stac_output import write_multi_asset_item, write_stac_catalog
from sources import SOURCES
from si_utils import (NODATA, parse_indices, make_warp_options, read_warped, asset_href, to_vsi,
					  search_dataset_items, write_cog)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
logger = logging.getLogger("boreal_si")

gdal.UseExceptions()
gdal.SetConfigOption('AWS_REGION', 'us-west-2')                # DPS outputs are in s3://maap-ops-workspace
gdal.SetConfigOption('GDAL_DISABLE_READDIR_ON_OPEN', 'EMPTY_DIR')
gdal.SetConfigOption('CPL_VSIL_CURL_ALLOWED_EXTENSIONS', 'TIF')
gdal.SetConfigOption('GDAL_HTTP_MAX_RETRY', '10')
gdal.SetConfigOption('GDAL_HTTP_RETRY_DELAY', '0.5')

COMPOSITE_SOURCES = ('hls-vi-composite', 'landsat-vi-composite', 'combined-vi-composite')
STAT_NAMES = {'med': 'Median', 'max': 'Maximum'}    # as written in boreal_si:composite by composite_si.py
READ_THREADS = 8
DEFAULT_N_MIN = 10    # default minimum number of valid years per pixel for a trend
# Order of the source collections in boreal_si:source_collection of a trend item; others follow.
SOURCE_COLLECTION_ORDER = ('landsat-vi', 'HLSL30_VI_2.0', 'HLSS30_VI_2.0')

# Metadata of the STAC Collection that DPS publishes as pswang__<algorithm name>__<version>.
STAC_COLLECTION = dict(
	id='boreal_si_trend',    # replaced by DPS with {username}__{algorithm_name}__{algorithm_version}
	title='Boreal spectral index trends',
	description='Per-pixel ordinary least squares trends (value = intercept + slope * year) of yearly '
				'median or maximum spectral index composites on boreal tiles, in EPSG:4326 at 0.00025 '
				'degrees. Each item is one index and composite statistic for one tile and range of years, '
				'with assets slope (index units per year), intercept (index units at year 0), pval '
				'(two-sided p-value of the slope; Float32, nodata -19999) and num (number of years used; '
				'UInt16, nodata 0). Pixels with fewer valid years than boreal_si:min_years are nodata.',
	license='proprietary',
)


def composite_name(stat, ds, de):
	"""The boreal_si:composite value of a composite item, e.g. 'Median of 07-01:08-31'."""
	return f'{STAT_NAMES[stat]} of {ds}:{de}'


def read_composite(item, index, tile, source):
	"""Read one composite as float32 index values on the tile grid, NaN where it has no valid value."""
	asset = item['assets'][index]
	band = (asset.get('raster:bands') or [{}])[0]
	nodata = band.get('nodata', source.band_nodata)
	scale = band.get('scale', source.scale_factor)
	dn, gt, wkt = read_warped(to_vsi(asset_href(item, index)), make_warp_options(tile, nodata))
	valid = (dn != nodata) & (dn >= source.val_min) & (dn <= source.val_max)
	return np.where(valid, np.float32(scale) * dn.astype(np.float32), np.float32(np.nan)), gt, wkt    # 64 MB per 1-degree tile


def source_collections(src):
	"""boreal_si:source_collection of a trend of dataset src, e.g. 'landsat-vi,HLSL30_VI_2.0,HLSS30_VI_2.0'.

	Built from sources.py, not from the composites found: the source_collection_label of src, or of
	each member of a combined dataset, in SOURCE_COLLECTION_ORDER (other names after it).
	"""
	source = SOURCES[src]
	labels = [SOURCES[m].source_collection_label for m in source.combine] if source.combine else [source.source_collection_label]
	names = []
	for label in labels:
		for name in (label or '').split(','):
			if name and name not in names:
				names.append(name)
	rank = {name: i for i, name in enumerate(SOURCE_COLLECTION_ORDER)}
	return ','.join(sorted(names, key=lambda n: (rank.get(n, len(rank)), names.index(n))))


def linear_trend(years, arrays, n_min):
	"""OLS slope, intercept and two-sided p-value per pixel from yearly arrays (NaN = no value).

	Same formulas as boreal_ndvi_trend.py. Return (slope, intercept, pval, n); slope, intercept and pval
	are NODATA where fewer than n_min years are valid or the fit is undefined.
	"""
	n = sum_x = sum_y = sum_xx = sum_yy = sum_xy = 0
	for year, y in zip(years, arrays):
		ok = ~np.isnan(y)
		y0 = np.where(ok, y, 0).astype(np.float64)    # sums in float64
		n = n + ok
		sum_x = sum_x + ok * year
		sum_y = sum_y + y0
		sum_xx = sum_xx + ok * year * year
		sum_yy = sum_yy + y0 * y0
		sum_xy = sum_xy + y0 * year
	with np.errstate(divide='ignore', invalid='ignore'):
		denom = n * sum_xx - sum_x ** 2
		slope = (n * sum_xy - sum_x * sum_y) / denom
		intercept = (sum_y - slope * sum_x) / n
		s_xx = sum_xx - sum_x ** 2 / n
		s_yy = sum_yy - sum_y ** 2 / n
		s_xy = sum_xy - sum_x * sum_y / n
		rss = np.maximum(s_yy - s_xy ** 2 / s_xx, 0)
		dof = n - 2
		se_slope = np.sqrt(rss / dof) / np.sqrt(s_xx)
		pval = stats.t.sf(np.abs(slope / se_slope), dof) * 2
	bad = n < n_min
	out = [np.where(bad | np.isnan(a), NODATA, a).astype(np.float32) for a in (slope, intercept, pval)]
	return (*out, n.astype(np.uint16))


def calc_trend(tile, indices, ys, ye, ds, de, stat, src, output, n_min=DEFAULT_N_MIN):
	source = SOURCES[src]
	index_names = parse_indices(indices)
	composite = composite_name(stat, ds, de)
	years = list(range(ys, ye + 1))
	if n_min > len(years):
		logger.warning(f'n_min {n_min} is more than the {len(years)} years {ys}-{ye}; every pixel will be nodata')
	os.makedirs(output, exist_ok=True)

	only = {'op': '=', 'args': [{'property': 'boreal_si:composite'}, composite]}
	found = search_dataset_items(src, tile, ys, ye, extra_filter=only)
	logger.info(f'{len(found)} composites ({composite}) found in {src} for {tile}, {ys}-{ye}')
	item_files = []
	for si in index_names:
		by_year = {item['properties']['boreal_si:year']: (name, item) for name, item in found
				   if item['properties']['boreal_si:index'] == si}
		if not by_year:
			logger.warning(f'No {composite} composites of {si} for {tile}, {ys}-{ye}; skipping {si}')
			continue
		missing = [y for y in years if y not in by_year]
		logger.info(f'{tile},{si}: composites for {len(by_year)} of {len(years)} years'
					+ (f', missing {missing}' if missing else '')
					+ f"; from {sorted({name for name, _ in by_year.values()})}")

		def read_one(year):
			name, item = by_year[year]
			try:
				return year, read_composite(item, si, tile, SOURCES[name]), None
			except Exception as err:
				return year, None, err

		arrays, used_years, gt, wkt = [], [], None, None
		with ThreadPoolExecutor(max_workers=READ_THREADS) as pool:
			for year, result, err in pool.map(read_one, sorted(by_year)):
				if err is not None:
					logger.warning(f'Skipping {by_year[year][1]["id"]} for {si}: {err}')
					continue
				array, gt, wkt = result
				arrays.append(array)
				used_years.append(year)
		if not arrays:
			logger.warning(f'No readable composites of {si} for {tile}; skipping {si}')
			continue
		slope, intercept, pval, num = linear_trend(used_years, arrays, n_min)
		del arrays
		logger.info(f'{tile},{si}: trend from {len(used_years)} years; '
					f'{int((num >= n_min).sum())} pixels with at least {n_min} valid years')

		base = f'{output}/{tile}_{ys}_{ye}_{src}_{si}_{stat}'
		stac_assets = {}
		for key, array, nodata, dtype, desc in (
				('slope', slope, NODATA, 'float32', f'{si} {composite} trend, index units per year'),
				('intercept', intercept, NODATA, 'float32', f'{si} {composite} trend intercept at year 0'),
				('pval', pval, NODATA, 'float32', 'Two-sided p-value of the slope'),
				('num', num, 0, 'uint16', 'Number of years with a valid value')):
			cog_file = f'{base}_{key}.tif'
			write_cog(array, gt, wkt, cog_file, nodata)
			stac_assets[key] = dict(path=cog_file, scale=1, nodata=nodata, data_type=dtype, title=f'{si} {key}',
									description=desc)
		del slope, intercept, pval, num
		try:
			item_files.append(write_multi_asset_item(
				f'{base}.json', tile, None, 'Trend', f'{ye}-{de}T23:59:59Z', composite,    # datetime = end_datetime
				source_collections(src), stac_assets,
				{'boreal_si:index': si, 'boreal_si:start_year': ys, 'boreal_si:end_year': ye,
				 'boreal_si:min_years': n_min, 'start_datetime': f'{ys}-{ds}T00:00:00Z',
				 'end_datetime': f'{ye}-{de}T23:59:59Z'}))
		except Exception as err:
			logger.error(f'STAC item failed for {base}.json: {err}')
	try:
		write_stac_catalog(output, 'Boreal SI Trend Outputs', [p for p in item_files if os.path.exists(p)],
						   collection=STAC_COLLECTION)
	except Exception as err:
		logger.error(f'STAC catalog failed: {err}')


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument('--tile', type=str, required=True)
	parser.add_argument('--indices', type=str, required=False, default='NDVI,NDWI,NDMI,EVI,SAVI,MSAVI,NBR2,TVI')
	parser.add_argument('--ys', type=int, required=True)
	parser.add_argument('--ye', type=int, required=True)
	parser.add_argument('--ds', type=str, required=True, help='start of the composite window, MM-DD')
	parser.add_argument('--de', type=str, required=True, help='end of the composite window, MM-DD')
	parser.add_argument('--stat', type=str.lower, choices=sorted(STAT_NAMES), required=True)
	parser.add_argument('--src', type=str.lower, choices=COMPOSITE_SOURCES, required=True)
	parser.add_argument('--n_min', type=lambda v: int(v) if str(v).strip() else DEFAULT_N_MIN, default=DEFAULT_N_MIN,
						help=f'minimum number of valid years for a pixel to get a trend (default {DEFAULT_N_MIN}, at least 3)')
	parser.add_argument('--output', type=str, required=True)
	args = parser.parse_args()
	if not args.indices.strip():    # DPS passes an empty string when no indices are given
		args.indices = parser.get_default('indices')
	if args.ye - args.ys < 2:
		parser.error('a trend needs at least 3 years (--ye - --ys >= 2)')
	if args.n_min < 3:
		parser.error('--n_min must be at least 3 (a slope and its p-value need 3 years)')
	if args.n_min > args.ye - args.ys + 1:
		parser.error(f'--n_min {args.n_min} is more than the {args.ye - args.ys + 1} years from --ys to --ye')
	calc_trend(args.tile, args.indices, args.ys, args.ye, args.ds, args.de, args.stat, args.src, args.output,
			   args.n_min)


if __name__ == '__main__':
	main()
