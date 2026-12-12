"""Post a converted recipe to the Recipe Box app.

Usage: python extractor/publish.py work/<job> [work/<job> ...] [--overwrite]

Merges meta.json + transcript.txt + recipe.json from each job folder and
POSTs them (with the cover) to <RECIPES_URL>/api/recipes. Video jobs come
from extract.py and use the chosen cover frame; web jobs come from
web_extract.py and have no video_id or transcript, and use the page's photo.

Config comes from the environment or extractor/.env:
  RECIPES_URL        e.g. https://mendicant.com   (default http://localhost:3000)
  RECIPES_API_TOKEN  bearer token matching the app's recipes_api_token

On success the job folder is deleted; prints the recipe URL.
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import requests  # installed with yt-dlp[default]


def load_env() -> None:
    env_file = Path(__file__).with_name(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".webp": "image/webp", ".avif": "image/avif"}


def build_payload(job: Path) -> tuple[dict, Path | None]:
    meta = json.loads((job / "meta.json").read_text(encoding="utf-8"))
    recipe = json.loads((job / "recipe.json").read_text(encoding="utf-8"))
    transcript_file = job / "transcript.txt"
    transcript = transcript_file.read_text(encoding="utf-8").strip() if transcript_file.exists() else None

    payload = {
        **{k: recipe.get(k) for k in ("title", "servings", "total_time", "ingredients", "steps", "notes")},
        "source_url": meta.get("canonical_url") or meta["source_url"],
        "video_id": meta.get("video_id"),
        # web jobs name the site; video jobs name the creator's handle
        "creator": meta.get("creator") or meta.get("site"),
        "caption": meta.get("caption") or meta.get("description"),
        "transcript": transcript,
    }
    if recipe.get("cover_frame"):
        cover = job / "frames" / recipe["cover_frame"]
    elif meta.get("cover"):
        cover = job / meta["cover"]
    else:
        cover = None
    return payload, cover if cover and cover.exists() else None


def publish(job: Path, base: str, token: str, overwrite: bool, keep: bool) -> bool:
    payload, cover = build_payload(job)
    data = {"payload": json.dumps(payload, ensure_ascii=False)}
    if overwrite:
        data["overwrite"] = "1"

    mime = IMAGE_TYPES.get(cover.suffix.lower(), "application/octet-stream") if cover else None
    files = {"cover": (cover.name, cover.open("rb"), mime)} if cover else None
    try:
        resp = requests.post(f"{base}/api/recipes", headers={"Authorization": f"Bearer {token}"},
                             data=data, files=files, timeout=60)
    finally:
        if files:
            files["cover"][1].close()

    body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code == 201:
        if not keep:
            shutil.rmtree(job)
        print(body["url"], flush=True)
        return True
    if resp.status_code == 409:
        print(f"ALREADY EXISTS: {job.name} -> {body.get('url')} (rerun with --overwrite to replace)", flush=True)
    else:
        print(f"FAILED {job.name}: HTTP {resp.status_code}: {body.get('error') or resp.text[:500]}", flush=True)
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("jobs", type=Path, nargs="+")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the job folder after posting")
    args = ap.parse_args()

    load_env()
    base = os.environ.get("RECIPES_URL", "http://localhost:3000").rstrip("/")
    token = os.environ.get("RECIPES_API_TOKEN")
    if not token:
        sys.exit("RECIPES_API_TOKEN is not set (environment or extractor/.env)")

    results = [publish(job, base, token, args.overwrite, args.keep) for job in args.jobs]
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
