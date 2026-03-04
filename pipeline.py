from pathlib import Path
import sys
from metric_pairwise_csv import PairwiseCSVWriter
from metric_corr_shift import CorrAndShiftPlots
from metric_links_grid import LinksGridPlot
from metric_dropped_links_report import DroppedLinksReport
from utils import (
    mirror_s3_prefix_to_results,
    list_results_tree,
    _safe_read_json,
    create_s3_client,
    load_xml_root,
    get_nominal_grid,
    extract_pairwise_rows,
    load_dropped_pairs,
) 

def main() -> None:
    code_dir = Path(__file__).resolve().parent

    # Ensure /code is on sys.path so metric modules + utils can be imported
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))

    # QC params (same as before) 
    xy_thres = 2.0
    bad_corr_thres = 0.9  # currently unused in metrics, kept for future

    # Ensure /results exists
    results_dir = Path("/results")
    results_dir.mkdir(parents=True, exist_ok=True)

    # Locate input XML & JSON in /data
    data_folder = Path("/data")
    if not data_folder.exists():
        print("⚠️  /data does not exist. Nothing to QC yet. Exiting gracefully.")
        return

    # Fetch dataset name from metadata
    bucket_name = "aind-open-data"
    data_description_path = data_folder / "output_aind_metadata" / "data_description.json"
    if not data_description_path.exists():
        print(f"⚠️  Expected metadata not found at: {data_description_path}")
        print("Skipping QC and exiting gracefully.")
        return

    dd = _safe_read_json(data_description_path)
    dataset_name = dd.get("name")
    if not dataset_name:
        print(
            "⚠️  No valid 'name' found in data_description.json. "
            "Skipping QC and exiting gracefully."
        )
        return

    # --------------------------------------------------
    # Find BigStitcher XML + any variants (e.g. .xml~1)
    # --------------------------------------------------
    all_xml_candidates = sorted(data_folder.glob("bigstitcher*.xml*"))

    if not all_xml_candidates:
        print("⚠️ No 'bigstitcher*.xml*' found in /data. Skipping QC and exiting successfully.")
        return

    # Prefer the "plain" .xml as the main file (e.g. bigstitcher.xml)
    main_xmls = [p for p in all_xml_candidates if p.suffix == ".xml"]
    if main_xmls:
        xml_path = main_xmls[0]
    else:
        # Fallback: just take the first candidate
        xml_path = all_xml_candidates[0]

    print(f"✅ Using BigStitcher XML for QC: {xml_path}")

    # Any alternates/backups (e.g. bigstitcher.xml~1, etc.)
    backup_xmls = [p for p in all_xml_candidates if p != xml_path]
    if backup_xmls:
        print("ℹ️ Also found additional BigStitcher XML variant(s):")
        for b in backup_xmls:
            print(f"   - {b}")

    # --------------------------------------------------
    # Optional: solver_removed_links.csv under /data
    # --------------------------------------------------
    dropped_csv_path = data_folder / "solver_removed_links.csv"
    if dropped_csv_path.exists():
        print(f"✅ Found solver_removed_links CSV at: {dropped_csv_path}")
        dropped_csv_arg: str | None = str(dropped_csv_path)
    else:
        print(
            "ℹ️ No solver_removed_links.csv found under /data; "
            "QC will run without solver-dropped-link annotations."
        )
        dropped_csv_arg = None

    # Get output path on S3 where QC writes its artifacts
    output_path = f"s3://{bucket_name}/{dataset_name}/image_tile_alignment/alignment_metrics"
    print(f"🧪 QC output will be written to: {output_path}")

    # ----------------------------
    # Run QC pipeline inline
    # ----------------------------
    s3 = create_s3_client()

    # Load XML + base structures
    root = load_xml_root(str(xml_path), s3)
    setup_to_grid = get_nominal_grid(root)
    rows = extract_pairwise_rows(root, xy_thres)
    rows_sorted = sorted(rows, key=lambda r: r[5], reverse=True)

    # Dropped-link info (optional)
    from typing import Optional, Set, Dict, Tuple  # local to keep imports minimal

    dropped_pairs: Optional[Set[Tuple[int, int]]] = None
    pair_errors: Dict[Tuple[int, int], float] = {}

    if dropped_csv_arg:
        print(
            f"🔎 Attempting to load solver-dropped links from: "
            f"{dropped_csv_arg}"
        )
        dropped_pairs_loaded, pair_errors_loaded = load_dropped_pairs(
            dropped_csv_arg
        )
        if dropped_pairs_loaded:
            dropped_pairs = dropped_pairs_loaded
            pair_errors = pair_errors_loaded
            print(
                f"✅ Using {len(dropped_pairs)} dropped pair(s) "
                "for QC annotations."
            )
        else:
            print(
                "⚠️ No valid dropped pairs found in solver_removed_links.csv; "
                "continuing without dropped-link annotations."
            )

    # Metric writers
    csv_writer = PairwiseCSVWriter(output_path, s3)
    corr_shift = CorrAndShiftPlots(output_path, s3)
    links_grid = LinksGridPlot(output_path, s3)
    dropped_report = DroppedLinksReport(output_path, s3)

    csv_uri = csv_writer.write(rows_sorted, dropped_pairs)
    (
        corr_png_uri,
        shifts_all_png_uri,
        shifts_kept_png_uri,
    ) = corr_shift.make_plots(rows_sorted, dropped_pairs)

    links_grid_png_uri = links_grid.make_plot(
        rows, setup_to_grid, dropped_pairs
    )

    dropped_txt_uri = None
    if dropped_pairs:
        dropped_txt_uri = dropped_report.write(
            rows_sorted, dropped_pairs, pair_errors
        )
        print("  Dropped links report:", dropped_txt_uri)

    print("QC done.")
    print("  CSV  :", csv_uri)
    print("  Plots:")
    print("    corr vs rank   :", corr_png_uri)
    print("    shifts (all)   :", shifts_all_png_uri)
    print("    shifts (kept)  :", shifts_kept_png_uri)
    print("    links (grid)   :", links_grid_png_uri)
    if dropped_txt_uri:
        print("    dropped link metrics:", dropped_txt_uri)

    # Mirror QC output from S3 back into /results
    mirror_s3_prefix_to_results(output_path, results_dir)

    # 🔎 Finally, list what we got in /results so we know what to parse later
    list_results_tree(results_dir)


if __name__ == "__main__":
    main()