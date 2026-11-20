"""
workflow/sfx_scanner.py

Dynamic SFX Library Scanner & Synchronizer:
- Recursively scans assets/sfx/ for all .wav and .mp3 files.
- Builds an available SFX catalog organized by category subfolders (impacts, whooshes, risers, comedy, transitions).
- Synchronizes all discovered SFX assets into remotion/public/sfx/ preserving directory hierarchy.
"""

import os
import shutil
from typing import List, Dict, Any, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SFX_SRC = os.path.join(_REPO_ROOT, "assets", "sfx")
DEFAULT_SFX_DST = os.path.join(_REPO_ROOT, "remotion", "public", "sfx")


def scan_sfx_catalog(sfx_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Recursively scan sfx_dir (defaults to assets/sfx) and return a structured catalog
    of all available audio effects.
    """
    target_dir = sfx_dir or DEFAULT_SFX_SRC
    if not os.path.isdir(target_dir):
        return []

    catalog: List[Dict[str, Any]] = []

    for root, _, files in os.walk(target_dir):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in (".wav", ".mp3"):
                abs_path = os.path.join(root, f)
                rel_path = os.path.relpath(abs_path, target_dir).replace("\\", "/")

                # Infer role from folder name or filename
                parts = rel_path.split("/")
                folder = parts[0].lower() if len(parts) > 1 else ""

                if "impact" in folder or "boom" in f.lower() or "hit" in f.lower():
                    role = "impact"
                elif "whoosh" in folder or "whoosh" in f.lower() or "swish" in f.lower():
                    role = "whoosh"
                elif "riser" in folder or "riser" in f.lower() or "tension" in f.lower():
                    role = "riser"
                elif "comedy" in folder or "pop" in f.lower() or "fart" in f.lower() or "vine" in f.lower():
                    role = "comedy"
                elif "transition" in folder or "ding" in f.lower() or "bell" in f.lower():
                    role = "transition"
                else:
                    role = "impact"

                catalog.append({
                    "rel_path": rel_path,
                    "filename": f,
                    "category": folder or "general",
                    "role": role,
                    "abs_path": abs_path
                })

    # Prioritize categorized subfolder paths over flat root files
    deduped: Dict[str, Dict[str, Any]] = {}
    for item in catalog:
        fn = item["filename"]
        if fn not in deduped:
            deduped[fn] = item
        else:
            # If current item is in a subfolder and existing item was root, replace
            if "/" in item["rel_path"] and "/" not in deduped[fn]["rel_path"]:
                deduped[fn] = item

    final_catalog = list(deduped.values())
    final_catalog.sort(key=lambda x: (x["category"], x["rel_path"]))
    return final_catalog


def sync_sfx_to_remotion(
    src_dir: Optional[str] = None,
    dst_dir: Optional[str] = None
) -> int:
    """
    Recursively sync/copy all discovered SFX from assets/sfx/ to remotion/public/sfx/,
    preserving subfolders so Remotion can load any sound with zero code changes.
    Returns number of files copied.
    """
    source = src_dir or DEFAULT_SFX_SRC
    dest = dst_dir or DEFAULT_SFX_DST

    if not os.path.isdir(source):
        return 0

    os.makedirs(dest, exist_ok=True)
    catalog = scan_sfx_catalog(source)
    synced_count = 0

    for item in catalog:
        rel = item["rel_path"]
        target_path = os.path.join(dest, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(target_path), exist_ok=True)

        # Copy if destination doesn't exist or is older
        src_path = item["abs_path"]
        if not os.path.exists(target_path) or os.path.getmtime(src_path) > os.path.getmtime(target_path):
            shutil.copy2(src_path, target_path)
            synced_count += 1

        # Also copy into root dest if subfolder to guarantee root lookup compatibility
        flat_target = os.path.join(dest, item["filename"])
        if not os.path.exists(flat_target):
            shutil.copy2(src_path, flat_target)

    print(f"[sfx_scanner] Discovered and synced {len(catalog)} SFX files from '{source}' -> '{dest}'.")
    return len(catalog)


if __name__ == "__main__":
    catalog = scan_sfx_catalog()
    print(f"Catalog contains {len(catalog)} sounds:")
    for item in catalog:
        print(f"  [{item['role']}] {item['rel_path']}")
    sync_sfx_to_remotion()
