# Light Sheet Microscopy QC

Simple QC tools for checking tile alignment outputs from light sheet microscopy pipelines.

This package reads an aligned XML, extracts pairwise tile alignment metrics, and writes easy-to-review QC outputs such as CSVs, shift plots, correlation plots, and max-projection mosaics.

<img width="1044" height="2866" alt="max_projection_with_links" src="https://github.com/user-attachments/assets/9b6a4408-de95-4363-90ac-97fc2b66fbd9" />

## Current focus

This repo is organized around two registration workflows:

* `phase_correlation/`
  Current working QC tools for correlation-based tile alignment.

* `feature_based/`
  Placeholder for feature-based registration QC tools coming soon.

## What the QC does

For a correlation-based alignment XML, the QC can:

* read local or `s3://` XML files
* extract pairwise tile links from `StitchingResults`
* measure X/Y/Z shifts, correlation, overlap size, and link orientation
* optionally mark links removed by the solver
* generate plots for correlation ranking and shift distributions
* generate a depth-colored max projection mosaic
* overlay pairwise links on the mosaic

The paths can be local paths or S3 paths.

## Running

The main entry point is `pipeline.py`.

```bash
python pipeline.py
```

`pipeline.py` runs the current phase-correlation QC workflow and writes the generated metrics and plots to the configured output location.

## Repository layout

```text
.
├── examples/
│   ├── bigstitcher.xml
│   ├── solver_removed_links.csv
│   └── metrics-test/
├── pipeline.py
├── pyproject.toml
├── README.md
├── src/
│   └── microscopy_qc/
│       ├── phase_correlation/
│       └── feature_based/
└── tests/
```

## Status

This project is actively developing.

<br>


The correlation-based QC workflow is the current working path. Feature-based registration QC is planned next.
