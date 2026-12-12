"""Turn a recipe web page into a job folder publish.py can post.

Usage: python extractor/web_extract.py <url> [<url> ...] [--out work]

Most recipe sites embed a schema.org Recipe as JSON-LD for search engines.
This reads it and writes work/web-<slug>/:
  meta.json    source url, site name, description, cover file name
  recipe.json  title, servings, total_time, ingredients, steps, notes
  cover.*      the recipe's photo, when the page has one

Ingredients are split into quantity / unit / item / note by a simple parser.
Read recipe.json before publishing: odd phrasings can land in the wrong field.

Prints one line per URL: the job folder, or "FAILED <url>: <reason>".
Pages without a schema.org Recipe fail; convert those by hand.
"""

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from curl_cffi import requests  # installed with yt-dlp[curl-cffi]; many sites block plain clients

TIMEOUT = 30

# ---------------------------------------------------------------- fetching


def fetch(url: str) -> requests.Response:
    resp = requests.get(url, impersonate="chrome", timeout=TIMEOUT, allow_redirects=True)
    resp.raise_for_status()
    return resp


# ---------------------------------------------------------------- JSON-LD

LD_JSON = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


def is_recipe(node: dict) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return "Recipe" in kinds


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def find_recipe(page: str) -> dict | None:
    for block in LD_JSON.findall(page):
        try:
            data = json.loads(block.strip(), strict=False)
        except json.JSONDecodeError:
            continue
        for node in walk(data):
            if is_recipe(node):
                return node
    return None


def meta_tag(page: str, prop: str) -> str | None:
    for pattern in (
        rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)["\']',
        rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']',
    ):
        m = re.search(pattern, page, re.I)
        if m:
            return clean(m.group(1))
    return None


# ---------------------------------------------------------------- cleaning

TAGS = re.compile(r"<[^>]+>")


def clean(text) -> str:
    if text is None:
        return ""
    text = html.unescape(html.unescape(str(text)))  # some sites double-encode
    text = TAGS.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def name_of(value) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("name")
    return clean(value) or None


def duration(value) -> str | None:
    """ISO 8601 duration (PT1H15M) -> '1 hr 15 min'."""
    if not value:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?", str(value).strip(), re.I)
    if not m:
        return clean(value) or None
    days, hours, minutes = (int(x or 0) for x in m.groups())
    hours += days * 24
    hours, minutes = hours + minutes // 60, minutes % 60
    parts = [f"{hours} hr" if hours else "", f"{minutes} min" if minutes else ""]
    return " ".join(p for p in parts if p) or None


def total_time(recipe: dict) -> str | None:
    if recipe.get("totalTime"):
        return duration(recipe["totalTime"])
    total = 0
    for key in ("prepTime", "cookTime"):
        m = re.fullmatch(r"PT?(?:(\d+)H)?(?:(\d+)M)?", str(recipe.get(key) or "").strip(), re.I)
        if m and any(m.groups()):
            total += int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    return duration(f"PT{total}M") if total else None


def servings(value) -> str | None:
    if isinstance(value, list):
        # often ["4", "4 servings"]; keep the most descriptive
        value = max((clean(v) for v in value), key=len, default=None)
    text = re.sub(r"\s*-\s*", "-", normalise(clean(value)))
    return re.sub(r"serving\(s\)", "servings", text) or None


def image_url(value) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("url") or value.get("contentUrl")
    return str(value) if value else None


def instructions(value) -> list[str]:
    steps: list[str] = []

    def add(node):
        if isinstance(node, str):
            # a single string often holds every step on its own line
            for line in re.split(r"\n+|<br\s*/?>|</p>", node, flags=re.I):
                if clean(line):
                    steps.append(clean(line))
        elif isinstance(node, list):
            for child in node:
                add(child)
        elif isinstance(node, dict):
            if node.get("itemListElement"):
                add(node["itemListElement"])  # HowToSection
            else:
                add(node.get("text") or node.get("name") or "")

    add(value)
    # drop a leading "Step 1:" and stray numbering some sites keep in the text,
    # and sign-offs like "Enjoy!" that aren't instructions
    steps = [re.sub(r"^(?:step\s*)?\d+[.):]\s*", "", s, flags=re.I) for s in steps]
    return [s for s in steps if not re.fullmatch(r"(?:serve and )?enjoy[!.]*", s, re.I)]


# ---------------------------------------------------------------- ingredients

FRACTIONS = {"½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4", "⅕": "1/5", "⅖": "2/5",
             "⅗": "3/5", "⅘": "4/5", "⅙": "1/6", "⅚": "5/6", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8"}

UNITS = {
    "cup": "cup", "cups": "cups", "c": "cup",
    "tablespoon": "tablespoon", "tablespoons": "tablespoons", "tbsp": "tbsp", "tbsps": "tbsp", "tbs": "tbsp", "tbl": "tbsp", "t": "tbsp",
    "teaspoon": "teaspoon", "teaspoons": "teaspoons", "tsp": "tsp", "tsps": "tsp",
    "ounce": "oz", "ounces": "oz", "oz": "oz", "fl oz": "fl oz",
    "pound": "lb", "pounds": "lb", "lb": "lb", "lbs": "lb",
    "gram": "g", "grams": "g", "g": "g", "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l",
    "quart": "quart", "quarts": "quarts", "qt": "quart", "pint": "pint", "pints": "pints", "gallon": "gallon",
    "clove": "clove", "cloves": "cloves", "can": "can", "cans": "cans", "jar": "jar", "jars": "jars",
    "package": "package", "packages": "packages", "pkg": "package", "packet": "packet", "packets": "packets",
    "bag": "bag", "box": "box", "bottle": "bottle", "envelope": "envelope",
    "stick": "stick", "sticks": "sticks", "slice": "slice", "slices": "slices",
    "pinch": "pinch", "pinches": "pinches", "dash": "dash", "dashes": "dashes",
    "sprig": "sprig", "sprigs": "sprigs", "bunch": "bunch", "bunches": "bunches", "head": "head", "heads": "heads",
    "stalk": "stalk", "stalks": "stalks", "handful": "handful", "inch": "inch", "inches": "inches",
    "rasher": "slice", "rashers": "slices",  # UK for a slice of bacon
    "fillet": "fillet", "fillets": "fillets", "cm": "cm",
}

# mixed numbers first, so "1 1/2" and "3/4" aren't read as "1" and "3"
NUMBER = r"(?:\d+(?:\s+|-)\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
QUANTITY = re.compile(rf"^({NUMBER}(?:\s*(?:-|–|to)\s*{NUMBER})?)\s*", re.I)
SIZE = re.compile(r"^(\([^)]*\))\s*")  # "1 (14.5 oz) can"
PREP = "|".join([
    "diced", "minced", "chopped", "sliced", "divided", "melted", "softened", "peeled", "grated", "shredded",
    "crushed", "drained", "rinsed", "cut", "cubed", "halved", "quartered", "beaten", "thawed", "packed",
    "finely", "coarsely", "thinly", "roughly", "freshly", "lightly", "room", "at", "to", "optional", "or",
    "plus", "about", "trimmed", "trimed", "seeds", "juiced", "zested", "smashed", "separated", "warmed",
    "undiluted", "removed", "for", "such", "preferably", "julienned", "torn", "stemmed", "deveined", "patted",
    "sifted", "cold", "warm", "hot", "tips", "if", "see", "as",
    "split", "pitted", "cored", "seeded", "cooled", "broken", "mashed", "toasted",
])
CONTAINER = re.compile(
    r"^(\d+(?:\.\d+)?\s*-?\s*(?:ounce|oz|pound|lb|gram|g|ml)\.?)\s+"
    r"(cans?|jars?|packages?|bags?|box(?:es)?|bottles?|packets?|cartons?|containers?)\b\s*", re.I)


def normalise(text: str) -> str:
    for char, frac in FRACTIONS.items():
        text = re.sub(rf"(\d)\s*{char}", rf"\1 {frac}", text)  # 1½ -> 1 1/2
        text = text.replace(char, frac)
    text = text.replace("⁄", "/")
    # WP Recipe Maker wraps notes in double brackets: "garlic ((minced))"
    text = re.sub(r"\(\s*\(", "(", text)
    return re.sub(r"\)\s*\)", ")", text)


def parse_ingredient(raw: str) -> dict:
    text = normalise(clean(raw))
    row = {"quantity": None, "unit": None, "item": text, "note": None, "estimated": False}

    rest = text
    m = QUANTITY.match(rest)
    if m:
        qty = re.sub(r"(\d)-(\d+/\d+)", r"\1 \2", m.group(1))  # 10-3/4 -> 10 3/4
        row["quantity"] = re.sub(r"\s*(?:-|–)\s*", "-", qty).strip()
        rest = rest[m.end():]

    # "1 28-ounce can tomato sauce" / "2 8 oz cans of tomato sauce" -> unit "28-ounce can"
    m = CONTAINER.match(rest)
    if m and row["quantity"]:
        row["unit"] = f"{m.group(1)} {m.group(2)}"
        rest = re.sub(r"^of\s+", "", rest[m.end():], flags=re.I)
        return finish(row, rest, text)

    size = ""
    m = SIZE.match(rest)
    if m and row["quantity"]:
        size, rest = m.group(1), rest[m.end():]

    m = re.match(r"^(fl\.?\s*oz|[a-zA-Z]+)\.?(?=[\s,]|$)\s*", rest)
    if m and row["quantity"]:
        word = m.group(1).lower().replace(".", "")
        word = "fl oz" if word.startswith("fl") else word
        # single letters are only units when written that way on purpose (2 T, 1 c)
        if word in UNITS and (len(word) > 1 or m.group(1) in ("T", "t", "c", "g", "l", "L")):
            unit = UNITS[word]
            if unit == "tbsp" and m.group(1) == "t":
                unit = "tsp"  # lower-case t is teaspoon
            if more_than_one(row["quantity"]) and unit != "inch":  # "12 Rasher" -> 12 slices; "2 inch piece" stays
                unit = next((p for p in (f"{unit}s", f"{unit}es") if p in UNITS.values()), unit)
            row["unit"] = f"{size} {unit}".strip() if size else unit
            rest = rest[m.end():]
            size = ""
    if size:
        rest = f"{size} {rest}"

    rest = re.sub(r"^of\s+", "", rest.strip(), flags=re.I)
    return finish(row, rest, text)


def more_than_one(quantity: str | None) -> bool:
    """'2', '1 1/2' and '2-3' are more than one; '1' and '1/2' are not."""
    if not quantity:
        return False
    whole = quantity.split("-")[-1].split()  # a range counts by its top end
    total = 0.0
    for part in whole:
        num, _, den = part.partition("/")
        try:
            total += float(num) / float(den) if den else float(num)
        except ValueError:
            return False
    return total > 1


def finish(row: dict, rest: str, text: str) -> dict:
    """Split what's left after quantity and unit into item and note."""
    # "butter (softened)" / "onion, diced" -> note. Brackets first: they can hold commas.
    notes = [n.strip() for n in re.findall(r"\(([^)]*)\)", rest) if n.strip()]
    rest = re.sub(r"\s*\([^)]*\)", "", rest).strip()
    # Only split at a comma followed by prep wording: "onion, diced" splits,
    # "boneless, skinless chicken breast, cubed" splits at "cubed".
    m = re.match(rf"^(.*?)\s*,\s*((?:{PREP})\b.*)$", rest, re.I)
    if m and m.group(1):
        rest = m.group(1)
        notes.append(m.group(2))

    if re.search(r"\bto taste\b", rest, re.I):
        rest = re.sub(r"\s*,?\s*\bto taste\b", "", rest, flags=re.I).strip(" ,")
        notes.insert(0, "to taste")

    item = rest.strip(" ,*") or text
    if item.endswith(":") and item.isupper():  # section header such as "MUSTARD SAUCE:"
        item = item.capitalize()
    row["item"] = item
    # "253g, , sliced" / "-diced" -> "253g, sliced" / "diced"
    parts = [p.strip(" -") for n in notes for p in n.split(",")]
    row["note"] = ", ".join(p for p in parts if p) or None
    return row


# ---------------------------------------------------------------- job folder


def canonical(url: str, page: str) -> str:
    m = re.search(r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']', page, re.I)
    if m and m.group(1).startswith("http") and urlparse(html.unescape(m.group(1))).path.strip("/"):
        url = html.unescape(m.group(1))  # ignore a canonical that just points at the home page
    parts = urlparse(url)
    # keep the query only when it is what identifies the page (WordPress ?p=123)
    return urlunparse(parts._replace(query=parts.query if not parts.path.strip("/") else "", fragment=""))


def slug_for(url: str) -> str:
    parts = urlparse(url)
    host = parts.netloc.removeprefix("www.").split(".")[0]
    tail = [p for p in parts.path.split("/") if p and not p.isdigit()]
    name = tail[-1] if tail else (parts.query or "recipe")
    return re.sub(r"[^a-z0-9]+", "-", f"web-{host}-{name}".lower()).strip("-")[:80]


IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/avif": ".avif"}


def save_cover(url: str | None, job: Path) -> str | None:
    if not url:
        return None
    try:
        resp = fetch(url)
    except Exception:
        return None
    ext = IMAGE_TYPES.get(resp.headers.get("content-type", "").split(";")[0].strip())
    if not ext:
        return None
    name = f"cover{ext}"
    (job / name).write_bytes(resp.content)
    if ext in (".avif", ".webp"):
        # link previews (iMessage, Slack) often can't show these; convert to JPEG when ffmpeg is about
        ffmpeg = shutil.which("ffmpeg") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Links/ffmpeg.exe")
        try:
            subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-i", str(job / name), "-q:v", "3", str(job / "cover.jpg")],
                           check=True, timeout=60)
            (job / name).unlink()
            name = "cover.jpg"
        except (OSError, subprocess.SubprocessError):
            pass
    return name


def extract(url: str, out: Path) -> Path:
    resp = fetch(url)
    page = resp.text
    recipe = find_recipe(page)
    if not recipe:
        raise ValueError("no schema.org Recipe on the page")

    source = canonical(str(resp.url), page)
    job = out / slug_for(source)
    job.mkdir(parents=True, exist_ok=True)

    site = meta_tag(page, "og:site_name") or name_of(recipe.get("publisher")) or urlparse(source).netloc.removeprefix("www.")
    author = name_of(recipe.get("author"))
    notes = []
    if author and author.lower() != site.lower():
        notes.append(f"Recipe by {author} ({site}).")

    ingredients = [parse_ingredient(x) for x in recipe.get("recipeIngredient") or recipe.get("ingredients") or [] if clean(x)]
    steps = instructions(recipe.get("recipeInstructions"))
    if not ingredients or not steps:
        notes.append("The page's recipe data was missing ingredients or steps; check the original.")

    meta = {
        "source_url": source,
        "requested_url": url,
        "site": site,
        "author": author,
        "description": clean(recipe.get("description")) or meta_tag(page, "og:description") or "",
        "cover": save_cover(image_url(recipe.get("image")) or meta_tag(page, "og:image"), job),
    }
    parsed = {
        "title": clean(recipe.get("name")) or meta_tag(page, "og:title"),
        "servings": servings(recipe.get("recipeYield")),
        "total_time": total_time(recipe),
        "ingredients": ingredients,
        "steps": steps,
        "notes": notes,
    }
    (job / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (job / "recipe.json").write_text(json.dumps(parsed, indent=2, ensure_ascii=False), encoding="utf-8")
    return job


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--out", default="work", type=Path)
    args = ap.parse_args()

    failed = False
    for url in args.urls:
        try:
            print(extract(url, args.out), flush=True)
        except Exception as e:  # one bad page must not stop the rest
            failed = True
            print(f"FAILED {url}: {e}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
