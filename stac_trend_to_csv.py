"""List the trend COGs in the MAAP DPS STAC collection as a CSV: tile, index, stat, s3_path."""
import argparse
import csv

import requests

STAC_API = "https://dps-stac.maap-project.org"
CATALOG = "user-pswang"
COLLECTION = "pswang__boreal_si_trend_1218__main"
STATS = ("num", "pval", "slope", "intercept")


def iter_items(api, catalog, collection, limit=500):
	"""Yield every item in the collection, following the 'next' links."""
	url = f"{api}/catalogs/{catalog}/collections/{collection}/items"
	params = {"limit": limit}
	with requests.Session() as s:
		while url:
			r = s.get(url, params=params, timeout=60)
			r.raise_for_status()
			page = r.json()
			yield from page["features"]
			url = next((l["href"] for l in page.get("links", []) if l["rel"] == "next"), None)
			params = None  # the next link already carries the query


def main():
	p = argparse.ArgumentParser(description=__doc__)
	p.add_argument("-o", "--output", default="trend_assets.csv", help="output CSV path")
	p.add_argument("--api", default=STAC_API)
	p.add_argument("--catalog", default=CATALOG)
	p.add_argument("--collection", default=COLLECTION)
	args = p.parse_args()

	n_items = n_rows = 0
	with open(args.output, "w", newline="") as f:
		w = csv.writer(f)
		w.writerow(["tile", "index", "stat", "s3_path"])
		for item in iter_items(args.api, args.catalog, args.collection):
			n_items += 1
			props = item["properties"]
			for stat in STATS:
				asset = item["assets"].get(stat)
				if asset:
					w.writerow([props["boreal_si:tile"], props["boreal_si:index"], stat, asset["href"]])
					n_rows += 1
	print(f"{n_items} items, {n_rows} rows -> {args.output}")


if __name__ == "__main__":
	main()
