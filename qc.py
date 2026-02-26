# qc.py

import csv
import io
from pathlib import Path
import boto3
import matplotlib.pyplot as plt
import numpy as np
import xml.etree.ElementTree as ET
from matplotlib.lines import Line2D

class quality_control:
    def __init__(self, xml_path: str | Path, out_s3_prefix: str, xy_thresh_log2: float, bad_corr_thresh: float):
        self.xml_path = str(xml_path)
        self.out_s3_prefix = out_s3_prefix
        self.xy_thresh_log2 = xy_thresh_log2
        self.bad_corr_thresh = bad_corr_thresh
        self.INDEX_RANGE_MULTIPLIER = 5.0  
        self.s3 = boto3.client("s3")

    # ----------------------------
    # Small helpers
    # ----------------------------

    @staticmethod
    def parse_s3_uri(uri: str):
        """
        Split an s3://bucket/key URI into (bucket, key).
        """
        uri = str(uri)
        if not uri.startswith("s3://"):
            raise ValueError(f"Expected S3 URI starting with s3://, got {uri!r}")
        without = uri[5:]
        bucket, sep, key = without.partition("/")
        if not bucket or not sep or not key:
            raise ValueError(f"Invalid S3 URI {uri!r}; expected s3://bucket/key")
        return bucket, key

    @staticmethod
    def s3_path_join(prefix: str, filename: str) -> str:
        """
        Join an S3 'directory' prefix and a filename.
        E.g. s3://bucket/path -> s3://bucket/path/filename
        """
        return prefix.rstrip("/") + "/" + filename

    def load_xml_root(self) -> ET.Element:
        """
        Load the BigStitcher XML from either:
        - S3 if xml_path starts with 's3://'
        - local filesystem otherwise
        """
        path_str = str(self.xml_path)
        if path_str.startswith("s3://"):
            # S3 load
            bucket, key = self.parse_s3_uri(path_str)
            resp = self.s3.get_object(Bucket=bucket, Key=key)
            data = resp["Body"].read()
            return ET.fromstring(data)
        else:
            # Local file load
            return ET.parse(path_str).getroot()

    @staticmethod
    def parse_affine_3x4(text: str) -> np.ndarray:
        vals = np.array(text.split(), dtype=float)
        if vals.size != 12:
            raise ValueError(f"Expected 12 values in 3x4 affine, got {vals.size}")
        return vals.reshape(3, 4)

    @staticmethod
    def is_pure_translation(aff: np.ndarray, atol: float = 1e-9) -> bool:
        return np.allclose(aff[:, :3], np.eye(3), atol=atol)

    def save_figure_to_s3(self, figure, s3_uri: str, dpi: int = 200):
        """
        Save a Matplotlib figure as PNG directly to S3.
        """
        bucket, key = self.parse_s3_uri(s3_uri)
        buf = io.BytesIO()
        figure.savefig(buf, dpi=dpi, format="png", bbox_inches="tight")
        plt.close(figure)
        buf.seek(0)
        self.s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=buf.getvalue(),
            ContentType="image/png",
        )

    def save_scatter_to_s3(self, x, y, xlabel, ylabel, title, s3_uri: str):
        fig = plt.figure()
        ax = fig.add_subplot(111)
        ax.scatter(x, y, s=10)
        ax.set_xlabel(xlabel)
        ax.set_ylabel(ylabel)
        ax.set_title(title)
        fig.tight_layout()
        self.save_figure_to_s3(fig, s3_uri)

    # ----------------------------
    # Core logic
    # ----------------------------

    def get_nominal_grid(self, root: ET.Element):
        """
        From <ViewRegistrations>, read 'Translation to Nominal Grid' transforms
        and convert them into discrete (gridX, gridY, gridZ) indices.

        Returns:
            setup_to_grid: dict[setup_id] = (gridX, gridY, gridZ)
        """
        vr_root = root.find("ViewRegistrations")
        if vr_root is None:
            raise RuntimeError("No <ViewRegistrations> in XML")

        # setup -> nominal (x,y,z) translations
        setup_to_xyz = {}

        for vr in vr_root.findall("ViewRegistration"):
            setup = int(vr.get("setup"))
            nominal = None

            for vt in vr.findall("ViewTransform"):
                name = (vt.findtext("Name") or "").strip()
                if name != "Translation to Nominal Grid":
                    continue

                aff_text = vt.findtext("affine")
                if not aff_text:
                    continue

                aff = self.parse_affine_3x4(aff_text)
                if not self.is_pure_translation(aff):
                    # nominal grid transforms should be pure translations
                    continue

                nominal = aff[:, 3].astype(float)
                break

            if nominal is not None:
                setup_to_xyz[setup] = nominal

        if not setup_to_xyz:
            raise RuntimeError("No 'Translation to Nominal Grid' transforms found")

        # Convert continuous xyz to discrete grid indices
        xs = sorted({float(v[0]) for v in setup_to_xyz.values()})
        ys = sorted({float(v[1]) for v in setup_to_xyz.values()})
        zs = sorted({float(v[2]) for v in setup_to_xyz.values()})

        x_to_ix = {x: i for i, x in enumerate(xs)}
        y_to_iy = {y: i for i, y in enumerate(ys)}
        z_to_iz = {z: i for i, z in enumerate(zs)}

        setup_to_grid = {}
        for setup, xyz in setup_to_xyz.items():
            gx = x_to_ix[float(xyz[0])]
            gy = y_to_iy[float(xyz[1])]
            gz = z_to_iz[float(xyz[2])]
            setup_to_grid[setup] = (gx, gy, gz)

        return setup_to_grid

    def extract_pairwise_rows(self, root: ET.Element):
        """
        Parse <StitchingResults> and return a list of rows:

        [TileA, TileB, ShiftX, ShiftY, ShiftZ,
         Correlation, OverlapX, OverlapY, OverlapZ, Alignment]

        Also deduplicates entries so that (a,b) with identical shift/corr isn't
        written twice.
        """
        sr = root.find("StitchingResults")
        if sr is None:
            raise RuntimeError("No <StitchingResults> in XML")

        rows = []
        seen = set()  # (min(a,b), max(a,b), sx, sy, sz, corr)

        xy_thresh_log2 = self.xy_thresh_log2

        for pr in sr.findall("PairwiseResult"):
            a = int(pr.get("view_setup_a"))
            b = int(pr.get("view_setup_b"))

            # 3x4 affine from <shift>
            shift_aff = self.parse_affine_3x4(pr.find("shift").text)
            if not self.is_pure_translation(shift_aff):
                raise SystemExit(f"Non-translation detected between {a} and {b}")

            shifts = shift_aff[:, 3].astype(float)  # (x,y,z)
            corr = float(pr.find("correlation").text)

            # Overlap bounding box -> extent in X/Y/Z
            bb = np.array(
                pr.find("overlap_boundingbox").text.split(),
                dtype=float,
            ).reshape(2, 3)
            ext = bb[1] - bb[0]  # (dx, dy, dz)
            overlap_x, overlap_y, overlap_z = ext.tolist()

            # Classify orientation
            eps = 1e-9
            x = max(abs(overlap_x), eps)
            y = max(abs(overlap_y), eps)

            if np.log2(x / y) > xy_thresh_log2:
                align = "top_bottom"
            elif np.log2(y / x) > xy_thresh_log2:
                align = "left_right"
            else:
                align = "corner"

            sx_round = round(float(shifts[0]), 3)
            sy_round = round(float(shifts[1]), 3)
            sz_round = round(float(shifts[2]), 3)
            corr_round = round(corr, 6)

            key = (min(a, b), max(a, b), sx_round, sy_round, sz_round, corr_round)
            if key in seen:
                continue
            seen.add(key)

            rows.append(
                [
                    a,
                    b,
                    sx_round,
                    sy_round,
                    sz_round,
                    corr_round,
                    float(overlap_x),
                    float(overlap_y),
                    float(overlap_z),
                    align,
                ]
            )

        return rows

    def write_pairwise_csv(self, rows_sorted):
        header = [
            "TileA",
            "TileB",
            "ShiftX",
            "ShiftY",
            "ShiftZ",
            "Correlation",
            "OverlapX",
            "OverlapY",
            "OverlapZ",
            "Alignment",
        ]

        csv_s3_uri = self.s3_path_join(self.out_s3_prefix, "pairwise_links.csv")
        bucket, key = self.parse_s3_uri(csv_s3_uri)

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(header)
        w.writerows(rows_sorted)
        data = buf.getvalue().encode("utf-8")

        self.s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType="text/csv",
        )

        return csv_s3_uri

    def make_corr_and_shift_plots(self, rows_sorted):
        """
        Plots:
        - corr vs rank (all) -> 01_corr_rank.png
        - three stacked subplots for ShiftX / ShiftY / ShiftZ with
          orientation groups along X (Top/Bottom, Left/Right, Corner),
          and points spread horizontally within each group -> 02_shifts_all.png

        PNGs are written to S3 under self.out_s3_prefix.
        """
        # ----- pull arrays out of rows -----
        corr = np.array([r[5] for r in rows_sorted], dtype=float)
        sx = np.array([r[2] for r in rows_sorted], dtype=float)
        sy = np.array([r[3] for r in rows_sorted], dtype=float)
        sz = np.array([r[4] for r in rows_sorted], dtype=float)
        rank = np.arange(1, len(rows_sorted) + 1)  # 1..N for corr plot
        aligns = [r[9] for r in rows_sorted]  # "top_bottom", "left_right", "corner"

        # ----- correlation vs rank -----
        corr_png_s3 = self.s3_path_join(self.out_s3_prefix, "corr_rank.png")
        self.save_scatter_to_s3(
            rank,
            corr,
            "Pair rank (corr desc)",
            "Correlation",
            "Pairwise correlation (ranked)",
            corr_png_s3,
        )

        # ----- helper for min/max with a tiny pad -----
        def axis_min_max(arr: np.ndarray):
            """Return (ymin, ymax) that span full data with a small padding."""
            if arr.size == 0:
                return (-1.0, 1.0)
            vmin = float(arr.min())
            vmax = float(arr.max())
            if vmin == vmax:
                eps = 1.0 if vmin == 0 else abs(vmin) * 0.1
                return (vmin - eps, vmax + eps)
            pad = 0.05 * (vmax - vmin)
            return (vmin - pad, vmax + pad)

        # ----- grouped / jittered shift plots -----
        fig, axes = plt.subplots(3, 1, figsize=(8, 10), sharex=True)

        shift_arrays = [sx, sy, sz]
        axis_labels = ["X", "Y", "Z"]

        cat_order = ["top_bottom", "left_right", "corner"]
        cat_labels = {
            "top_bottom": "Top / Bottom",
            "left_right": "Left / Right",
            "corner": "Corner",
        }
        # base x positions for each category group
        x_base = {cat: i for i, cat in enumerate(cat_order)}

        for ax, shifts, axis_label in zip(axes, shift_arrays, axis_labels):
            for cat in cat_order:
                idxs_cat = [i for i, a in enumerate(aligns) if a == cat]
                if not idxs_cat:
                    continue

                idxs_cat = np.array(idxs_cat, dtype=int)
                y_vals = shifts[idxs_cat]

                # Spread points horizontally within the group using an index-based offset
                n_cat = len(idxs_cat)
                if n_cat == 1:
                    offsets = np.array([0.0])
                else:
                    # Evenly space in [-0.4, 0.4]
                    offsets = np.linspace(-0.4, 0.4, n_cat)

                x_vals = x_base[cat] + offsets

                ax.scatter(x_vals, y_vals, s=10, label=cat_labels[cat])

            # Y limits = full min/max of this shift axis (with small pad)
            ymin, ymax = axis_min_max(shifts)
            ax.set_ylim(ymin, ymax)

            ax.set_ylabel(f"Shift{axis_label} (pixels)")
            ax.set_title(f"Shift{axis_label} by orientation group")
            ax.legend()

        # Shared X axis: group labels at integer positions
        axes[-1].set_xticks(list(x_base.values()))
        axes[-1].set_xticklabels(
            [cat_labels[c] for c in cat_order],
            rotation=15,
        )
        axes[-1].set_xlabel("Link orientation group")

        fig.tight_layout()

        shifts_png_s3 = self.s3_path_join(self.out_s3_prefix, "shifts_all.png")
        self.save_figure_to_s3(fig, shifts_png_s3)

        # Optional console stats
        print("ShiftX min/max:", float(sx.min()), float(sx.max()))
        print("ShiftY min/max:", float(sy.min()), float(sy.max()))
        print("ShiftZ min/max:", float(sz.min()), float(sz.max()))

        return corr_png_s3, shifts_png_s3

    def make_bad_links_grid_plot(self, rows, setup_to_grid):
        """
        Draw tiles at their nominal grid indices, and connect tiles with
        correlation < self.bad_corr_thresh.

        Bad links are color-coded by severity:
          - green : 0.80 <= corr < 0.90
          - yellow: 0.70 <= corr < 0.80
          - red   : corr < 0.70

        PNG is written to S3 under self.out_s3_prefix as 'bad_links_grid.png'.
        """
        if not setup_to_grid:
            return None

        bad_corr_thresh = self.bad_corr_thresh

        all_gx = [g[0] for g in setup_to_grid.values()]
        all_gy = [g[1] for g in setup_to_grid.values()]
        max_gy = max(all_gy) if all_gy else 0

        # Fixed-size figure so width stays consistent
        fig, ax = plt.subplots(figsize=(8, 6))

        # Draw tile nodes (black circles with labels)
        for setup, (gx, gy, gz) in setup_to_grid.items():
            y_plot = max_gy - gy
            ax.scatter(gx, y_plot, s=70, color="black")
            ax.text(gx + 0.03, y_plot + 0.03, str(setup), fontsize=7, color="black")

        # Helper to pick edge color based on correlation
        def edge_color(corr: float) -> str:
            if corr >= 0.80:
                return "tab:green"   # least bad within the "bad" set
            elif corr >= 0.70:
                return "gold"        # medium bad
            else:
                return "red"         # worst

        # Draw edges for "bad" links, color-coded by correlation
        bad_rows = [r for r in rows if r[5] < bad_corr_thresh]  # r[5] = corr
        for r in bad_rows:
            a, b, corr = r[0], r[1], r[5]
            if a not in setup_to_grid or b not in setup_to_grid:
                continue

            gx_a, gy_a, _ = setup_to_grid[a]
            gx_b, gy_b, _ = setup_to_grid[b]
            ay = max_gy - gy_a
            by = max_gy - gy_b

            ax.plot([gx_a, gx_b], [ay, by], linewidth=1, color=edge_color(corr))

        # Legend handles (STACKED: green, yellow, red)
        legend_handles = [
            Line2D([0], [0], color="tab:green", lw=2, label="green: 0.80 ≤ corr < 0.90"),
            Line2D([0], [0], color="gold",      lw=2, label="yellow: 0.70 ≤ corr < 0.80"),
            Line2D([0], [0], color="red",       lw=2, label="red: corr < 0.70"),
        ]

        # Leave room at the top for stacked legend + title
        fig.subplots_adjust(top=0.78)

        # Figure-level legend ABOVE the grid, stacked vertically,
        # and only slightly down from the top
        fig.legend(
            handles=legend_handles,
            title="Bad link bands",
            loc="upper center",
            ncol=1,                      # stack vertically
            bbox_to_anchor=(0.5, 0.95),
            borderaxespad=0.2,
        )

        ax.set_title(f"Low-correlation links on grid (corr < {bad_corr_thresh})")
        ax.set_xlabel("Grid X index")
        ax.set_ylabel("Grid Y index")
        ax.set_aspect("equal", adjustable="box")

        # Layout only for the axes region (below ~0.78)
        fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.78])

        # Save directly to S3
        bad_links_png_s3 = self.s3_path_join(self.out_s3_prefix, "bad_links_grid.png")
        self.save_figure_to_s3(fig, bad_links_png_s3)

        return bad_links_png_s3

    # ----------------------------
    # Public driver
    # ----------------------------

    def run_qc(self) -> None:
        """
        High-level driver: do everything for one XML (local or S3 input;
        S3 outputs).
        """
        # XML
        root = self.load_xml_root()

        # grid layout (for mapping bad links)
        setup_to_grid = self.get_nominal_grid(root)

        # pairwise data (deduped)
        rows = self.extract_pairwise_rows(root)
        rows_sorted = sorted(rows, key=lambda r: r[5], reverse=True)  # by corr desc

        # CSV
        csv_uri = self.write_pairwise_csv(rows_sorted)

        # plots
        corr_png_uri, shifts_png_uri = self.make_corr_and_shift_plots(rows_sorted)
        bad_links_png_uri = self.make_bad_links_grid_plot(rows, setup_to_grid)

        print("QC done.")
        print("  CSV  :", csv_uri)
        print("  Plots:")
        print("    corr vs rank :", corr_png_uri)
        print("    shifts       :", shifts_png_uri)
        print("    bad links    :", bad_links_png_uri)
