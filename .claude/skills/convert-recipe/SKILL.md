---
name: convert-recipe
description: Convert a recipe link (a TikTok, YouTube or Reddit video, or a recipe web page) into a written recipe and post it to the Recipe Box app. Use when the user says "convert this recipe", pastes a tiktok.com / vt.tiktok.com / vm.tiktok.com, youtube.com or recipe site link, or asks to add recipes (including from their bookmarks) to the recipe box.
---

# Convert a recipe

Run everything from the project root (`E:\workspaces\personal\tiktok_recipe`). Handle each URL on its own; one failure must not stop the others.

- **Recipe web pages** (food blogs, Delish, Taste of Home and the like): follow **Web recipes** below.
- **Videos** (TikTok, YouTube, Reddit video posts): follow steps 1 to 5.

## Web recipes

```bash
py -3.12 extractor/web_extract.py "<url>" ["<url>" ...]
```

It reads the schema.org Recipe the page embeds and writes `work/web-<slug>/` with `meta.json`, `recipe.json` (already filled in) and `cover.jpg`. It prints one line per URL: the folder, or `FAILED <url>: <reason>`.

- Read each `recipe.json` before publishing. The ingredient parser splits lines into quantity, unit, item and note; check for an amount left in `item`, a real ingredient name pushed into `note`, two ingredients joined with "AND", and section headers listed as ingredients. Fix them by hand, and tidy titles like "Best X Recipe - How to Make X".
- `FAILED ... no schema.org Recipe`: the page has no recipe data. Read the page and write `recipe.json` yourself with the rules in step 3, and a `meta.json` with `source_url` and `site`.
- A bookmark pointing at a site's home page or a `?p=123` link is fine: the extractor keeps the query when it identifies the page.

Then publish it with step 4. Web recipes have no video id; the app spots a re-import by `source_url`.

## 1. Extract

```bash
py -3.12 extractor/extract.py "<url>"
```

yt-dlp handles TikTok, YouTube and Reddit video links. Prints `work/<video_id>/meta.json`. The folder also has `transcript.txt` and `frames/frame_NN.jpg`. The video itself is already deleted.

If yt-dlp fails with "Unexpected response", "Unable to extract" or any other extractor error, TikTok has probably changed its site. Upgrade once and retry:

```bash
py -3.12 -m pip install --user -U --pre "yt-dlp[default,curl-cffi]"
```

If it still fails, report the error to the user and move on.

## 2. Read the sources

- Read `meta.json` (caption, creator, `needs_visual`) and `transcript.txt`.
- **Frames:** if `needs_visual` is true, the video is mostly music with on-screen text. Read every frame and transcribe the text on screen: ingredients, amounts and steps. Otherwise read 3–4 frames spread across the video. That's enough to check for text overlays with quantities and to choose a cover.
- Many creators put the full recipe in the caption. When they do, it's usually the most exact source for quantities.

## 3. Write `work/<video_id>/recipe.json`

```json
{
  "title": "string",
  "servings": "string or null",
  "total_time": "string or null",
  "ingredients": [{"quantity": "1 1/2", "unit": "cups", "item": "beef broth", "note": null, "estimated": false}],
  "steps": ["one instruction per string"],
  "notes": ["string"],
  "cover_frame": "frame_NN.jpg"
}
```

Rules:
- **Never invent quantities.** If no source states an amount, set `quantity` and `unit` to null and `estimated` to true. Use `"to taste"` in `note` where that fits.
- Quantities stay strings, e.g. `"1/2"` and `"1 1/2"`.
- Fix obvious mis-transcriptions of ingredient names, such as "time" → "thyme" or "cumming" → "cumin".
- When the transcript, caption and on-screen text disagree, pick the most specific one and add a note describing the conflict.
- Write steps in plain imperative language. Drop filler and jokes, but keep useful tips as notes.
- Add a note if servings aren't stated.
- `cover_frame`: the frame that best shows the finished dish, not a person talking or raw ingredients.

## 4. Publish

```bash
py -3.12 extractor/publish.py work/<job> [work/<job> ...]
```

It takes several job folders at once and reads `RECIPES_URL` and `RECIPES_API_TOKEN` from `extractor/.env` and prints each recipe URL. Each job folder is deleted after it posts successfully.

- `ALREADY EXISTS`: the video or page was converted before. Ask the user before re-running with `--overwrite`, which replaces the existing recipe. The site has no edit or delete for now, so `--overwrite` is also how to fix a bad conversion.
- `HTTP 401`: the token in `extractor/.env` doesn't match the app's `recipes_api_token` credential.
- Connection refused while pointed at localhost: start the app with `bin/dev`, or point `RECIPES_URL` at production.

## 5. Report

Give the user the recipe title, the URL, and anything they should check: estimated quantities, conflicts, or recipes read mostly from frames.
