from microscopy_qc.phase_correlation.run_metrics import RunMetrics

# dropped_csv_path = "examples/solver_removed_links.csv"
# xml_path = "examples/bigstitcher.xml"
# output_path = "examples/metrics"

dropped_csv_path = "s3://aind-open-data/HCR_831990-s5-ls2_2026-06-09_00-00-00_processed_2026-06-11_07-29-32/image_tile_alignment/solver_removed_links.csv"
xml_path = "s3://aind-open-data/HCR_831990-s5-ls2_2026-06-09_00-00-00_processed_2026-06-11_07-29-32/image_tile_alignment/bigstitcher.xml"
output_path = "examples/metrics-test"

# Generate alignment metrics and save to s3
run_metrics = RunMetrics(dropped_csv_path, xml_path, output_path)
run_metrics.run_alignment_metrics()
