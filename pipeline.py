from pathlib import Path
import sys
import json
from urllib.parse import urlparse
import boto3


def mirror_s3_prefix_to_results(s3_prefix: str, results_dir: Path) -> None:
    """
    Mirror all S3 objects under `s3_prefix` into the local `/results` directory,
    preserving relative paths, and print what we downloaded.
    """
    parsed = urlparse(s3_prefix)
    bucket = parsed.netloc
    prefix = parsed.path.lstrip("/")

    print(f"🔍 Mirroring S3 prefix: s3://{bucket}/{prefix} -> {results_dir}")

    s3 = boto3.client("s3")
    paginator = s3.get_paginator("list_objects_v2")
    total_files = 0

    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        contents = page.get("Contents", [])
        if not contents:
            continue

        for obj in contents:
            key = obj["Key"]
            # Skip any "directory" placeholders
            if key.endswith("/"):
                continue

            # Relative path under prefix
            rel = key[len(prefix):].lstrip("/")
            local_path = results_dir / rel
            local_path.parent.mkdir(parents=True, exist_ok=True)

            print(f"📥 Downloading: s3://{bucket}/{key} -> {local_path}")
            s3.download_file(bucket, key, str(local_path))
            total_files += 1

    print(f"✅ Finished mirroring {total_files} file(s) from {s3_prefix} into {results_dir}")


def list_results_tree(results_dir: Path) -> None:
    """
    Recursively list everything under /results so we can see what QC produced.
    """
    print(f"\n📂 Contents of {results_dir}:")
    if not results_dir.exists():
        print("   (directory does not exist)")
        return

    count = 0
    for p in sorted(results_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(results_dir)
            size = p.stat().st_size
            print(f"   - {rel} ({size} bytes)")
            count += 1

    if count == 0:
        print("   (no files found)")
    else:
        print(f"   → Total files: {count}")


def _safe_read_json(path: Path) -> dict:
    try:
        with path.open("r") as f:
            return json.load(f)
    except FileNotFoundError:
        print(f"⚠️  JSON file not found: {path}")
    except Exception as e:
        print(f"⚠️  Error reading JSON {path}: {e!r}")
    return {}


def main() -> None:
    code_dir = Path(__file__).resolve().parent

    # Ensure /code is on sys.path so `qc` can be imported
    if str(code_dir) not in sys.path:
        sys.path.insert(0, str(code_dir))

    # Import QC after sys.path setup
    from qc import quality_control

    xy_thres = 2.0
    bad_corr_thres = 0.9  # links below this are drawn as 'bad' on the grid

    # Ensure /results exists
    results_dir = Path("/results")
    results_dir.mkdir(parents=True, exist_ok=True)

    # Locate input XML & JSON in /data
    data_folder = Path("/data")
    if not data_folder.exists():
        print("⚠️  /data does not exist. Nothing to QC yet. Exiting gracefully.")
        return

    # Fetch dataset name from path
    bucket_name = "aind-open-data"
    data_description_path = data_folder / "output_aind_metadata" / "data_description.json"
    if not data_description_path.exists():
        print(f"⚠️  Expected metadata not found at: {data_description_path}")
        print("Skipping QC and exiting gracefully.")
        return

    dd = _safe_read_json(data_description_path)
    dataset_name = dd.get("name")
    if not dataset_name:
        print("⚠️  No valid 'name' found in data_description.json. Skipping QC and exiting gracefully.")
        return

    # --------------------------------------------------
    # Find BigStitcher XML + any variants (e.g. .xml~1)
    # --------------------------------------------------
    # This will match:
    #   bigstitcher.xml
    #   bigstitcher.xml~1
    #   bigstitcher_view.settings.xml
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

    # Get output path on S3 where QC writes its artifacts
    output_path = f"s3://{bucket_name}/{dataset_name}/image_tile_alignment/alignment_metrics"
    print(f"🧪 QC output will be written to: {output_path}")

    # Run QC (writes to S3) using the main XML
    qc = quality_control(str(xml_path), output_path, xy_thres, bad_corr_thres)
    qc.run_qc()

    # Mirror QC output from S3 back into /results
    mirror_s3_prefix_to_results(output_path, results_dir)

    # 🔎 Finally, list what we got in /results so we know what to parse later
    list_results_tree(results_dir)


if __name__ == "__main__":
    main()
