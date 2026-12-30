"""Public Wikimedia Commons photographs, licensed attribution, and Edge TTS."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

from rendering import RenderError, audio_duration, get_font
from storyboard import Scene, StoryboardError, rank_image_candidates

LOG = logging.getLogger(__name__)
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
DEFAULT_USER_AGENT = "SceneWeave/1.0 (https://github.com/towtu/SceneWeave)"
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
EDGE_TTS_TIMEOUT = 45
NON_PHOTO_TITLE = re.compile(
    r"\b(?:icons?|logos?|diagrams?|drawings?|illustrations?|clip[ -]*art|screenshots?|"
    r"maps?|charts?|data[ -]*sheets?)\b", re.IGNORECASE,
)
Image.MAX_IMAGE_PIXELS = 40_000_000


class MediaError(RuntimeError):
    pass


class PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fragments: list[str] = []

    def handle_data(self, data: str) -> None:
        self.fragments.append(data)


def clean_html(value: str) -> str:
    parser = PlainText()
    parser.feed(value)
    return " ".join(" ".join(parser.fragments).split())[:2000]


@dataclass
class VisualAsset:
    path: Path
    kind: str = "image"
    source: str = "wikimedia-commons"
    title: str = ""
    author: str = ""
    license: str = ""
    license_url: str = ""
    source_url: str = ""
    download_url: str = ""
    credit: str = ""
    query: str = ""
    description: str = ""
    selection_method: str = ""

    def metadata(self) -> dict:
        return {**asdict(self), "path": str(self.path),
                "modifications": "Resized, cropped, slowly panned/zoomed; titles and captions overlaid."}


def validate_asset_url(url: str) -> None:
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname not in {"upload.wikimedia.org", "thumb.wikimedia.org"}
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise MediaError("Refusing an image URL outside Wikimedia's HTTPS upload/thumbnail hosts")


def license_allowed(name: str, url: str) -> bool:
    """Conservative licenses: skip NC/ND/ShareAlike and unclear rights statements."""
    normalized = name.strip().lower()
    parsed = urlparse(url)
    if normalized in {"public domain", "cc0", "cc0 1.0", "cc-zero"}:
        return True
    return (normalized in {"cc by 2.0", "cc by 2.5", "cc by 3.0", "cc by 4.0"}
            and parsed.hostname == "creativecommons.org"
            and parsed.path.startswith("/licenses/by/")
            and parsed.scheme in {"http", "https"})


def search_commons(query: str, user_agent: str) -> list[VisualAsset]:
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": "6", "gsrlimit": "8", "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1280",
        "iiextmetadatalanguage": "en",
        "iiextmetadatafilter": "Artist|LicenseShortName|LicenseUrl|Credit|Restrictions|ImageDescription",
    }
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                          headers={"User-Agent": user_agent, "Accept": "application/json"}) as client:
            response = client.get(COMMONS_API, params=params)
            response.raise_for_status()
            if len(response.content) > 2 * 1024 * 1024:
                raise MediaError("Wikimedia API response exceeds 2 MiB")
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise MediaError(f"Wikimedia search failed: {type(exc).__name__}: {exc}") from exc
    if "error" in data:
        raise MediaError(f"Wikimedia API error: {data['error'].get('info', 'unknown error')}")
    candidates: list[VisualAsset] = []
    pages = data.get("query", {}).get("pages", [])
    if not isinstance(pages, list):
        raise MediaError("Wikimedia returned an invalid pages collection")
    for page in sorted(pages, key=lambda p: p.get("index", 999)):
        # Bitmap search also returns icons, diagrams, and scanned product sheets.
        # Reject obvious graphics by title; ambiguous results may still need review.
        if NON_PHOTO_TITLE.search(page.get("title", "").replace("_", " ")):
            continue
        infos = page.get("imageinfo", [])
        if not infos:
            continue
        info = infos[0]
        if info.get("mime") not in {"image/jpeg", "image/png"}:
            continue
        if info.get("width", 0) < 800 or info.get("height", 0) < 450:
            continue
        metadata = info.get("extmetadata", {})
        value = lambda key: clean_html(str(metadata.get(key, {}).get("value", "")))
        license_name, license_url = value("LicenseShortName"), value("LicenseUrl")
        if not license_allowed(license_name, license_url) or value("Restrictions"):
            continue
        author = value("Artist")
        if not author:
            continue
        url = info.get("thumburl") or info.get("url", "")
        try:
            validate_asset_url(url)
        except (MediaError, ValueError):
            continue
        candidates.append(VisualAsset(
            path=Path(), title=page.get("title", ""), author=author,
            license=license_name, license_url=license_url,
            source_url=info.get("descriptionurl", ""), download_url=url,
            credit=value("Credit"), query=query, description=value("ImageDescription"),
        ))
    return candidates


def download_image(asset: VisualAsset, destination: Path, user_agent: str) -> None:
    validate_asset_url(asset.download_url)
    temporary = destination.with_suffix(".download")
    started = time.monotonic()
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=False,
                          headers={"User-Agent": user_agent}) as client:
            with client.stream("GET", asset.download_url) as response:
                response.raise_for_status()
                total = 0
                with temporary.open("wb") as handle:
                    for chunk in response.iter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES or time.monotonic() - started > 35:
                            raise MediaError("Image download exceeded the 15 MiB / 35-second limit")
                        handle.write(chunk)
        # Pillow decodes content rather than trusting an extension or HTTP Content-Type.
        with Image.open(temporary) as image:
            if image.format not in {"JPEG", "PNG"}:
                raise MediaError("Downloaded data is not a supported photograph")
            if image.width * image.height > 40_000_000:
                raise MediaError("Downloaded image exceeds the 40-megapixel limit")
            image.load()
            prepared = ImageOps.exif_transpose(image).convert("RGB")
            prepared.thumbnail((2400, 1600))
            prepared.save(destination, "JPEG", quality=92)
        asset.path = destination
    except (httpx.HTTPError, OSError, UnidentifiedImageError,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise MediaError(f"Wikimedia image download failed: {type(exc).__name__}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def create_fallback(scene: Scene, destination: Path, index: int) -> None:
    """Procedural illustration, clearly identified as a local fallback in provenance."""
    image = Image.new("RGB", (1600, 900), "#112234")
    draw = ImageDraw.Draw(image)
    for x in range(-600, 1800, 100):
        draw.line((x, 0, x + 600, 900), fill="#193248", width=2)
    subject = " ".join(scene.keywords).lower()
    if any(word in subject for word in ("tree", "forest", "sapling", "seedling", "acorn", "germinat")):
        focus = (scene.keywords[0] + " " + scene.visual_style).lower()
        draw.rectangle((0, 640, 1600, 900), fill="#193a35")
        draw.line((100, 640, 1500, 640), fill="#8caa76", width=4)

        def tree(x: int, ground: int, height: int) -> None:
            top = ground - height
            draw.rectangle((x-18, top+height//3, x+18, ground), fill="#a38355")
            for dx, dy in ((-70, 70), (65, 80), (0, 0)):
                radius = max(50, height//4)
                cx, cy = x+dx, top+radius+dy
                draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill="#41765a", outline="#86b980", width=3)

        if any(word in focus for word in ("fallen", "dead", "log", "decay", "decompos")):
            label = "DECOMPOSITION  /  NUTRIENTS RETURN TO SOIL"
            draw.rounded_rectangle((450, 470, 1130, 625), radius=60, fill="#826246", outline="#bc9965", width=4)
            draw.ellipse((1030, 470, 1180, 625), fill="#bc9965", outline="#6c4b38", width=5)
            for inset in (20, 38, 55):
                draw.ellipse((1030+inset, 470+inset, 1180-inset, 625-inset), outline="#826246", width=3)
            tree(1240, 640, 180)
        elif any(word in focus for word in ("forest canopy", "lush forest", "aerial", "new generation")):
            label = "NEW GENERATIONS  /  A LIVING FOREST"
            for x, height in ((320, 280), (600, 370), (900, 330), (1220, 410)):
                tree(x, 640, height)
        elif any(word in focus for word in ("sprout", "seedling", "sapling", "germinat")):
            label = "GERMINATION  /  ROOTS AND SHOOTS GROW"
            draw.line((800, 640, 800, 350), fill="#8cbd75", width=18)
            draw.ellipse((650, 350, 800, 420), fill="#72a966")
            draw.ellipse((800, 310, 950, 380), fill="#8cbd75")
            for x in (690, 740, 860, 920):
                draw.line((800, 625, x, 735), fill="#c5aa78", width=6)
        elif any(word in focus for word in ("mature", "large tree", "tall tree")):
            label = "MATURITY  /  A TREE PRODUCES NEW SEEDS"
            tree(800, 640, 380)
        elif any(word in focus for word in ("seed", "acorn", "cone")):
            label = "SEED  /  THE BEGINNING OF NEW LIFE"
            draw.ellipse((710, 455, 890, 635), fill="#bc9965", outline="#e3c99a", width=4)
            draw.arc((710, 455, 890, 635), 190, 350, fill="#79583f", width=25)
        else:
            label = "GROWTH  /  THE TREE LIFE CYCLE"
            tree(800, 640, 380)
        draw.text((100, 205), label, font=get_font(28, True), fill="#f6c65a")
    elif any(word in subject for word in ("solar", "sunlight", "photovoltaic", "renewable")):
        sun_x = 1200 if index % 2 else 400
        draw.ellipse((sun_x - 105, 80, sun_x + 105, 290), fill="#f6c65a")
        for angle in range(0, 360, 30):
            rad = math.radians(angle)
            draw.line((sun_x + 125 * math.cos(rad), 185 + 125 * math.sin(rad),
                       sun_x + 165 * math.cos(rad), 185 + 165 * math.sin(rad)), fill="#f6c65a", width=7)
        for row in range(3):
            for col in range(7):
                x, y = 275 + col * 145 + row * 35, 340 + row * 85
                draw.polygon(((x, y), (x+130, y), (x+155, y+72), (x+25, y+72)),
                             fill="#235c85", outline="#7ab4d7", width=3)
                draw.line((x+65, y+2, x+90, y+70), fill="#568daf", width=2)
    else:
        for i, keyword in enumerate(scene.keywords):
            x = 800 + (i - (len(scene.keywords)-1)/2) * 440
            y = 410
            draw.rounded_rectangle((x-195, y-80, x+195, y+80), radius=24,
                                   fill="#254d6a", outline="#70b6d0", width=3)
            if i:
                draw.line((x-245, y, x-195, y), fill="#f6c65a", width=5)
            # Topic concepts replace arbitrary numbered placeholders.
            words = keyword.split()
            midpoint = max(1, len(words)//2)
            lines = [" ".join(words[:midpoint]), " ".join(words[midpoint:])] if len(keyword) > 18 else [keyword]
            for line_no, line in enumerate(lines):
                draw.text((x, y-22+line_no*34), line[:24], anchor="mt", font=get_font(26, True), fill="white")
    draw.text((100, 770), "LOCAL ILLUSTRATION  /  " + scene.keywords[0].upper(),
              font=get_font(22, True), fill="#89b3cc")
    image.save(destination)


def fetch_visual(scene: Scene, folder: Path, index: int, user_agent: str,
                 used_urls: set[str], api_key: str = "") -> VisualAsset:
    destination = folder / f"scene_{index:02d}.jpg"
    if user_agent:
        candidates: list[VisualAsset] = []
        seen = set(used_urls)
        for query in scene.keywords[:2]:
            try:
                for asset in search_commons(query, user_agent):
                    if asset.download_url in seen:
                        continue
                    seen.add(asset.download_url)
                    candidates.append(asset)
            except (MediaError, KeyError, TypeError) as exc:
                LOG.warning("Commons media unavailable for '%s': %s", query, exc)
        candidates = candidates[:12]
        try:
            selected = rank_image_candidates(scene, [
                {"title": asset.title, "description": asset.description} for asset in candidates
            ], api_key)
            for candidate_id in selected:
                asset = candidates[candidate_id]
                try:
                    download_image(asset, destination, user_agent)
                    used_urls.add(asset.download_url)
                    asset.selection_method = "deepseek-metadata-review" if api_key else "strict-primary-keywords"
                    LOG.info("Scene %d context-matched photograph: %s (%s)", index, asset.title, asset.license)
                    return asset
                except (MediaError, ValueError) as exc:
                    LOG.warning("Skipping unusable Commons image: %s", exc)
        except StoryboardError as exc:
            LOG.warning("%s; using a scene illustration", exc)
    destination = folder / f"scene_{index:02d}_fallback.png"
    create_fallback(scene, destination, index)
    LOG.warning("Scene %d uses a locally generated Pillow fallback illustration", index)
    return VisualAsset(path=destination, source="pillow-fallback", title=scene.caption,
                       author="Sceneweave video generator", license="Original procedural illustration")


def write_attributions(assets: list[VisualAsset], folder: Path) -> None:
    (folder / "attributions.json").write_text(
        json.dumps([asset.metadata() for asset in assets], indent=2, ensure_ascii=False), encoding="utf-8")
    lines = ["VISUAL ATTRIBUTIONS", "Photographs retrieved from https://commons.wikimedia.org/", "",
             "Keep this file with the exported video when redistributing it.",
             "Modifications: resizing, cropping, pan/zoom motion, title and caption overlays.", ""]
    for index, asset in enumerate(assets, 1):
        lines += [f"Scene {index}: {asset.title}", f"Author: {asset.author}",
                  f"License: {asset.license}", f"License URL: {asset.license_url or 'Not applicable'}",
                  f"Source page: {asset.source_url or 'Generated locally with Pillow'}",
                  f"Image URL: {asset.download_url or 'Not applicable'}",
                  f"Original credit: {asset.credit or 'See author above'}", ""]
    (folder / "ATTRIBUTIONS.txt").write_text("\n".join(lines), encoding="utf-8")


async def synthesize_narration(text: str, voice: str, destination: Path) -> float:
    last_error = ""
    text_path = destination.with_suffix(".txt")
    text_path.write_text(text, encoding="utf-8")
    for attempt in range(2):
        process: asyncio.subprocess.Process | None = None
        try:
            # Isolation makes the timeout apply even when the system DNS resolver is stuck.
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "edge_tts", "--file", str(text_path.resolve()),
                "--voice", voice, "--write-media", str(destination.resolve()),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={key: value for key, value in os.environ.items() if key != "DEEPSEEK_API_KEY"},
            )
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=EDGE_TTS_TIMEOUT)
            if process.returncode:
                message = stderr.decode("utf-8", errors="replace").strip().splitlines()
                last_error = message[-1][:1200] if message else f"Edge TTS exited with code {process.returncode}"
            else:
                return audio_duration(destination)
        except asyncio.TimeoutError:
            last_error = f"TimeoutError: Microsoft's speech service did not respond within {EDGE_TTS_TIMEOUT:g} seconds"
        except (OSError, ValueError, RenderError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.communicate()
        destination.unlink(missing_ok=True)
        LOG.warning("Edge TTS attempt %d/2 failed: %s", attempt + 1, last_error)
        if attempt == 0:
            await asyncio.sleep(1)
    raise MediaError(f"Edge TTS narration failed after 2 attempts: {last_error}. "
                     "Internet access to Microsoft's speech service is required; no silent audio was substituted.")
