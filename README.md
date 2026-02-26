# Light Sheet Microscopy QC

Python QC utilities for validating **tile alignment outputs** from light sheet microscopy pipelines.

This repo runs a QC pass over an XML, extracts pairwise alignment links, writes a CSV of link metrics, and generates diagnostic plots (correlation ranking, shift distributions, and a grid view of low-correlation links). Outputs are written to S3 and can be mirrored locally for inspection.

## What it produces

Given an XML containing `<StitchingResults>` and nominal grid transforms:

### Outputs (written under an S3 prefix)
- `pairwise_links.csv`  
  Columns: `TileA, TileB, ShiftX, ShiftY, ShiftZ, Correlation, OverlapX, OverlapY, OverlapZ, Alignment`

- `corr_rank.png`  
  Correlation vs rank (pairwise links sorted by correlation descending)

- `shifts_all.png`  
  ShiftX / ShiftY / ShiftZ distributions grouped by link orientation category  
  (`top_bottom`, `left_right`, `corner`), derived from overlap extents.

- `bad_links_grid.png`  
  Tile nodes plotted on nominal grid indices with edges drawn for “bad” links
  (correlation below threshold), color-banded by severity:
  - green: 0.80 ≤ corr < 0.90
  - yellow: 0.70 ≤ corr < 0.80
  - red: corr < 0.70

## How it Works (high level)

1. Load XML (local path or `s3://...`)
2. Build a nominal tile grid from `ViewRegistrations` using the
   `Translation to Nominal Grid` transform.
3. Parse pairwise links from `StitchingResults/PairwiseResult`:
   - shifts from the `shift` affine (must be pure translation)
   - correlation score
   - overlap bounding box extents
4. Classify each link orientation from overlap X vs Y ratio:
   - `top_bottom`, `left_right`, or `corner`
5. Write CSV + plots to S3.

## Running in Code Ocean (current pipeline.py behavior)

`pipeline.py` is designed for Code Ocean-style mounts:

- Reads dataset name from:
  `/data/output_aind_metadata/data_description.json` (expects `{"name": ...}`)
- Finds `/data/bigstitcher*.xml*` and prefers the plain `.xml`
- Writes QC to:
  `s3://aind-open-data/<dataset_name>/image_tile_alignment/alignment_metrics`
- Mirrors that S3 prefix into `/results` and prints the `/results` tree

### Example
```bash
python pipeline.py
