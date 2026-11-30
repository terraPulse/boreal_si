"""Write STAC items (and a catalog) beside the spectral-index COGs produced by calc_si.py."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pystac
from osgeo import gdal, osr
from pystac.extensions.projection import ProjectionExtension
from pystac.extensions.raster import DataType, RasterBand, RasterExtension

gdal.UseExceptions()


def _footprint(ds):
	"""Return (bbox, geometry) in EPSG:4326 from the raster header only."""
	gt = ds.GetGeoTransform()
	w, h = ds.RasterXSize, ds.RasterYSize
	corners = [(gt[0] + gt[1] * x + gt[2] * y, gt[3] + gt[4] * x + gt[5] * y)
			   for x, y in ((0, 0), (w, 0), (w, h), (0, h))]
	src = osr.SpatialReference()
	src.ImportFromWkt(ds.GetProjectionRef())
	dst = osr.SpatialReference()
	dst.ImportFromEPSG(4326)
	src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
	dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
	if not src.IsSame(dst):
		tr = osr.CoordinateTransformation(src, dst)
		corners = [tr.TransformPoint(x, y)[:2] for x, y in corners]
	xs, ys = [c[0] for c in corners], [c[1] for c in corners]
	bbox = [min(xs), min(ys), max(xs), max(ys)]
	ring = [list(c) for c in corners] + [list(corners[0])]
	return bbox, {"type": "Polygon", "coordinates": [ring]}


def write_stac_item(cog_path, tile, year, index, source_id, date_str, composite, scale_factor, nodata,
					source_collection, data_type='int16', extra_properties=None, item_id=None):
	"""Write <cog>.json beside the COG, describing that one COG, and return the path to the item.

	The item id is the COG name without .tif, unless item_id is given; the file name stays <cog>.json.
	"""
	cog = Path(cog_path).resolve()
	title = f"{index.upper()} {source_id}" if composite == 'None' else f"{index.upper()} {composite}"
	asset = dict(path=cog, scale=scale_factor, nodata=nodata, data_type=data_type, title=title,
				 description=f"{index.upper()} scaled by {scale_factor}")
	return write_multi_asset_item(cog.with_suffix(".json"), tile, year, source_id, date_str, composite,
								  source_collection, {index: asset}, {"boreal_si:index": index,
																	  "boreal_si:scale_factor": scale_factor,
																	  **(extra_properties or {})},
								  item_id=item_id)


def write_multi_asset_item(item_path, tile, year, source_id, date_str, composite, source_collection, assets,
						   extra_properties=None, item_id=None):
	"""Write one STAC item with several COG assets on the same grid, and return the path to the item.

	assets is {asset key: dict(path, scale, nodata, data_type, title, description)}. Asset hrefs are the
	file names, relative to the item, as the DPS STAC ingestion requires. The item id is item_id, or the
	item file name without .json. Footprint and projection come from the first asset.
	"""
	item_path = Path(item_path).resolve()
	if "T" in date_str:    # full timestamp, e.g. 2026-08-31T23:59:59Z
		dt = datetime.fromisoformat(date_str.replace("Z", "+00:00")).astimezone(timezone.utc)
	else:                  # date only, e.g. 2026-08-31 -> midnight UTC
		dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)

	ds = gdal.Open(str(Path(next(iter(assets.values()))["path"]).resolve()))
	bbox, geometry = _footprint(ds)
	shape = [ds.RasterYSize, ds.RasterXSize]
	transform = list(ds.GetGeoTransform())
	transform = [transform[1], transform[2], transform[0], transform[4], transform[5], transform[3]]
	srs = osr.SpatialReference()
	srs.ImportFromWkt(ds.GetProjectionRef())
	srs.AutoIdentifyEPSG()
	code = srs.GetAuthorityCode(None)
	epsg = int(code) if code else None
	wkt2 = None if epsg else srs.ExportToWkt()
	ds = None

	properties = {
		"boreal_si:tile": tile,
		"boreal_si:year": None if year is None else int(year),
		"boreal_si:composite": composite,
		"boreal_si:source_item": source_id,
		"boreal_si:source_collection": source_collection,
	}
	properties.update(extra_properties or {})
	properties = {k: v for k, v in properties.items() if v is not None}    # e.g. no boreal_si:year for trends
	item = pystac.Item(id=item_id or item_path.stem, geometry=geometry, bbox=bbox, datetime=dt, properties=properties)
	proj = ProjectionExtension.ext(item, add_if_missing=True)
	proj.epsg = epsg
	if wkt2:
		proj.wkt2 = wkt2
	proj.shape = shape
	proj.transform = transform
	proj.bbox = None
	for key, a in assets.items():
		asset = pystac.Asset(href=Path(a["path"]).name, media_type=pystac.MediaType.COG,
							 roles=["data"], title=a["title"])
		item.add_asset(key, asset)
		RasterExtension.ext(asset, add_if_missing=True).bands = [
			RasterBand.create(data_type=DataType(a["data_type"]), nodata=a["nodata"], scale=a["scale"], unit="1")]
		asset.extra_fields["bands"] = [{"name": key, "description": a["description"]}]

	item.set_self_href(str(item_path))
	json.dumps(item.to_dict(), allow_nan=False)
	item.validate()
	item.save_object(include_self_link=False, dest_href=str(item_path))
	return str(item_path)


def write_stac_catalog(output_dir, desc, item_paths=None, collection=None):
	"""Write catalog.json in output_dir linking the given item JSONs (default: all *.json except the catalog).

	collection is an optional dict(id, title, description, license). If given, the items go into a STAC
	Collection (collection.json) under the catalog, as the DPS STAC ingestion expects, so that the
	published collection gets this title, description and license instead of the defaults. DPS replaces
	the collection id with {username}__{algorithm_name}__{algorithm_version}.
	"""
	out = Path(output_dir).resolve()
	catalog_path = out / "catalog.json"
	catalog = pystac.Catalog(id="DPS", description=desc,
							 catalog_type=pystac.CatalogType.SELF_CONTAINED)
	catalog.set_self_href(str(catalog_path))
	if item_paths is None:
		item_paths = [p for p in out.glob("*.json") if p.name not in ("catalog.json", "collection.json")]
	items = [pystac.Item.from_file(str(p)) for p in sorted(Path(p).resolve() for p in item_paths)]
	parent = catalog
	if collection is not None and items:
		parent = pystac.Collection(
			id=collection["id"], title=collection["title"], description=collection["description"],
			license=collection["license"],
			extent=pystac.Extent(
				pystac.SpatialExtent([[min(i.bbox[0] for i in items), min(i.bbox[1] for i in items),
									   max(i.bbox[2] for i in items), max(i.bbox[3] for i in items)]]),
				pystac.TemporalExtent([[min(i.datetime for i in items), max(i.datetime for i in items)]])))
		catalog.add_child(parent)
		parent.set_self_href(str(out / "collection.json"))
	for item in items:
		path = item.get_self_href()
		parent.add_item(item)
		# add_item applies PySTAC's nested layout; restore the sidecar location.
		item.set_self_href(path)
	catalog.make_all_asset_hrefs_relative()
	catalog.validate_all()
	catalog.save(catalog_type=pystac.CatalogType.SELF_CONTAINED)
	return str(catalog_path)
