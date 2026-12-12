#!/usr/bin/env python3
"""Rebuild compact ENCONTREAQUIX series and novela indexes from the M3U source files.

Generator version: 2.

The generated files are consumed by RedeBR/encontreaquix/js/app.js. Keep this schema
in sync with that application.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SERIES_DIR = ROOT / "encontreaquix" / "SERIES"

ATTR_CACHE: dict[str, re.Pattern[str]] = {}
SHARD_COUNTS = {"series": 32, "novelas": 8}
GENERATED_SHARDS: dict[str, dict[str, list[dict[str, Any]]]] = {}
EPISODE_PATTERNS = (
    re.compile(r"S(\d{1,3})E(\d{1,4})", re.IGNORECASE),
    re.compile(r"(\d{1,2})x(\d{1,3})", re.IGNORECASE),
)


def clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def attr(line: str, name: str) -> str:
    pattern = ATTR_CACHE.get(name)
    if pattern is None:
        pattern = re.compile(r'(?:^|\s)' + re.escape(name) + r'="([^"]*)"', re.IGNORECASE)
        ATTR_CACHE[name] = pattern
    match = pattern.search(line)
    return match.group(1) if match else ""


def title_base(name: str) -> str:
    name = clean(name)
    patterns = (
        r"\s+S\d{1,3}E\d{1,4}.*$",
        r"\s+T\d{1,3}\s*E\d{1,4}.*$",
        r"\s+\d{1,2}x\d{1,3}.*$",
        r"\s+-\s+(?:temporada|season)\s+\d+.*$",
    )
    for pattern in patterns:
        name = re.sub(pattern, "", name, flags=re.IGNORECASE)
    return name.strip()


def stable_id(value: str) -> str:
    """Match the small FNV-1a identifier used when the initial indexes were built."""
    h = 2166136261
    encoded = value.encode("utf-16-le")
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset : offset + 2], "little")
        h ^= unit
        h = (h * 16777619) & 0xFFFFFFFF
    return f"{h:08x}"


def sort_key(value: str) -> str:
    # Deterministic accent-insensitive Portuguese-friendly ordering on GitHub runners.
    return unicodedata.normalize("NFKD", value).casefold()


def read_m3u_entries(path: Path):
    """Yield EXTINF line and the following playable URL, skipping blank/comment lines."""
    with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
        pending: str | None = None
        for raw_line in handle:
            line = raw_line.strip()
            if pending is None:
                if line.startswith("#EXTINF:"):
                    pending = line
                continue
            if not line or line.startswith("#"):
                continue
            yield pending, line
            pending = None


def build_catalog(catalog_type: str, files: list[Path]) -> dict[str, Any]:
    if not files:
        raise RuntimeError(f"No M3U files found for {catalog_type}.")

    shows: dict[str, dict[str, Any]] = {}
    total_episodes = 0

    for path in files:
        relative_name = path.name
        part_episodes = 0
        for extinf, url in read_m3u_entries(path):
            comma = extinf.find(",")
            display = clean(extinf[comma + 1 :]) if comma >= 0 else clean(attr(extinf, "tvg-name"))
            tvg_name = clean(attr(extinf, "tvg-name") or display)
            name = title_base(tvg_name)
            if not name:
                continue

            episode_text = display + " " + tvg_name
            episode_match = EPISODE_PATTERNS[0].search(episode_text)
            if episode_match:
                season_number = int(episode_match.group(1))
                episode_number = int(episode_match.group(2))
            else:
                episode_match = EPISODE_PATTERNS[1].search(episode_text)
                season_number = int(episode_match.group(1)) if episode_match else 1
                episode_number = int(episode_match.group(2)) if episode_match else 0

            key = name.lower()
            show = shows.get(key)
            if show is None:
                show = {
                    "id": stable_id(key),
                    "shard": f"{catalog_type}_episodes_{int(stable_id(key), 16) % SHARD_COUNTS[catalog_type]:02d}.json",
                    "name": name,
                    "logo": attr(extinf, "tvg-logo"),
                    "group": attr(extinf, "group-title"),
                    "episodes": 0,
                    "seasons": set(),
                    "parts": [],
                    "_part_set": set(),
                }
                shows[key] = show

            show["episodes"] += 1
            show["seasons"].add(season_number)
            shard_file = show["shard"]
            shard_items = GENERATED_SHARDS.setdefault(shard_file, {})
            shard_items.setdefault(show["id"], []).append({
                "display": display,
                "url": url,
                "season": season_number,
                "episode": episode_number,
            })
            if relative_name not in show["_part_set"]:
                show["_part_set"].add(relative_name)
                show["parts"].append(relative_name)
            if not show["logo"]:
                show["logo"] = attr(extinf, "tvg-logo")
            if not show["group"]:
                show["group"] = attr(extinf, "group-title")

            part_episodes += 1
            total_episodes += 1

        if part_episodes == 0:
            raise RuntimeError(f"No playable EXTINF entries found in {relative_name}.")

    items = []
    for show in sorted(shows.values(), key=lambda item: sort_key(item["name"])):
        season_numbers = sorted(show["seasons"])
        items.append({
            "id": show["id"],
            "shard": show["shard"],
            "name": show["name"],
            "logo": show["logo"],
            "group": show["group"],
            "episodes": show["episodes"],
            "seasonCount": len(season_numbers),
            "seasonNumbers": season_numbers,
            "parts": show["parts"],
        })

    return {
        "version": 2,
        "catalogType": catalog_type,
        "totalShows": len(items),
        "totalEpisodes": total_episodes,
        "items": items,
    }


def write_json(path: Path, data: dict[str, Any]) -> bool:
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == serialized:
        print(f"Unchanged: {path.relative_to(ROOT)}")
        return False
    path.write_text(serialized, encoding="utf-8")
    print(f"Updated: {path.relative_to(ROOT)} ({len(serialized)} bytes)")
    return True


def write_index(path: Path, data: dict[str, Any]) -> bool:
    changed = write_json(path, data)
    if changed:
        print(f"  {data['totalShows']} titles, {data['totalEpisodes']} episodes")
    return changed


def write_episode_shards() -> bool:
    changed = False
    for filename, items in sorted(GENERATED_SHARDS.items()):
        data = {
            "version": 1,
            "catalogType": "novelas" if filename.startswith("novelas_") else "series",
            "items": items,
        }
        changed |= write_json(SERIES_DIR / filename, data)
    return changed


def main() -> int:
    series_files = sorted(SERIES_DIR.glob("series_parte*.m3u"))
    novela_files = sorted(SERIES_DIR.glob("seriesNovela_parte*.m3u"))

    GENERATED_SHARDS.clear()
    series = build_catalog("series", series_files)
    novelas = build_catalog("novelas", novela_files)

    expected = {
        "series": (209062, 1),
        "novelas": (44046, 1),
    }
    for name, data in (("series", series), ("novelas", novelas)):
        expected_episodes, expected_shows = expected[name]
        print(
            f"{name}: {data['totalShows']} titles, "
            f"{data['totalEpisodes']} episodes"
        )
        # Guard against accidentally indexing a truncated or partially checked-out list.
        if data["totalEpisodes"] == 0 or data["totalShows"] == 0:
            raise RuntimeError(f"Generated {name} index is unexpectedly empty.")
        if data["totalEpisodes"] < expected_episodes * 0.5:
            raise RuntimeError(
                f"Generated {name} index is much smaller than the last known catalog. "
                "Refusing to replace the published index."
            )

    changed = False
    changed |= write_index(SERIES_DIR / "series_catalog_index.json", series)
    changed |= write_index(SERIES_DIR / "novelas_catalog_index.json", novelas)
    changed |= write_episode_shards()
    print("Indexes and episode shards rebuilt." if changed else "Indexes and episode shards already up to date.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # Fail the workflow loudly instead of publishing partial indexes.
        print(f"ERROR: {exc}", file=sys.stderr)
        raise

# ENCONTREAQUIX index build workflow enabled.

# Publish generated catalog indexes after staging.
# Episode shard generation is enabled; each show points to one compact JSON shard.
