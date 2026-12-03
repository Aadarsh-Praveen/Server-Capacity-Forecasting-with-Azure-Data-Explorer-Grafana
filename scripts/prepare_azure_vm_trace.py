"""Prepare a small VM CPU dataset from the Azure Public Dataset V2 trace.

Steps:
  1. Download vmtable and pick ~10 VMs that live for the whole 30-day trace,
     mixing VM categories. Saved to data/selected_vms.csv.
  2. Stream through the vm_cpu_readings files one at a time: download, keep
     only the selected VMs, write a parquet part, delete the raw file.
  3. Convert the trace's relative seconds to real UTC timestamps, anchored so
     the end of the trace lands at the run date (00:00 UTC). The anchor is
     stored in data/trace_metadata.json and reused on later runs.

Resumable: completed parts in data/processed/vm_cpu/ are skipped and partial
downloads continue where they stopped.

Schema reference (github.com/Azure/AzurePublicDataset, AzurePublicDatasetV2.md
and the dataset's schema.csv):
  vmtable.csv.gz:          vm id, subscription id, deployment id,
                           timestamp vm created, timestamp vm deleted,
                           max cpu, avg cpu, p95 max cpu, vm category,
                           vm virtual core count bucket, vm memory (gb) bucket
  vm_cpu_readings-*.csv.gz: timestamp, vm id, min cpu, max cpu, avg cpu
All files have no header row; timestamps are seconds since trace start.

Usage:
  python scripts/prepare_azure_vm_trace.py --max-files 2
  python scripts/prepare_azure_vm_trace.py              # all 195 files
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
from tqdm import tqdm

LINKS_URL = (
    "https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/"
    "AzurePublicDatasetLinksV2.txt"
)

VMTABLE_COLUMNS = [
    "vm_id", "subscription_id", "deployment_id", "vm_created", "vm_deleted",
    "max_cpu", "avg_cpu", "p95_max_cpu", "vm_category", "core_bucket", "memory_bucket",
]
CPU_COLUMNS = ["timestamp", "vm_id", "min_cpu", "max_cpu", "avg_cpu"]

# One VM is picked per slot: (category, core bucket, min avg CPU %, max avg CPU %).
# Mostly Interactive VMs (clear daily cycles) plus a few Delay-insensitive ones
# for contrast, spread across core sizes and CPU levels. The trace's "Unknown"
# category is left out. Core buckets in the trace: 2, 4, 8, 24, >24.
SELECTION_SLOTS = [
    ("Interactive", "2", 15, 25),
    ("Interactive", "2", 40, 60),
    ("Interactive", "4", 5, 15),
    ("Interactive", "4", 25, 40),
    ("Interactive", "4", 40, 60),
    ("Interactive", "8", 15, 25),
    ("Interactive", "24", 5, 15),
    ("Delay-insensitive", "2", 25, 40),
    ("Delay-insensitive", "4", 5, 15),
    ("Delay-insensitive", "8", 40, 60),
]
SELECTION_SEED = 42

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
PARTS_DIR = PROCESSED_DIR / "vm_cpu"
SELECTED_VMS_PATH = DATA_DIR / "selected_vms.csv"
VM_INFO_PATH = PROCESSED_DIR / "vm_info.csv"
METADATA_PATH = DATA_DIR / "trace_metadata.json"

CHUNK_ROWS = 2_000_000


def fetch_links() -> tuple[str, list[tuple[int, str]]]:
    """Return the vmtable URL and the (index, url) list of CPU reading files."""
    resp = requests.get(LINKS_URL, timeout=60)
    resp.raise_for_status()
    urls = [line.strip() for line in resp.text.splitlines() if line.strip()]

    vmtable = [u for u in urls if u.endswith("vmtable.csv.gz")]
    if len(vmtable) != 1:
        sys.exit(f"Expected one vmtable link in {LINKS_URL}, found {len(vmtable)}")

    cpu_files = []
    for u in urls:
        m = re.search(r"vm_cpu_readings-file-(\d+)-of-(\d+)\.csv\.gz$", u)
        if m:
            cpu_files.append((int(m.group(1)), u))
    if not cpu_files:
        sys.exit(f"No vm_cpu_readings links found in {LINKS_URL}")
    return vmtable[0], sorted(cpu_files)


def download(url: str, dest: Path) -> Path:
    """Download url to dest, resuming a partial .part file if one exists."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}

    with requests.get(url, headers=headers, stream=True, timeout=60) as resp:
        if resp.status_code == 416:  # .part already holds the whole file
            part.rename(dest)
            return dest
        resp.raise_for_status()
        if have and resp.status_code != 206:  # server ignored Range; start over
            have = 0
        total = int(resp.headers.get("Content-Length", 0)) + have
        mode = "ab" if have else "wb"
        with open(part, mode) as f, tqdm(
            total=total or None, initial=have, unit="B", unit_scale=True,
            desc=f"  download {dest.name}", leave=False,
        ) as bar:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                f.write(chunk)
                bar.update(len(chunk))
    part.rename(dest)
    return dest


def load_vmtable(path: Path) -> pd.DataFrame:
    print(f"Reading {path.name} ...")
    return pd.read_csv(
        path,
        header=None,
        names=VMTABLE_COLUMNS,
        usecols=["vm_id", "vm_created", "vm_deleted", "avg_cpu", "p95_max_cpu",
                 "vm_category", "core_bucket", "memory_bucket"],
        dtype={"vm_id": str, "vm_category": str, "core_bucket": str, "memory_bucket": str},
    )


def select_vms(vmtable: pd.DataFrame) -> tuple[pd.DataFrame, int, int]:
    trace_start = int(vmtable["vm_created"].min())
    trace_end = int(vmtable["vm_deleted"].max())
    full_trace = vmtable[
        (vmtable["vm_created"] <= trace_start) & (vmtable["vm_deleted"] >= trace_end)
    ]
    print(f"Trace spans {trace_start}s..{trace_end}s "
          f"({(trace_end - trace_start) / 86400:.1f} days); "
          f"{len(full_trace):,} VMs live for the whole trace")
    print(full_trace["vm_category"].value_counts().to_string())

    picks = []
    for category, cores, lo, hi in SELECTION_SLOTS:
        pool = full_trace[
            (full_trace["vm_category"] == category)
            & (full_trace["core_bucket"] == cores)
            & (full_trace["avg_cpu"] >= lo) & (full_trace["avg_cpu"] < hi)
            & ~full_trace["vm_id"].isin([p["vm_id"] for p in picks])
        ]
        if pool.empty:
            sys.exit(f"No candidate VMs for slot {category}, {cores} cores, {lo}-{hi}% CPU")
        picks.append(pool.sample(n=1, random_state=SELECTION_SEED).iloc[0])

    selected = pd.DataFrame(picks).reset_index(drop=True)
    selected.insert(1, "VmLabel", [f"vm-{i:02d}" for i in range(1, len(selected) + 1)])
    selected = selected.rename(columns={
        "vm_id": "VmId", "vm_category": "VmCategory", "core_bucket": "CoreBucket",
        "memory_bucket": "MemoryBucket", "avg_cpu": "TraceAvgCpu",
        "p95_max_cpu": "TraceP95MaxCpu",
    })
    return selected[["VmId", "VmLabel", "VmCategory", "CoreBucket", "MemoryBucket",
                     "TraceAvgCpu", "TraceP95MaxCpu"]], trace_start, trace_end


def load_or_create_metadata(trace_end: int, anchor_date: str | None) -> dict:
    if METADATA_PATH.exists():
        meta = json.loads(METADATA_PATH.read_text())
        print(f"Reusing timestamp anchor from {METADATA_PATH.relative_to(REPO_ROOT)}: "
              f"trace second {meta['trace_end_seconds']} = {meta['anchor_utc']}")
        return meta

    if anchor_date:
        anchor = datetime.strptime(anchor_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        now = datetime.now(timezone.utc)
        anchor = now.replace(hour=0, minute=0, second=0, microsecond=0)
    meta = {
        "description": "Timestamp = anchor_utc - (trace_end_seconds - trace_seconds)",
        "anchor_utc": anchor.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trace_end_seconds": trace_end,
        "trace_start_utc": (anchor - timedelta(seconds=trace_end)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "selection_seed": SELECTION_SEED,
        "selection_slots": [list(s) for s in SELECTION_SLOTS],
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    METADATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    METADATA_PATH.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"Wrote timestamp anchor to {METADATA_PATH.relative_to(REPO_ROOT)}: "
          f"trace second {trace_end} = {meta['anchor_utc']}")
    return meta


def process_cpu_file(raw: Path, selected: pd.DataFrame, trace_start_utc: pd.Timestamp,
                     out: Path) -> int:
    labels = dict(zip(selected["VmId"], selected["VmLabel"]))
    kept = []
    reader = pd.read_csv(
        raw, header=None, names=CPU_COLUMNS, chunksize=CHUNK_ROWS,
        dtype={"timestamp": "int64", "vm_id": str, "min_cpu": "float64",
               "max_cpu": "float64", "avg_cpu": "float64"},
    )
    for chunk in tqdm(reader, desc=f"  filter {raw.name}", unit="chunk", leave=False):
        hit = chunk[chunk["vm_id"].isin(labels.keys())]
        if not hit.empty:
            kept.append(hit)

    df = pd.concat(kept) if kept else pd.DataFrame(columns=CPU_COLUMNS)
    result = pd.DataFrame({
        "Timestamp": trace_start_utc + pd.to_timedelta(df["timestamp"].astype("int64"), unit="s"),
        "VmId": df["vm_id"].astype(str),
        "VmLabel": df["vm_id"].map(labels).astype(str),
        "MinCpu": df["min_cpu"].astype("float64"),
        "MaxCpu": df["max_cpu"].astype("float64"),
        "AvgCpu": df["avg_cpu"].astype("float64"),
    }).sort_values(["VmLabel", "Timestamp"])

    tmp = out.with_name(out.name + ".tmp")
    result.to_parquet(tmp, index=False)
    os.replace(tmp, out)  # a part only exists once it is complete
    return len(result)


def summarize() -> None:
    parts = sorted(PARTS_DIR.glob("part-*.parquet"))
    if not parts:
        return
    df = pd.concat(pd.read_parquet(p) for p in parts)
    print(f"\nProcessed VM CPU data: {len(parts)} part file(s) in "
          f"{PARTS_DIR.relative_to(REPO_ROOT)}/, {len(df):,} rows")
    if df.empty:
        return
    print(f"Time range: {df['Timestamp'].min()} .. {df['Timestamp'].max()} (UTC)")
    per_vm = df.groupby("VmLabel").agg(
        Readings=("AvgCpu", "size"), First=("Timestamp", "min"),
        Last=("Timestamp", "max"), AvgCpu=("AvgCpu", "mean"),
    )
    per_vm["AvgCpu"] = per_vm["AvgCpu"].round(2)
    print(per_vm.to_string())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--max-files", type=int, default=None,
                        help="Process only the first N CPU reading files (default: all)")
    parser.add_argument("--anchor-date", default=None,
                        help="UTC date (YYYY-MM-DD) for the end of the trace; default: today. "
                             "Only used when no trace_metadata.json exists yet.")
    parser.add_argument("--reselect", action="store_true",
                        help="Pick VMs again even if data/selected_vms.csv exists "
                             "(also clears processed parts and the anchor)")
    parser.add_argument("--keep-vmtable", action="store_true",
                        help="Keep the downloaded vmtable (~440 MB) in data/raw/")
    args = parser.parse_args()

    vmtable_url, cpu_files = fetch_links()
    if args.max_files is not None:
        cpu_files = cpu_files[: args.max_files]

    if args.reselect:
        SELECTED_VMS_PATH.unlink(missing_ok=True)
        METADATA_PATH.unlink(missing_ok=True)
        for p in PARTS_DIR.glob("part-*.parquet"):
            p.unlink()

    # 1. VM selection
    if SELECTED_VMS_PATH.exists() and METADATA_PATH.exists():
        selected = pd.read_csv(SELECTED_VMS_PATH, dtype=str)
        meta = load_or_create_metadata(trace_end=0, anchor_date=None)
        print(f"Reusing {len(selected)} VMs from {SELECTED_VMS_PATH.relative_to(REPO_ROOT)}")
    else:
        vmtable_path = download(vmtable_url, RAW_DIR / "vmtable.csv.gz")
        selected, _, trace_end = select_vms(load_vmtable(vmtable_path))
        SELECTED_VMS_PATH.parent.mkdir(parents=True, exist_ok=True)
        selected.to_csv(SELECTED_VMS_PATH, index=False)
        meta = load_or_create_metadata(trace_end, args.anchor_date)
        if not args.keep_vmtable:
            vmtable_path.unlink()
        print(f"Saved selection to {SELECTED_VMS_PATH.relative_to(REPO_ROOT)}")

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    selected[["VmId", "VmLabel", "VmCategory", "CoreBucket", "MemoryBucket"]].to_csv(
        VM_INFO_PATH, index=False)
    print(selected[["VmLabel", "VmCategory", "CoreBucket", "MemoryBucket",
                    "TraceAvgCpu"]].to_string(index=False))

    # 2. CPU readings, one file at a time
    trace_start_utc = pd.Timestamp(meta["trace_start_utc"]).tz_localize(None)
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\nProcessing {len(cpu_files)} CPU reading file(s)")
    for idx, url in tqdm(cpu_files, desc="CPU files", unit="file"):
        out = PARTS_DIR / f"part-{idx:03d}.parquet"
        if out.exists():
            tqdm.write(f"  file {idx:3d}: already processed, skipping")
            continue
        raw = download(url, RAW_DIR / f"vm_cpu_readings-file-{idx}.csv.gz")
        rows = process_cpu_file(raw, selected, trace_start_utc, out)
        raw.unlink()
        tqdm.write(f"  file {idx:3d}: kept {rows:,} rows -> {out.relative_to(REPO_ROOT)}")

    summarize()


if __name__ == "__main__":
    main()
