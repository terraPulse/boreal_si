"""Shared helpers for boreal_si: index definitions, QA masking, warping, band loading and COG writing."""
import os
import time
import fnmatch
import dataclasses
import random
import logging
import numpy as np
import requests
from requests.adapters import HTTPAdapter
from osgeo import gdal
from pystac_client import Client
from pystac_client.stac_api_io import StacApiIO
from urllib3 import Retry
from tile_utils import tile_bounds
from sources import SOURCES

RES = 0.00025                 # output pixel size in degrees
NODATA = -19999

DEFAULT_MASK = ('dilated_cloud', 'cloud', 'shadow', 'snow', 'water')
SI_CALC_MASK = ('dilated_cloud', 'cloud', 'shadow')

INDEX_BANDS = {
	'NDVI': ['nir08', 'red'],
	'EVI': ['nir08', 'red', 'blue'],
	'SAVI': ['nir08', 'red'],
	'MSAVI': ['nir08', 'red'],
	'NDWI': ['green', 'nir08'],
	'NDMI': ['nir08', 'swir16'],
	'NBR2': ['swir16', 'swir22'],
	'TVI': ['nir08', 'red', 'green'],
	'NDSI': ['green', 'swir16'],
}

INDEX_EQUATIONS = {
	'NDVI': '(nir08-red)/(nir08+red)',
	'EVI': '2.5*(nir08-red)/(nir08+6*red-7.5*blue+1)',
	'SAVI': '1.5*(nir08-red)/(nir08+red+0.5)',
	'MSAVI': '0.5*(2*nir08+1-sqrt((2*nir08+1)*(2*nir08+1)-8*(nir08-red)))',
	'NDWI': '(green-nir08)/(green+nir08)',
	'NDMI': '(nir08-swir16)/(nir08+swir16)',
	'NBR2': '(swir16-swir22)/(swir16+swir22)',
	'TVI': '0.5*(120*(nir08-green)-200*(red-green))',
	'NDSI': '(green-swir16)/(green+swir16)',
}


class _LoggingRetry(Retry):
	"""urllib3 Retry that waits at least the server's Retry-After time, backs off further while the
	failures continue, adds random jitter so parallel jobs do not retry in lockstep, and logs each wait.
	"""

	def sleep(self, response=None):
		retry_after = self.get_retry_after(response) if response is not None else None
		wait = max(retry_after or 0, self.get_backoff_time())
		wait += random.uniform(0, 1 + 0.5 * wait)
		status = response.status if response is not None else 'connection error'
		logging.getLogger("boreal_si").warning(
			f'STAC request failed ({status}, Retry-After {retry_after}); waiting {wait:.0f} s, {self.total} retries left')
		time.sleep(wait)


def open_stac_client(url, max_retries=30):
	"""Open a STAC API client that waits and retries when the server throttles or fails.

	CMR (https://cmr.earthdata.nasa.gov/search/site/docs/search/api.html) answers requests over its
	rate limit with HTTP 429 and a Retry-After header, and asks clients to wait that long before
	retrying. Each wait is at least the Retry-After time. While the failures continue the wait also
	grows as 2, 4, 8, ... seconds up to 120 s, plus random jitter of up to 50%. With 30 retries a
	persistent throttle is waited out for about 50 minutes before the request fails. HTTP 500, 502,
	503, 504 and connection errors are retried the same way. The search is a POST, so all methods
	are retried.
	"""
	return Client.open(url, stac_io=StacApiIO(max_retries=_retry(max_retries)))


def _retry(max_retries):
	return _LoggingRetry(total=max_retries, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
						 allowed_methods=None, respect_retry_after_header=True)


def resolve_collection(source, max_retries=30):
	"""Return source with its '*' collection placeholder replaced by the matching DPS STAC collection.

	Lists the collections of the user's DPS catalog ({stac_url}/catalogs/user-{collection_user}/collections)
	and keeps those whose id matches source.collection_pattern. Without a stac_filter exactly one must
	match; with one, at least one must match and all matches are used, since the filter tells the datasets
	in them apart. Otherwise the job stops with an error that lists the candidates. Sources without a
	pattern are returned unchanged.
	"""
	if not source.collection_pattern:
		return source
	session = requests.Session()
	session.mount('https://', HTTPAdapter(max_retries=_retry(max_retries)))
	url = f"{source.stac_url.rstrip('/')}/catalogs/user-{source.collection_user}/collections"
	ids = []
	while url:
		response = session.get(url, timeout=120)
		response.raise_for_status()
		page = response.json()
		ids += [c['id'] for c in page.get('collections', [])]
		url = next((link['href'] for link in page.get('links', []) if link.get('rel') == 'next'), None)
	matches = sorted(i for i in ids if fnmatch.fnmatchcase(i, source.collection_pattern))
	if not matches or (len(matches) > 1 and not source.stac_filter):
		raise RuntimeError(f"Expected {'at least' if source.stac_filter else 'exactly'} one DPS STAC collection "
						   f"matching '{source.collection_pattern}' in user-{source.collection_user}, "
						   f"found {matches or 'none'} (all: {ids})")
	logging.getLogger("boreal_si").info(f"Using DPS STAC collection(s) {', '.join(matches)}")
	return dataclasses.replace(source, collections=tuple(matches),
							   band_assets={m: source.band_assets['*'] for m in matches})


def _dataset_filter(source, extra_filter=None):
	"""CQL2-JSON filter that tells a boreal_si dataset apart from the others in its collection, or None."""
	args = [f for f in (source.stac_filter, extra_filter) if f]
	return None if not args else args[0] if len(args) == 1 else {'op': 'and', 'args': args}


def _composite_key(item):
	p = item['properties']
	return p['boreal_si:year'], p['boreal_si:index'], p['boreal_si:composite']


def search_dataset_items(name, tile, ys, ye, extra_filter=None):
	"""Return the STAC items of a boreal_si dataset in DPS STAC (e.g. hls-vi-composite) for a tile and years.

	Items are found by the tile's bbox and the years' datetime range, and kept if their boreal_si:tile and
	boreal_si:year match. For a combined dataset (SourceConfig.combine, e.g. combined-vi-composite), each member dataset is
	searched, and for every (year, boreal_si:index, boreal_si:composite) only the item of the first member
	that has one is kept. The result is a list of (dataset name, item dict), sorted by year, index and
	composite, so that callers know which dataset each item came from.

	extra_filter is an optional CQL2-JSON condition added to the search, e.g. on boreal_si:composite.
	If the dataset's pattern matches several collections (an old and a newly numbered one) and both hold
	an item for the same (year, index, composite), the one DPS published last (property created) is kept.
	"""
	source = SOURCES[name]
	if source.combine:
		chosen = {}
		for member in source.combine:
			for _, item in search_dataset_items(member, tile, ys, ye, extra_filter):
				chosen.setdefault(_composite_key(item), (member, item))
		return [chosen[k] for k in sorted(chosen)]
	source = resolve_collection(source)
	catalog = open_stac_client(source.stac_url)
	# Tile and years are searched by bbox and datetime, which DPS STAC answers from its spatial and time
	# indexes; filters on boreal_si:tile and boreal_si:year were slow enough to time out (HTTP 503).
	# The bbox is the tile shrunk by 0.001 degrees so that items of neighbouring tiles do not touch it.
	xmin, ymin, xmax, ymax = tile_bounds(tile)
	cql = _dataset_filter(source, extra_filter)
	search = catalog.search(collections=list(source.collections), bbox=(xmin + 0.001, ymin + 0.001, xmax - 0.001, ymax - 0.001),
							datetime=f'{int(ys)}-01-01T00:00:00Z/{int(ye)}-12-31T23:59:59Z', limit=1000,
							**({'filter': cql, 'filter_lang': 'cql2-json'} if cql else {}))
	items = [item for page in search.pages_as_dicts() for item in page['features']
			 if item['properties'].get('boreal_si:tile') == tile and int(ys) <= item['properties'].get('boreal_si:year', -1) <= int(ye)]
	latest = {}
	for item in sorted(items, key=lambda i: i['properties'].get('created', ''), reverse=True):
		latest.setdefault(_composite_key(item), item)
	return [(name, latest[k]) for k in sorted(latest)]


CMR_GRANULES_URL = 'https://cmr.earthdata.nasa.gov/search/granules.umm_json'
CMR_PAGE_SIZE = 2000          # largest page CMR allows


def _cmr_item(umm, collection):
	"""Turn a CMR UMM-G granule into the STAC-like item dict that the rest of the code reads.

	Asset keys follow CMR-STAC: the part of the file name before '.tif' (e.g. 'NDVI', 'Fmask'),
	prefixed with 's3_' for the s3:// link.
	"""
	assets = {}
	for related in umm.get('RelatedUrls', []):
		url = related.get('URL', '')
		if not url.endswith('.tif'):
			continue
		key = url.rsplit('/', 1)[-1].split('.')[-2]
		assets[('s3_' + key) if url.startswith('s3://') else key] = {'href': url}
	start = umm['TemporalExtent']['RangeDateTime']['BeginningDateTime']
	return {'id': umm['GranuleUR'], 'collection': collection, 'properties': {'datetime': start}, 'assets': assets}


def search_cmr_by_year(source, bbox, ys, ye, ds, de, max_retries=30):
	"""Find the granules of every year's ds..de window (MM-DD) in one CMR granule search per collection.

	Return {year: [item_dict, ...]} with the same item layout as a STAC search. Requests that are
	throttled (HTTP 429) or fail are retried as in open_stac_client. A query that CMR cuts off at its
	170 s limit (CMR-Time-Out header) raises an error instead of returning partial results.
	"""
	session = requests.Session()
	session.mount('https://', HTTPAdapter(max_retries=_retry(max_retries)))
	by_year = {y: [] for y in range(ys, ye + 1)}
	temporal = [('temporal[]', f'{y}-{ds}T00:00:00Z,{y}-{de}T23:59:59Z') for y in by_year]
	for collection, (short_name, version) in source.cmr_collections.items():
		params = [('provider', source.cmr_provider), ('short_name', short_name), ('version', version),
				  ('bounding_box', ','.join(str(v) for v in bbox)), ('page_size', CMR_PAGE_SIZE)] + temporal
		headers = {'Client-Id': 'boreal_si'}
		while True:
			response = session.get(CMR_GRANULES_URL, params=params, headers=headers, timeout=180)
			response.raise_for_status()
			if response.headers.get('CMR-Time-Out', '').lower() == 'true':
				raise RuntimeError(f'CMR search for {short_name} timed out and returned partial results')
			granules = response.json().get('items', [])
			for granule in granules:
				item = _cmr_item(granule['umm'], collection)
				year = int(item['properties']['datetime'][:4])
				if year in by_year:
					by_year[year].append(item)
			search_after = response.headers.get('CMR-Search-After')
			if len(granules) < CMR_PAGE_SIZE or not search_after:
				break
			headers = {**headers, 'CMR-Search-After': search_after}
	return by_year


def parse_indices(indices):
	"""Split a comma-separated index string and validate every name."""
	names = [i.strip().upper() for i in indices.split(',') if i.strip()]
	unknown = [n for n in names if n not in INDEX_EQUATIONS]
	if not names or unknown:
		raise ValueError(f"Unknown or empty indices {unknown or names}; valid: {sorted(INDEX_EQUATIONS)}")
	return list(dict.fromkeys(names))


def mask_qa(qa_arr, qa_bits, mask_list):
	"""Boolean array, True where any of the listed QA flags is set."""
	msk = np.zeros(qa_arr.shape, dtype=bool)
	for m in mask_list:
		if m in qa_bits:
			msk |= (qa_arr & (1 << qa_bits[m])) > 0
	return msk


def make_warp_options(tile, nodata, multithread=False):
	"""Warp options for the tile grid. multithread=True overlaps reading and warping inside one gdal.Warp call."""
	xmin, ymin, xmax, ymax = tile_bounds(tile)
	return gdal.WarpOptions(xRes=RES, yRes=RES, srcNodata=nodata, dstNodata=nodata, dstSRS='EPSG:4326',
							outputBounds=[xmin, ymin, xmax, ymax], format='MEM', targetAlignedPixels=True,
							multithread=multithread)


def to_vsi(href):
	"""Map an s3:// or http(s):// href to the matching GDAL virtual file system path."""
	if href.startswith('s3://'):
		return '/vsis3/' + href[len('s3://'):]
	if href.startswith(('https://', 'http://')):
		return '/vsicurl/' + href
	return href


def asset_href(item_dict, asset_name):
	"""Return an asset's S3 alternate href if present (Landsat), else its main href (HLS); None if missing."""
	asset = item_dict['assets'].get(asset_name)
	if not asset:
		return None
	return asset.get('alternate', {}).get('s3', {}).get('href') or asset.get('href')


def read_warped(src, warp_options):
	"""Warp src (one path or a list of paths, mosaicked in order) to the tile grid in memory.

	Return (array, geotransform, projection).
	"""
	ds = gdal.Warp('', src, options=warp_options)
	try:
		return ds.GetRasterBand(1).ReadAsArray(), ds.GetGeoTransform(), ds.GetProjectionRef()
	finally:
		ds = None


def load_qa(item_dict, source, qa_options):
	"""Read the scene's QA band warped to the tile grid. Return (qa_array, geotransform, projection)."""
	href = asset_href(item_dict, source.qa_asset)
	if href is None:
		raise KeyError(f'{source.qa_asset} asset missing')
	return read_warped(to_vsi(href).replace('usgs-landsat-ard/', 'usgs-landsat/'), qa_options)


def load_qa_mask(item_dict, source, qa_options, mask_list=DEFAULT_MASK):
	qa_array, gt, wkt = load_qa(item_dict, source, qa_options)
	return mask_qa(qa_array, source.qa_bits, mask_list), gt, wkt


def load_band(item_dict, asset_key, source, band_options):
	"""Read one band as float32 surface reflectance with out-of-range DNs set to NaN."""
	href = asset_href(item_dict, asset_key)
	if href is None:
		raise KeyError(f'{asset_key} asset missing')
	if 'usgs-landsat-ard' in href:
		raise FileNotFoundError(f'{href} is an ARD path and is not supported')
	dn, _, _ = read_warped(to_vsi(href), band_options)
	valid = (dn >= source.val_min) & (dn <= source.val_max)
	return np.where(valid, source.scale_factor * dn.astype(np.float32) + source.offset, np.nan).astype(np.float32)


def _asset_path(item_dict, asset_key):
	href = asset_href(item_dict, asset_key)
	if href is None:
		raise KeyError(f'{asset_key} asset missing in {item_dict["id"]}')
	return href


def load_si_acquisition(items, index, source, band_options, qa_options, qa_cache, key):
	"""Read one precomputed index (VI) for one acquisition, mosaicking its granules into the tile grid.

	items are the granules of one acquisition (the same overpass split over several MGRS tiles).
	Pixels flagged in QA or outside the source's valid range are set to NODATA.

	The QA mask of an acquisition is the same for every index, so it is read only once and kept in
	qa_cache[key] as packed bits (about 2 MB for a 1-degree tile). If the acquisition has no usable
	pixel in the tile, qa_cache[key] is set to None and later indices skip it without reading.

	Return (int16_array, geotransform, projection), or None when the acquisition has no valid pixel.
	"""
	if qa_cache.get(key, 0) is None:
		return None
	paths = []
	for item in items:
		href = _asset_path(item, source.band_assets[item['collection']][index])
		if 'usgs-landsat-ard' in href:
			raise FileNotFoundError(f'{href} is an ARD path and is not supported')
		paths.append(to_vsi(href))
	si, gt, wkt = read_warped(paths, band_options)
	if key in qa_cache:
		packed, shape = qa_cache[key]
		usable = np.unpackbits(packed, count=shape[0] * shape[1]).reshape(shape).astype(bool)
	else:
		qa_paths = [to_vsi(_asset_path(item, source.qa_asset)).replace('usgs-landsat-ard/', 'usgs-landsat/')
					for item in items]
		qa_array, _, _ = read_warped(qa_paths, qa_options)
		# QA nodata is fill: 255 for HLS Fmask, 1 (fill bit only) for Landsat qa_pixel, which DEFAULT_MASK misses.
		usable = ~mask_qa(qa_array, source.qa_bits, DEFAULT_MASK) & (qa_array != source.qa_nodata)
		del qa_array
		if not usable.any():
			qa_cache[key] = None
			return None
		qa_cache[key] = (np.packbits(usable), usable.shape)
	valid = usable & (si >= source.val_min) & (si <= source.val_max)
	if not valid.any():
		return None
	return np.where(valid, si, NODATA).astype(np.int16), gt, wkt


GDAL_TYPES = {np.dtype(np.int16): gdal.GDT_Int16, np.dtype(np.uint8): gdal.GDT_Byte, np.dtype(np.uint16): gdal.GDT_UInt16,
			  np.dtype(np.float32): gdal.GDT_Float32}


def write_cog(array, gt, wkt, cog_file, nodata=NODATA):
	"""Write array to a COG, via a temporary name so a failure never leaves a partial output.

	The COG keeps the array's data type: Int16 for indices, Byte or UInt16 for QA bands, Float32 for trends.
	The COG uses LZW compression with a predictor (horizontal differencing for integers, floating point for Float32), which is lossless.
	"""
	if array.dtype not in GDAL_TYPES:
		raise TypeError(f'write_cog does not support {array.dtype} arrays')
	mem = gdal.GetDriverByName('MEM').Create('', array.shape[1], array.shape[0], 1, GDAL_TYPES[array.dtype])
	mem.SetGeoTransform(gt)
	mem.SetProjection(wkt)
	band = mem.GetRasterBand(1)
	band.WriteArray(array)
	band.SetNoDataValue(nodata)
	band.FlushCache()
	part = cog_file + '.part'
	try:
		gdal.Translate(part, mem, format='COG', creationOptions=['COMPRESS=LZW', 'PREDICTOR=YES', 'NUM_THREADS=ALL_CPUS'])
		os.replace(part, cog_file)
	finally:
		mem = None
		if os.path.exists(part):
			os.remove(part)
