"""Images, video and audio on a page, and what the first bytes of a media file reveal.

GPS positions in photos are never returned, only the fact that they exist (`has_gps`).
"""

from __future__ import annotations

import io
import re
import struct
import warnings
from typing import Any
from urllib.parse import unquote, urlsplit

from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.extraction.dom import prepare
from omniscrape.extraction.facts import best_of_srcset
from omniscrape.extraction.schema_match import name_of
from omniscrape.extraction.structured import read_json_ld
from omniscrape.extraction.text import absolute_url, clean, clean_block

MAX_MEDIA = 2000
AUDIO_EXTENSIONS = frozenset(["mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac", "wma"])
VIDEO_EXTENSIONS = frozenset(["mp4", "m4v", "webm", "mov", "avi", "mkv", "ogv", "m3u8", "mpd"])
IMAGE_EXTENSIONS = frozenset(
    ["jpg", "jpeg", "png", "gif", "webp", "avif", "svg", "bmp", "tif", "tiff", "ico", "heic"]
)
_TRACKER = re.compile(
    r"pixel|beacon|/track|1x1|spacer|blank\.gif|doubleclick|facebook\.com/tr|google-analytics|/stats/|counter",
    re.I,
)
_PLACEHOLDER = re.compile(
    r"^data:|(?:placeholder|lazy|loading|blank|spacer|transparent)[\w-]{0,20}\.(?:gif|png|svg|webp)", re.I
)
_EMBEDS = (
    (re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?v=)|youtu\.be/)([\w-]{6,20})"), "youtube", "https://www.youtube.com/watch?v={}"),
    (re.compile(r"player\.vimeo\.com/video/(\d{4,15})"), "vimeo", "https://vimeo.com/{}"),
    (re.compile(r"dailymotion\.com/embed/video/(\w{4,20})"), "dailymotion", "https://www.dailymotion.com/video/{}"),
    (re.compile(r"fast\.wistia\.(?:net|com)/embed/iframe/(\w{6,20})"), "wistia", "https://fast.wistia.net/embed/iframe/{}"),
)  # fmt: skip
_LAZY = (
    "data-src",
    "data-original",
    "data-lazy-src",
    "data-lazy",
    "data-image",
    "data-full",
    "data-zoom-image",
)


def filename_of(url: str) -> str:
    return clean(unquote(urlsplit(url).path.rsplit("/", 1)[-1]), 200)


def extension_of(url: str) -> str:
    name = filename_of(url)
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def extract_media_records(doc: PageDocument, base: str) -> list[RecordDraft]:
    prepare(doc)
    found: dict[tuple[str, str], RecordDraft] = {}
    title = clean(doc.tree.findtext(".//title"), 300) or None

    def add(kind: str, url: str | None, method: str, confidence: float, **data: Any) -> None:
        if not url or len(found) >= MAX_MEDIA:
            return
        data = {key: value for key, value in data.items() if value not in (None, "", [])}
        known = found.get((kind, url))
        if known:
            for key, value in data.items():
                known.data.setdefault(key, value)
            return
        name = filename_of(url) if method != "embed" else ""
        details = {
            "url": url,
            "filename": name or None,
            "format": extension_of(url) or None,
            "page_title": title,
            **data,
        }
        found[(kind, url)] = RecordDraft(
            kind, {k: v for k, v in details.items() if v is not None}, method, confidence, doc.url
        )

    for img in doc.tree.iter("img"):
        _image(img, base, add)
    for video in doc.tree.iter("video", "audio"):
        _player(video, base, add)
    for frame in doc.tree.iter("iframe", "embed"):
        source = clean(frame.get("src") or frame.get("data-src"), 2000)
        for pattern, provider, address in _EMBEDS:
            if match := pattern.search(source):
                add(
                    "video",
                    address.format(match[1]),
                    "embed",
                    0.9,
                    provider=provider,
                    embed_url=absolute_url(source, base),
                    title=clean(frame.get("title"), 300),
                    width=_int(frame.get("width")),
                    height=_int(frame.get("height")),
                )
        if "soundcloud.com/player" in source or "open.spotify.com/embed" in source:
            add(
                "audio",
                absolute_url(source, base),
                "embed",
                0.85,
                provider="soundcloud" if "soundcloud" in source else "spotify",
                title=clean(frame.get("title"), 300),
            )
    for link in doc.tree.iter("a"):
        address = absolute_url(link.get("href"), base)
        extension = extension_of(address) if address else ""
        if extension in AUDIO_EXTENSIONS or extension in VIDEO_EXTENSIONS:
            add(
                "audio" if extension in AUDIO_EXTENSIONS else "video",
                address,
                "link",
                0.85,
                title=clean(link.text_content(), 300),
            )
    _from_metadata(doc, base, add)
    return list(found.values())


def _image(img: Any, base: str, add: Any) -> None:
    source = next(
        (
            value
            for name in _LAZY
            if (value := (img.get(name) or "").strip()) and not _PLACEHOLDER.search(value[:300])
        ),
        "",
    )
    if not source:
        source = (img.get("src") or "").strip()
        if not source or _PLACEHOLDER.search(source[:300]):
            source = best_of_srcset(img.get("srcset") or img.get("data-srcset") or "") or ""
    if not source and (picture := next(img.iterancestors("picture"), None)) is not None:
        source = next(
            (best_of_srcset(s.get("srcset") or "") for s in picture.iter("source") if s.get("srcset")), ""
        )
    url = absolute_url(source, base)
    width, height = _int(img.get("width")), _int(img.get("height"))
    if (
        not url
        or _TRACKER.search(url)
        or (width is not None and height is not None and max(width, height) <= 2)
    ):
        return
    figure = next((up for up in img.iterancestors("figure")), None)
    caption = figure.find(".//figcaption") if figure is not None else None
    link = next((up for up in img.iterancestors("a")), None)
    target = absolute_url(link.get("href"), base) if link is not None else None
    small = max(width or 0, height or 0)
    add(
        "image", url, "html", 0.6 if 0 < small <= 32 else 0.95,
        alt=clean(img.get("alt"), 1000), title=clean(img.get("title"), 500), caption=clean_block(caption.text_content(), 2000) if caption is not None else None,
        width=width, height=height, link=target if target and target != url else None, loading="lazy" if img.get("loading") == "lazy" else None,
    )  # fmt: skip


def _player(player: Any, base: str, add: Any) -> None:
    kind = player.tag
    sources = []
    for source in [player, *player.iter("source")]:  # libxml2 nests <source> elements inside each other
        if address := absolute_url(source.get("src") or source.get("data-src"), base):
            sources.append(
                {"url": address, **({"type": clean(source.get("type"), 100)} if source.get("type") else {})}
            )
    if not sources:
        return
    captions = [
        {
            "url": address,
            "kind": clean(track.get("kind"), 40) or "subtitles",
            "language": clean(track.get("srclang"), 20) or None,
            "label": clean(track.get("label"), 100) or None,
        }
        for track in player.iter("track")
        if (address := absolute_url(track.get("src"), base))
        and (track.get("kind") or "subtitles") in ("subtitles", "captions", "descriptions", "chapters")
    ]
    figure = next((up for up in player.iterancestors("figure")), None)
    caption = figure.find(".//figcaption") if figure is not None else None
    add(
        kind, sources[0]["url"], "html", 0.95, title=clean(player.get("title") or player.get("aria-label"), 300), poster=absolute_url(player.get("poster"), base),
        width=_int(player.get("width")), height=_int(player.get("height")), sources=sources if len(sources) > 1 else None, mime_type=sources[0].get("type"),
        captions=captions, caption=clean_block(caption.text_content(), 2000) if caption is not None else None,
    )  # fmt: skip


def _from_metadata(doc: PageDocument, base: str, add: Any) -> None:
    metas: dict[str, str] = {}
    for node in doc.tree.iter("meta"):
        name = (node.get("property") or node.get("name") or "").lower()
        if name.startswith(("og:", "twitter:")) and node.get("content"):
            metas.setdefault(name, clean(node.get("content"), 2000))
    if url := absolute_url(
        metas.get("og:image:secure_url") or metas.get("og:image") or metas.get("twitter:image"), base
    ):
        add(
            "image",
            url,
            "opengraph",
            0.9,
            alt=metas.get("og:image:alt"),
            width=_int(metas.get("og:image:width")),
            height=_int(metas.get("og:image:height")),
            role="page_preview",
        )
    for kind in ("video", "audio"):
        source = metas.get(f"og:{kind}:secure_url") or metas.get(f"og:{kind}:url") or metas.get(f"og:{kind}")
        if source and not any(pattern.search(source) for pattern, _, _ in _EMBEDS):
            add(
                kind,
                absolute_url(source, base),
                "opengraph",
                0.85,
                title=metas.get("og:title"),
                width=_int(metas.get("og:video:width")),
                height=_int(metas.get("og:video:height")),
            )
    for item in read_json_ld(doc):
        kind = {
            "videoobject": "video",
            "audioobject": "audio",
            "imageobject": "image",
            "podcastepisode": "audio",
        }.get(item.type.lower())
        if not kind:
            continue
        data = item.data
        media = data.get("associatedMedia")
        source = (
            data.get("contentUrl")
            or (media.get("contentUrl") if isinstance(media, dict) else None)
            or data.get("embedUrl")
            or (data.get("url") if kind != "image" else None)
        )
        poster = data.get("thumbnailUrl")
        add(
            kind, absolute_url(source, base), "json_ld", 0.95, title=clean(name_of(data.get("name")), 300), description=clean(name_of(data.get("description")), 2000), duration_seconds=iso_duration(data.get("duration")),
            uploaded=clean(data.get("uploadDate") or data.get("datePublished"), 40), poster=absolute_url(poster[0] if isinstance(poster, list) and poster else poster, base), transcript=clean_block(data.get("transcript"), 100_000) or None,
            caption=clean(name_of(data.get("caption")), 1000), author=clean(name_of(data.get("author") or data.get("creator")), 200), license=clean(name_of(data.get("license")), 300),
        )  # fmt: skip


def iso_duration(value: Any) -> float | None:
    """ "PT1H2M3S" as seconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.fullmatch(
        r"P(?:(\d{1,4})D)?T?(?:(\d{1,5})H)?(?:(\d{1,6})M)?(?:(\d{1,7})(?:\.\d{1,6})?S)?", clean(value, 60)
    )
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return float(days * 86400 + hours * 3600 + minutes * 60 + seconds)


def _int(value: Any) -> int | None:
    match = re.match(r"\s*(\d{1,6})(?:\.\d+)?\s*(?:px)?\s*$", str(value or ""))
    return int(match[1]) if match else None


# --------------------------------------------------------------------------- probing files

_EXIF_TAGS = {
    271: "camera_make",
    272: "camera_model",
    305: "software",
    306: "modified",
    315: "artist",
    270: "description",
    33432: "copyright",
    36867: "taken_at",
    34855: "iso",
    33437: "f_number",
    37386: "focal_length",
    42036: "lens",
}


def probe_media(url: str, content_type: str, head: bytes, total_size: int | None) -> dict[str, Any]:
    """Format, dimensions, duration and tags from the first bytes. Empty details mean the bytes didn't tell."""
    out: dict[str, Any] = {
        "filename": filename_of(url) or None,
        "mime_type": content_type.split(";")[0].strip().lower() or None,
        "size_bytes": total_size,
    }
    probes = (_probe_image, _probe_svg, _probe_mp4, _probe_audio)
    for probe in probes:
        try:
            found = probe(url, head, total_size)
        except Exception:  # damaged or hostile files; the next probe may still know
            continue
        if found:
            out.update({key: value for key, value in found.items() if value not in (None, "")})
            break
    return {key: value for key, value in out.items() if value is not None}


def _probe_image(url: str, head: bytes, total: int | None) -> dict[str, Any] | None:
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            with Image.open(io.BytesIO(head)) as image:  # reads the header only, never the pixels
                out: dict[str, Any] = {
                    "format": (image.format or "").lower(),
                    "width": image.width,
                    "height": image.height,
                    "mode": image.mode,
                }
                if getattr(image, "is_animated", False) is True:
                    out["animated"] = True
                exif = image.getexif()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return None
        if exif:
            tags = dict(exif) | dict(exif.get_ifd(0x8769))
            for number, name in _EXIF_TAGS.items():
                if (value := tags.get(number)) not in (None, "", b""):
                    out[name] = (
                        round(float(value), 2)
                        if name in ("f_number", "focal_length")
                        else clean(value.decode("latin-1") if isinstance(value, bytes) else value, 300)
                    )
            for name in ("taken_at", "modified"):
                if match := re.match(r"(\d{4}):(\d{2}):(\d{2}) (\d{2}:\d{2}:\d{2})", str(out.get(name, ""))):
                    out[name] = f"{match[1]}-{match[2]}-{match[3]}T{match[4]}"
            if exif.get_ifd(0x8825):
                out["has_gps"] = True
    return out


def _probe_svg(url: str, head: bytes, total: int | None) -> dict[str, Any] | None:
    text = head[:4000].decode("utf-8", "replace")
    match = re.search(r"<svg\b([^>]{0,2000})", text)
    if not match:
        return None
    size = {
        name: _int(found[1])
        if (found := re.search(rf"\b{name}\s*=\s*[\"']([\d.]{{1,10}})(?:px)?[\"']", match[1]))
        else None
        for name in ("width", "height")
    }
    if None in size.values() and (
        box := re.search(
            r"viewBox\s*=\s*[\"'][\d.-]{1,10}[ ,]+[\d.-]{1,10}[ ,]+([\d.]{1,10})[ ,]+([\d.]{1,10})", match[1]
        )
    ):
        size = {"width": round(float(box[1])), "height": round(float(box[2]))}
    return {"format": "svg", **size}


def _probe_mp4(url: str, head: bytes, total: int | None) -> dict[str, Any] | None:
    """Walk the boxes of an MP4 or MOV file for duration and frame size."""
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return {"format": "webm" if b"webm" in head[:64] else "mkv"}
    if head[4:8] != b"ftyp":
        return None
    out: dict[str, Any] = {
        "format": "m4a" if head[8:11] == b"M4A" else "mov" if head[8:10] == b"qt" else "mp4"
    }
    queue = [(0, len(head))]
    for start, end in queue:
        position = start
        while position + 8 <= end and len(queue) < 200:
            size, kind = struct.unpack(">I4s", head[position : position + 8])
            header = 8
            if size == 1 and position + 16 <= end:
                size, header = struct.unpack(">Q", head[position + 8 : position + 16])[0], 16
            if size < header:
                break
            body = position + header
            if kind in (b"moov", b"trak"):
                queue.append((body, min(position + size, end)))
            elif kind == b"mvhd" and body + 32 <= len(head):
                long = head[body] == 1
                scale, length = struct.unpack(
                    ">IQ" if long else ">II", head[body + (20 if long else 12) : body + (32 if long else 20)]
                )
                if scale:
                    out["duration_seconds"] = round(length / scale, 2)
            elif kind == b"tkhd":
                at = body + (88 if head[body : body + 1] == b"\x01" else 76)
                if at + 8 <= len(head):
                    width, height = (value >> 16 for value in struct.unpack(">II", head[at : at + 8]))
                    if width and height:
                        out.update(width=width, height=height)
            position += size
    return out


def _probe_audio(url: str, head: bytes, total: int | None) -> dict[str, Any] | None:
    import mutagen

    audio = mutagen.File(io.BytesIO(head), easy=True)
    if audio is None:
        return None
    info = audio.info
    out: dict[str, Any] = {
        "format": type(audio).__name__.lower().replace("easy", "").replace("wave", "wav"),
        "bitrate": getattr(info, "bitrate", None) or None,
        "sample_rate": getattr(info, "sample_rate", None),
        "channels": getattr(info, "channels", None),
    }
    length = getattr(info, "length", None)
    if total and total > len(head) and out["bitrate"] and out["format"] == "mp3":
        length = (
            total * 8 / out["bitrate"]
        )  # only the start of the file was read, so estimate from its full size
        out["duration_estimated"] = True
    if length:
        out["duration_seconds"] = round(float(length), 2)
    for name in ("title", "artist", "album", "date", "genre", "tracknumber", "composer", "copyright"):
        value = (audio.tags or {}).get(name) if audio.tags is not None else None
        if value:
            out[name] = clean(value[0] if isinstance(value, list) else value, 300)
    return out


# --------------------------------------------------------------------------- captions

_CUE = re.compile(
    r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
)
_CUE_TAG = re.compile(r"</?[a-zA-Z][^<>]{0,200}>|<\d[\d:.]{1,20}>|\{\\[^{}]{0,80}\}")


def read_captions(text: str) -> dict[str, Any]:
    """Plain transcript of a VTT or SRT file. Rolling captions repeat lines; each is kept once."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")[:5_000_000]
    lines: list[str] = []
    count = 0
    duration = 0.0
    inside = False
    for raw in text.split("\n"):
        if match := _CUE.search(raw[:200]):
            count += 1
            hours, minutes, seconds, millis = (int(part or 0) for part in match.groups()[4:])
            duration = max(duration, hours * 3600 + minutes * 60 + seconds + millis / 1000)
            inside = True
            continue
        if not raw.strip():
            inside = False
            continue
        if not inside:
            continue  # WEBVTT header, NOTE and STYLE blocks, cue numbers
        line = clean(_unescape(_CUE_TAG.sub("", raw)), 2000)
        if line and line not in lines[-2:]:
            lines.append(line)
    return {
        "transcript": clean_block("\n".join(lines), 200_000),
        "cue_count": count,
        "duration_seconds": round(duration, 3),
    }


def _unescape(text: str) -> str:
    import html

    return html.unescape(text) if "&" in text else text
