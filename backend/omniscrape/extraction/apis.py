"""Records and pagination from JSON, XML, RSS, Atom and OpenAPI responses, and the endpoints a page uses itself.

With a schema, only items that fit it become records; the payload's kind, total and next_urls are filled either way.
Without one, items become `api_item` records with nested objects kept, feed entries become `feed_item` records.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from omniscrape.contracts import PageDocument, RecordDraft, SchemaSpec
from omniscrape.enums import ErrorClass
from omniscrape.errors import ExtractionError
from omniscrape.extraction import values
from omniscrape.extraction.dom import prepare
from omniscrape.extraction.json_records import RecordArray, best_mapped, find_arrays, unwrap
from omniscrape.extraction.links import base_url
from omniscrape.extraction.schema_match import (
    Found,
    SchemaProfile,
    compile_schema,
    html_to_text,
    strong_fields,
    tidy,
)
from omniscrape.extraction.structured import loads
from omniscrape.extraction.text import absolute_url, clean, scrub, tokens, unique
from omniscrape.extraction.vocab import family_of
from omniscrape.net.urls import registrable_domain

MAX_BODY = 60_000_000
MAX_RECORDS = 20_000
MAX_PAGE = 10_000
MAX_ENDPOINTS = 60

Kind = Literal["json", "xml", "feed", "openapi"]


@dataclass
class ApiPayload:
    kind: Kind
    records: list[RecordDraft] = field(default_factory=list)
    next_urls: list[str] = field(default_factory=list)
    item_urls: list[str] = field(default_factory=list)  # pages that the entries of a feed lead to
    versions_only: bool = False  # a feed of one item's releases, each titled by its number
    total: int | None = None
    record_path: str = ""  # where in the payload the records were
    auth_urls: list[str] = field(default_factory=list)  # OpenAPI endpoints that need a credential


def parse_api(
    url: str,
    content_type: str,
    body: bytes,
    schema: SchemaSpec | None,
    headers: Mapping[str, str] | None = None,
) -> ApiPayload:
    """Read one API response. `headers` (lower-case keys) is optional and used for Link and total-count headers."""
    if len(body) > MAX_BODY:
        raise ExtractionError("The response is too large to parse", ErrorClass.TOO_LARGE, url=url)
    start = body[:2000].lstrip(b"\xef\xbb\xbf \t\r\n")
    media_type = content_type.split(";")[0].strip().lower()
    profile = compile_schema(schema) if schema else None
    if not start:
        raise ExtractionError("The response is empty", ErrorClass.NO_DATA, url=url)
    if start[:1] == b"<":
        if re.match(rb"(?i)<!doctype html|<html[\s>]", start):
            raise ExtractionError(
                "The endpoint returned an HTML page, not data", ErrorClass.UNSUPPORTED_CONTENT, url=url
            )
        payload = _parse_xml(url, body, profile)
    else:
        payload = _parse_json(url, body, media_type, profile)
    if headers:
        _use_headers(payload, url, headers)
    payload.next_urls = [link for link in unique(payload.next_urls) if link != url]
    for record in payload.records:
        record.source_url = url
    return payload


# --------------------------------------------------------------------------- JSON


def _parse_json(url: str, body: bytes, media_type: str, profile: SchemaProfile | None) -> ApiPayload:
    text = body.decode("utf-8-sig", "replace")
    if match := re.match(r"\s*(?:/\*\*/)?\s*[\w.$]{1,80}\(\s*(?=[\[{])", text):  # JSONP
        text = text[match.end() :].rstrip().rstrip(";").removesuffix(")")
    text = re.sub(r"^\)\]\}',?\s*", "", text)  # anti-hijacking prefix
    data = loads(text)
    if data is None:
        lines = [
            value
            for line in text.split("\n")[:MAX_RECORDS]
            if line.strip() and (value := loads(line)) is not None
        ]
        if len(lines) < 2:  # not newline-delimited JSON either
            raise ExtractionError("The response is not valid JSON", ErrorClass.PARSE_ERROR, url=url)
        data = lines
    if (
        isinstance(data, dict)
        and isinstance(data.get("paths"), dict)
        and ("openapi" in data or "swagger" in data)
    ):
        return _parse_openapi(url, data)
    if isinstance(data, dict) and str(data.get("version", "")).startswith("https://jsonfeed.org/"):
        return _json_feed(url, data, profile)
    payload = ApiPayload("json")
    data = _with_names(url, data)
    arrays = find_arrays(data)
    main = _main_array(arrays)
    if profile:
        mapped = best_mapped(arrays, profile, url, limit=MAX_RECORDS)
        if mapped:
            main = mapped[0]
            payload.records = [
                _mapped(profile, item, found, confidence, url, "api_json")
                for item, found, confidence in mapped[1]
            ]
        elif isinstance(data, dict):
            single = best_mapped([RecordArray("$", [unwrap(_single(data))], 1.0)], profile, url)
            payload.records = (
                [
                    _mapped(profile, item, found, confidence, url, "api_json", is_detail=True)
                    for item, found, confidence in single[1]
                ]
                if single
                else []
            )
    elif main:
        payload.records = [
            RecordDraft("api_item", scrub(item), "api_json", 0.9) for item in main.items[:MAX_RECORDS] if item
        ]
    elif isinstance(data, dict) and len(data) >= 2 and not _is_error(data):
        payload.records = [RecordDraft("api_item", scrub(_single(data)), "api_json", 0.8, is_detail=True)]
    payload.record_path = main.path if main else ""
    count = len(main.items) if main else len(payload.records)
    payload.total = _total(data, main, count)
    # The length of a bare list says nothing about how many more pages there are.
    payload.next_urls = _next_urls(url, data, main, count, None if isinstance(data, list) else payload.total)
    return payload


# Price candles come as bare lists, and only the documentation says what stands where. Times are in milliseconds or seconds.
_CANDLES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(r"//[\w.-]*binance[\w.]*/api/v\d/klines"),
        ("open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "unused"),
    ),
    (re.compile(r"//api\.exchange\.coinbase\.com/products/[^/]+/candles"), ("time", "low", "high", "open", "close", "volume")),
    (re.compile(r"//api\.coingecko\.com/api/v\d/coins/[^/]+/ohlc"), ("time", "open", "high", "low", "close")),
)  # fmt: skip


def _with_names(url: str, data: Any) -> Any:
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        return data
    names = next((names for pattern, names in _CANDLES if pattern.search(url)), None)
    if not names or len(data[0]) != len(names):
        return data
    rows = []
    for values_ in data:
        row = dict(zip(names, values_, strict=False))
        row.pop("unused", None)
        for name in ("open_time", "close_time", "time"):
            if isinstance(row.get(name), (int, float)):
                seconds = row[name] / 1000 if row[name] > 1e11 else row[name]
                row[name] = datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")
        rows.append(row)
    return rows


def _main_array(arrays: list[RecordArray]) -> RecordArray | None:
    return arrays[0] if arrays and arrays[0].score >= 2 else None


def _single(data: dict[str, Any]) -> dict[str, Any]:
    """{"data": {...}} holds one record; the envelope around it does not matter."""
    for key in ("data", "result", "item", "record", "job", "product", "response"):
        inner = data.get(key)
        if isinstance(inner, dict) and len(inner) >= 2:
            return unwrap(inner)
    return data


def _is_error(data: Mapping[str, Any]) -> bool:
    return bool({"error", "errors"} & {str(key).lower() for key in data}) and len(data) <= 5


def _mapped(
    profile: SchemaProfile,
    item: Mapping[str, Any],
    found: Mapping[str, Any],
    confidence: float,
    base: str,
    method: str,
    *,
    is_detail: bool = False,
) -> RecordDraft:
    data = {fp.name: tidy(found[fp.name].value) for fp in profile.fields if fp.name in found}
    link = next(
        (
            address
            for key in (
                "url",
                "html_url",
                "web_url",
                "link",
                "href",
                "permalink",
                "absolute_url",
                "canonical_url",
                "webUrl",
                "detail_url",
            )
            if isinstance(item.get(key), str) and (address := absolute_url(item[key], base))
        ),
        None,
    )
    url_field = profile.by_concept.get("url")
    if link and not (url_field and data.get(url_field.name) == link):
        data["_url"] = link
    return RecordDraft(profile.spec.entity, data, method, confidence, is_detail=is_detail)


# --------------------------------------------------------------------------- pagination

_NEXT_KEYS = frozenset(
    ["next", "nexturl", "nextpageurl", "nextlink", "nextpagelink", "nextpage", "nexthref", "odatanextlink"]
)
_CURSOR_KEYS = {
    "nextcursor": "cursor", "cursornext": "cursor", "nextpagetoken": "pageToken", "nexttoken": "nextToken", "endcursor": "after", "continuationtoken": "continuationToken", "continuation": "continuation",
    "scrollid": "scroll_id", "nextpagecursor": "cursor", "after": "after", "cursor": "cursor", "bookmark": "bookmark", "nextoffset": "offset", "nextkey": "key",
}  # fmt: skip
_CURSOR_PARAMS = frozenset(
    [
        "cursor",
        "after",
        "page_token",
        "pagetoken",
        "nexttoken",
        "next_token",
        "starting_after",
        "continuation",
        "continuationtoken",
        "next_cursor",
        "bookmark",
        "scroll_id",
        "start_cursor",
        "token",
        "since_id",
        "max_id",
    ]
)
_MORE_KEYS = frozenset(
    ["hasmore", "hasnext", "hasnextpage", "more", "morepages", "hasmorepages", "hasmoreitems"]
)
_LAST_KEYS = frozenset(["last", "lastpage", "islast", "islastpage", "isfinal", "end"])
_TOTAL_KEYS = (
    "totalcount",
    "totalresults",
    "totalitems",
    "totalrecords",
    "totalhits",
    "totalelements",
    "numfound",
    "recordstotal",
    "total",
    "count",
    "found",
    "hits",
    "resultcount",
)
_PAGES_KEYS = (
    "totalpages",
    "pagecount",
    "pages",
    "lastpage",
    "numpages",
    "pagetotal",
    "totalpage",
    "maxpage",
    "nbpages",
)
_PAGE_KEYS = ("page", "currentpage", "pagenumber", "pageno", "pagenum", "pageindex")
_SIZE_KEYS = ("perpage", "pagesize", "limit", "itemsperpage", "size", "hitsperpage", "pagelimit")
_PAGE_PARAMS = frozenset(
    ["page", "p", "pageno", "pagenumber", "page_number", "pagenum", "currentpage", "paged", "pg"]
)
_OFFSET_PARAMS = frozenset(["offset", "start", "skip", "from", "startindex", "start_index"])
_SIZE_PARAMS = frozenset(
    [
        "limit",
        "per_page",
        "perpage",
        "page_size",
        "pagesize",
        "size",
        "count",
        "rows",
        "take",
        "num",
        "max_results",
        "maxresults",
        "top",
    ]
)


def _plain_key(key: Any) -> str:
    return re.sub(r"[^a-z]", "", str(key).lower())


def _page_info(data: Any, main: RecordArray | None) -> dict[str, Any]:
    """Pagination values near the records: the top level, the list's own object, and "meta" or "pagination" objects in them."""
    info: dict[str, Any] = {}
    holders = [holder for holder in (data, main.holder if main else None) if isinstance(holder, Mapping)]
    queue: list[tuple[Mapping[str, Any], int]] = [(holder, 0) for holder in holders]
    for number, (holder, depth) in enumerate(queue):
        if number >= 60:
            break
        for key, value in list(holder.items())[:200]:
            name = _plain_key(key)
            if isinstance(value, Mapping):
                if name in _NEXT_KEYS and isinstance(value.get("href") or value.get("url"), str):
                    info.setdefault("next", value.get("href") or value.get("url"))
                elif depth < 2 and re.search(
                    r"meta|pag(?:e|ing|ination)|links|cursor|response|data|info|result|hits|envelope|total",
                    name,
                ):
                    queue.append((value, depth + 1))
                    if name in ("total", "totalcount") and isinstance(value.get("value"), int):
                        info.setdefault("total", value["value"])
            elif isinstance(value, list):
                if name == "links":
                    for link in value[:20]:
                        if isinstance(link, Mapping) and str(link.get("rel", "")).lower() == "next":
                            info.setdefault("next", link.get("href") or link.get("url") or link.get("uri"))
            elif value is not None:
                info.setdefault(name, value)
    return info


def _whole(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < 1 << 53 else None
    return int(value) if isinstance(value, str) and re.fullmatch(r"\d{1,15}", value) else None


def _first_whole(info: Mapping[str, Any], names: tuple[str, ...]) -> int | None:
    return next((number for name in names if (number := _whole(info.get(name))) is not None), None)


def _total(data: Any, main: RecordArray | None, count: int) -> int | None:
    total = _first_whole(_page_info(data, main), _TOTAL_KEYS)
    if total is None:
        return count if isinstance(data, list) else None
    return total if total >= count else None  # "count" often means "on this page"


# Hosts that take the cursor back under the name they sent it with. Most call the parameter "cursor".
_CURSOR_PARAM_OF_HOST = {"api.stlouisfed.org": "next_cursor"}


def _next_urls(url: str, data: Any, main: RecordArray | None, count: int, total: int | None) -> list[str]:
    """The following page, or nothing. A result always moves forward, so a server that repeats itself can't cause a loop."""
    if count == 0:
        return []
    info = _page_info(data, main)
    more = next((bool(info[name]) for name in _MORE_KEYS if isinstance(info.get(name), (bool, int))), None)
    if more is None and any(info.get(name) is True for name in _LAST_KEYS):
        more = False
    if more is False:
        return []
    params = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    given = {key.lower(): (key, value) for key, value in params}
    for name in _NEXT_KEYS:
        value = info.get(name)
        if isinstance(value, str) and re.match(
            r"[&?][\w%.\[\]-]{1,80}=", value
        ):  # only the parameters that change
            link = _with(url, dict(parse_qsl(value.lstrip("&?"), keep_blank_values=True)))
            return [link] if _moves_on(url, link) else []
        if isinstance(value, str) and re.match(r"https?://|/|\?|[\w-]+[/?]", value):
            link = absolute_url(value, url)
            return [link] if link and _moves_on(url, link) else []
    cursor_names = [
        name
        for name in _CURSOR_KEYS
        if info.get(name) not in (None, "", False) and not isinstance(info.get(name), bool)
    ]
    for name in cursor_names:
        value = str(info[name])
        usual = _CURSOR_PARAM_OF_HOST.get(urlsplit(url).hostname or "", _CURSOR_KEYS[name])
        param = next((given[key][0] for key in given if key in _CURSOR_PARAMS), usual)
        current = given.get(param.lower(), ("", ""))[1]
        if name in ("cursor", "after") and (
            value == current or (more is None and param.lower() not in given)
        ):
            continue  # the server echoes the cursor it was given
        if len(value) <= 2000 and value != current:
            return [_with(url, {param: value})]
    if (
        isinstance(info.get("next"), str)
        and info["next"]
        and "next" not in cursor_names
        and len(info["next"]) < 500
    ):
        param = next((given[key][0] for key in given if key in _CURSOR_PARAMS), "cursor")
        if given.get(param.lower(), ("", ""))[1] != info["next"]:
            return [_with(url, {param: info["next"]})]
    return _numbered(url, info, given, count, total, more)


def _numbered(
    url: str,
    info: Mapping[str, Any],
    given: Mapping[str, tuple[str, str]],
    count: int,
    total: int | None,
    more: bool | None,
) -> list[str]:
    size = (
        next((number for key in given if key in _SIZE_PARAMS and (number := _whole(given[key][1]))), None)
        or _first_whole(info, _SIZE_KEYS)
        or count
    )
    pages = _first_whole(info, _PAGES_KEYS)
    offset_key = next((key for key in given if key in _OFFSET_PARAMS), None)
    page_key = next((key for key in given if key in _PAGE_PARAMS), None)
    if offset_key or ("offset" in info and not page_key and _first_whole(info, _PAGE_KEYS) is None):
        offset = _whole(given[offset_key][1]) if offset_key else _whole(info.get("offset"))
        if offset is None:
            return []
        following = offset + (count if count < size else size)
        if (total is not None and following < total) or (total is None and (more or count >= size > 1)):
            return [_with(url, {given[offset_key][0] if offset_key else "offset": str(following)})]
        return []
    shown = _first_whole(info, _PAGE_KEYS)
    page = _whole(given[page_key][1]) if page_key else shown
    upcoming = _whole(info.get("nextpage")) or _whole(info.get("next"))
    if page is None and upcoming is None:
        if total is None or total <= count or not more:
            return []
        page = 1
    if upcoming is not None and (page is None or upcoming > page):
        following = upcoming
    else:
        following = (page or 0) + 1
        zero_based = page == 0 or (shown == 0 and page is not None)
        reached = (page or 0) + (1 if zero_based else 0)
        if pages is not None:
            if reached >= pages:
                return []
        elif total is not None:
            if reached * size >= total:
                return []
        elif not more and not (page_key and count >= size > 1 and _asks_for_size(given)):
            return []
    if following > MAX_PAGE:
        return []
    name = (
        given[page_key][0]
        if page_key
        else next(
            (
                str(key)
                for key in ("page", "pageNumber", "page_number", "currentPage")
                if _plain_key(key) in info
            ),
            "page",
        )
    )
    return [_with(url, {"page" if name == "currentPage" else name: str(following)})]


def _asks_for_size(given: Mapping[str, Any]) -> bool:
    return any(key in _SIZE_PARAMS for key in given)


def _moves_on(url: str, following: str) -> bool:
    """A next link has to differ, and must not lead back to an earlier page number."""
    if url == following:
        return False
    before = {key.lower(): value for key, value in parse_qsl(urlsplit(url).query)}
    after = {key.lower(): value for key, value in parse_qsl(urlsplit(following).query)}
    for key in (_PAGE_PARAMS | _OFFSET_PARAMS) & before.keys() & after.keys():
        old, new = _whole(before[key]), _whole(after[key])
        if (
            old is not None
            and new is not None
            and new <= old
            and urlsplit(url).path == urlsplit(following).path
        ):
            return False
    return True


def _with(url: str, changes: Mapping[str, str]) -> str:
    parts = urlsplit(url)
    query = [(key, changes.get(key, value)) for key, value in parse_qsl(parts.query, keep_blank_values=True)]
    query += [(key, value) for key, value in changes.items() if key not in {name for name, _ in query}]
    return urlunsplit(parts._replace(query=urlencode(query, quote_via=quote), fragment=""))


def _use_headers(payload: ApiPayload, url: str, headers: Mapping[str, str]) -> None:
    lowered = {key.lower(): value for key, value in headers.items()}
    for part in re.split(r",\s*(?=<)", lowered.get("link", "")[:8000]):
        match = re.match(r"\s*<([^>]{1,2000})>([^<]{0,500})", part)
        if match and re.search(r"rel\s*=\s*\"?(?:[^\";]{0,60}\s)?next\b", match[2], re.I):
            link = absolute_url(match[1], url)
            if link and _moves_on(url, link):
                payload.next_urls = [link]
    if payload.total is None:
        payload.total = next(
            (
                number
                for name in ("x-total-count", "x-total", "x-wp-total", "total-count")
                if (number := _whole(lowered.get(name, "").strip()))
            ),
            None,
        )
    pages = _whole(lowered.get("x-wp-totalpages", "").strip()) or _whole(
        lowered.get("x-total-pages", "").strip()
    )
    if pages and not payload.next_urls:
        payload.next_urls = _numbered(
            url,
            {"totalpages": pages},
            {
                k.lower(): (k, v)
                for k, v in [
                    *parse_qsl(urlsplit(url).query),
                    *([] if re.search(r"[?&]page=", url) else [("page", "1")]),
                ]
            },
            len(payload.records),
            None,
            None,
        )


# --------------------------------------------------------------------------- XML and feeds


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _parse_xml(url: str, body: bytes, profile: SchemaProfile | None) -> ApiPayload:
    from defusedxml import DefusedXmlException
    from defusedxml.ElementTree import ParseError, fromstring

    try:
        root = fromstring(body.lstrip(), forbid_dtd=False)
    except DefusedXmlException as exc:
        raise ExtractionError(
            "The XML defines entities, which is not allowed", ErrorClass.PARSE_ERROR, url=url
        ) from exc
    except (ParseError, ValueError, LookupError, RecursionError) as exc:
        raise ExtractionError(
            f"The XML is damaged: {clean(exc, 200)}", ErrorClass.PARSE_ERROR, url=url
        ) from exc
    name = _local(root.tag).lower()
    if name in ("rss", "feed", "rdf"):
        return _parse_feed(url, root, profile)
    payload = ApiPayload("xml")
    if name in ("urlset", "sitemapindex"):
        return payload  # a list of the site's pages, which the crawl reads as such. Its lines are not data.
    data = {_local(root.tag): _element(root)}
    arrays = _xml_arrays(root)
    main = arrays[0] if arrays else None
    if profile:
        mapped = best_mapped(arrays, profile, url, limit=MAX_RECORDS)
        if mapped:
            main = mapped[0]
            payload.records = [
                _mapped(profile, item, found, confidence, url, "api_xml")
                for item, found, confidence in mapped[1]
            ]
    elif main:
        payload.records = [
            RecordDraft("api_item", scrub(item), "api_xml", 0.9) for item in main.items[:MAX_RECORDS] if item
        ]
    payload.record_path = main.path if main else ""
    inner = data[_local(root.tag)]
    count = len(main.items) if main else 0
    payload.total = _total(inner, main, count)
    payload.next_urls = _next_urls(url, inner, main, count, payload.total) if isinstance(inner, dict) else []
    return payload


def _element(node: Any, depth: int = 0) -> Any:
    """An element as text, or as a dict of its attributes and children. Repeated children become lists."""
    text = clean(node.text, 20_000)
    if depth > 14 or (len(node) == 0 and not node.attrib):
        return text
    out: dict[str, Any] = {_local(key): clean(value, 2000) for key, value in node.attrib.items()}
    for child in node:
        name = _local(child.tag)
        if not name:
            continue
        value = _element(child, depth + 1)
        if name in out:
            current = out[name]
            if isinstance(current, list):
                current.append(value)
            else:
                out[name] = [current, value]
        else:
            out[name] = value
    if text:
        if not out:
            return text
        out.setdefault("value", text)
    return out


def _xml_arrays(root: Any) -> list[RecordArray]:
    """Groups of repeated sibling elements that have children of their own."""
    found: list[RecordArray] = []
    queue: list[tuple[Any, str, int]] = [(root, _local(root.tag), 0)]
    for node, path, depth in queue:
        if len(queue) > 50_000 or depth > 10:
            break
        groups: dict[str, list[Any]] = {}
        for child in node:
            if name := _local(child.tag):
                groups.setdefault(name, []).append(child)
        for name, members in groups.items():
            rich = [child for child in members if len(child) or len(child.attrib) >= 2]
            if len(rich) >= 2 or (
                len(rich) == 1
                and len(members) == 1
                and _local(node.tag).lower()
                in (f"{name.lower()}s", f"{name.lower()}list", "items", "results")
            ):
                items = [value for child in rich[:MAX_RECORDS] if isinstance(value := _element(child), dict)]
                if items:
                    width = sum(map(len, items[:20])) / len(items[:20])
                    holder = _element_scalars(node)
                    found.append(
                        RecordArray(
                            f"{path}.{name}",
                            items,
                            min(len(items), 50) ** 0.5 * min(width, 14) * 0.9**depth,
                            holder,
                        )
                    )
            if depth < 6:
                queue.extend((child, f"{path}.{name}", depth + 1) for child in members[:3] if len(child))
    found.sort(key=lambda array: -array.score)
    return found


def _element_scalars(node: Any) -> dict[str, Any]:
    out = {_local(key): clean(value, 2000) for key, value in node.attrib.items()}
    out.update(
        {
            _local(child.tag): clean(child.text, 2000)
            for child in node
            if len(child) == 0 and not isinstance(child.tag, type(None))
        }
    )
    return out


def _parse_feed(url: str, root: Any, profile: SchemaProfile | None) -> ApiPayload:
    payload = ApiPayload("feed", record_path="items")
    entries = [node for node in root.iter() if _local(node.tag) in ("item", "entry")][:MAX_RECORDS]
    channel = next((node for node in root if _local(node.tag) == "channel"), root)
    feed_title = next((clean(node.text, 300) for node in channel if _local(node.tag) == "title"), "")
    items = [_feed_entry(entry, url, feed_title) for entry in entries]
    if profile is not None:
        payload.versions_only = _name_versions(items)
        _drop_shared_endings(items, url)
    _feed_records(payload, items, profile, url)
    payload.item_urls = [item["url"] for item in items if item.get("url")]
    for node in [*root, *channel]:
        if (
            _local(node.tag) == "link"
            and node.get("rel") == "next"
            and (link := absolute_url(node.get("href"), url))
            and _moves_on(url, link)
        ):
            payload.next_urls.append(link)
    payload.total = len(items)
    return payload


_VERSION_ONLY = re.compile(r"(?:v(?:ersion)?\s?)?\d+(?:\.\d+)+(?:[-.+]?[a-z]+[\w.+-]*)?", re.I)


def _name_versions(items: list[dict[str, Any]]) -> bool:
    """Release feeds title each entry with its number alone. The name then stands before the number in the address."""
    titled = [item for item in items if item.get("title")]
    if not titled or not all(_VERSION_ONLY.fullmatch(item["title"]) for item in titled):
        return False
    for item in titled:
        number = item.pop("title")
        item.setdefault("version", number)
        parts = [part for part in urlsplit(str(item.get("url") or "")).path.split("/") if part]
        if number in parts[1:]:
            item["title"] = unquote(parts[parts.index(number, 1) - 1])
    return True


_DIVIDERS = frozenset(("-", "–", "—", "|", "·", "•", "::"))


def _drop_shared_endings(items: list[dict[str, Any]], url: str) -> None:
    """Titles like "x added to PyPI", "y added to PyPI": what every one ends with is the site talking, not part of any name.

    Only an ending that names the site or follows a divider goes. Jobs that are all "… in Berlin" keep it.
    """
    titles = [str(item["title"]).split() for item in items if item.get("title")]
    if len(titles) < 3 or len({tuple(words) for words in titles}) < 3:
        return
    shared = 0
    for words in zip(*(reversed(words) for words in titles), strict=False):
        if len(set(words)) > 1:
            break
        shared += 1
    shared = min(shared, min(map(len, titles)) - 1)
    if shared < 1:
        return
    ending = titles[0][-shared:]
    divider = next((at for at, word in enumerate(ending) if word in _DIVIDERS), None)
    site = registrable_domain(url).split(".")[0].lower()
    if any(word.lower().strip(".,()") == site for word in ending[divider or 0 :]) and divider is None:
        cut = shared
    elif divider is not None:
        cut = shared - divider
    else:
        return
    for item in items:
        if item.get("title"):
            item["title"] = " ".join(str(item["title"]).split()[:-cut])


def _feed_records(
    payload: ApiPayload, items: list[dict[str, Any]], profile: SchemaProfile | None, url: str
) -> None:
    items = [item for item in items if item.get("title") or item.get("url") or item.get("summary")]
    if profile is None:
        payload.records = [RecordDraft("feed_item", item, "feed", 0.95) for item in items]
        return
    mapped = (
        best_mapped([RecordArray("items", items, 1.0)], profile, url, limit=MAX_RECORDS) if items else None
    )
    if items and not mapped and _feed_names(profile, items, url):
        # It says that it lists what was asked for, so a name and a summary are enough to go by.
        anything = replace(profile, fields=tuple(replace(fp, generic=True) for fp in profile.fields))
        mapped = best_mapped([RecordArray("items", items, 1.0)], anything, url, limit=MAX_RECORDS)
    if mapped and _feed_fits(mapped[1], profile, url):
        payload.records = [
            _mapped(profile, item, found, confidence, url, "feed") for item, found, confidence in mapped[1]
        ]


def _feed_fits(
    mapped: list[tuple[dict[str, Any], dict[str, Found], float]], profile: SchemaProfile, url: str
) -> bool:
    """Every feed entry has a title and a date, so a news feed looks like a list of jobs or events.

    The entries have to carry fields that only the wanted records have, or the feed has to say that this is what it lists: in
    its address, its title or the addresses of its entries.
    """
    if profile.family is None or profile.family == "article":
        return True
    sample = mapped[:20]
    clear = sum(
        strong_fields(profile, {name: value.score for name, value in found.items()}) >= 2
        for _, found, _ in sample
    )
    if clear * 2 >= len(sample):
        return True
    return _feed_names(profile, [item for item, _, _ in sample], url)


def _feed_names(profile: SchemaProfile, items: list[dict[str, Any]], url: str) -> bool:
    """The feed's address, its title or the addresses of its entries say that this is what it lists."""
    names = [urlsplit(url).path, str(items[0].get("feed_title") or "")]
    names += [urlsplit(str(item.get("url") or "")).path for item in items[:20]]
    words = {word for name in names for word in tokens(name)}
    entity = tokens(profile.spec.entity)
    return (bool(entity) and entity[-1] in words) or (
        profile.family is not None and any(family_of(word) == profile.family for word in words)
    )


def _feed_entry(entry: Any, url: str, feed_title: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    categories: list[str] = []
    for node in entry:
        name = _local(node.tag)
        text = (node.text or "").strip()
        if name == "title":
            out.setdefault("title", html_to_text(text, 1000))
        elif name == "link":
            if node.get("href") and node.get("rel", "alternate") == "alternate":
                out.setdefault("url", absolute_url(node.get("href"), url))
            elif text:
                out.setdefault("url", absolute_url(text, url))
            elif node.get("rel") == "enclosure":
                out.setdefault(
                    "enclosure",
                    {
                        "url": absolute_url(node.get("href"), url),
                        "type": node.get("type"),
                        "length": node.get("length"),
                    },
                )
        elif name in ("guid", "id"):
            out["guid"] = clean(text, 1000)
        elif name in ("pubDate", "published", "date", "issued"):
            found = values.parse_date(text)
            out.setdefault("published", found.iso if found else clean(text, 100))
        elif name in ("updated", "modified", "lastBuildDate"):
            found = values.parse_date(text)
            out["updated"] = found.iso if found else clean(text, 100)
        elif name in ("author", "creator"):
            person = next(
                (clean(child.text, 200) for child in node if _local(child.tag) == "name"), ""
            ) or clean(text, 200)
            out.setdefault("author", person or None)
        elif name in ("description", "summary", "subtitle"):
            out.setdefault("summary", html_to_text(text, 20_000))
        elif _MEDIA_RSS in str(node.tag):
            _feed_media(node, url, out)
        elif name in ("encoded", "content") and (text or len(node)):
            out.setdefault("content", html_to_text(text or " ".join(node.itertext()), 100_000))
        elif name == "category":
            categories.append(clean(node.get("term") or text, 200))
        elif name == "enclosure":
            out["enclosure"] = {
                "url": absolute_url(node.get("url"), url),
                "type": node.get("type"),
                "length": node.get("length"),
            }
        elif name in ("thumbnail", "image") and (node.get("url") or node.get("href")):
            out.setdefault("image", absolute_url(node.get("url") or node.get("href"), url))
        elif (
            len(node) == 0 and text and len(text) < 2000 and name not in out
        ):  # job boards and shops add fields of their own
            out[name] = clean(text)
    if categories:
        out["categories"] = unique(categories)
    if "url" not in out and str(out.get("guid", "")).startswith("http"):
        out["url"] = out["guid"]
    if feed_title:
        out["feed_title"] = feed_title
    return {key: value for key, value in out.items() if value not in (None, "")}


_MEDIA_RSS = "search.yahoo.com/mrss"


def _feed_media(node: Any, url: str, out: dict[str, Any]) -> None:
    """Media RSS: the picture or clip that goes with an entry, and who made it."""
    for part in node.iter():
        name, link = _local(part.tag), absolute_url(part.get("url"), url)
        if name == "thumbnail" and link:
            out.setdefault("image", link)
        elif name == "content" and link:
            kind = (part.get("medium") or part.get("type") or "image").split("/")[0]
            out.setdefault("image" if kind == "image" else "media", link)
        elif name == "credit" and part.text:
            out.setdefault("image_credit", clean(part.text, 200))
        elif name == "description" and part.text:
            out.setdefault("summary", html_to_text(part.text, 20_000))


def _json_feed(url: str, data: Mapping[str, Any], profile: SchemaProfile | None) -> ApiPayload:
    payload = ApiPayload("feed", record_path="items")
    items = []
    for entry in data.get("items") if isinstance(data.get("items"), list) else []:
        if not isinstance(entry, dict):
            continue
        authors = entry.get("authors") or [entry.get("author")]
        author = (
            next((person.get("name") for person in authors if isinstance(person, dict)), None)
            if isinstance(authors, list)
            else None
        )
        content = entry.get("content_text") or html_to_text(str(entry.get("content_html") or ""), 100_000)
        item = {
            "title": entry.get("title"),
            "url": absolute_url(entry.get("url"), url),
            "guid": entry.get("id"),
            "published": entry.get("date_published"),
            "updated": entry.get("date_modified"),
            "author": author,
            "summary": entry.get("summary"),
            "content": content,
            "categories": entry.get("tags"),
            "image": entry.get("image"),
            "feed_title": data.get("title"),
        }
        items.append(scrub({key: value for key, value in item.items() if value not in (None, "", [])}))
    _feed_records(payload, items[:MAX_RECORDS], profile, url)
    if (link := absolute_url(data.get("next_url"), url)) and _moves_on(url, link):
        payload.next_urls = [link]
    payload.total = len(items)
    return payload


# --------------------------------------------------------------------------- OpenAPI


def _parse_openapi(url: str, data: Mapping[str, Any]) -> ApiPayload:
    """GET operations that can be called as they are: no path or required parameters."""
    payload = ApiPayload("openapi", record_path="paths")
    bases = _servers(url, data)
    default_security = bool(data.get("security"))
    shared = (
        data.get("components", {}).get("parameters", {})
        if isinstance(data.get("components"), dict)
        else data.get("parameters", {})
    )
    for path, item in list(data["paths"].items())[:2000]:
        if not isinstance(item, dict) or not isinstance(path, str) or "{" in path:
            continue
        operation = item.get("get")
        if (
            not isinstance(operation, dict)
            or operation.get("deprecated") is True
            or not _returns_data(operation)
        ):
            continue
        parameters = [
            _deref(p, shared)
            for p in [*(item.get("parameters") or []), *(operation.get("parameters") or [])]
            if isinstance(p, dict)
        ]
        if any(
            p.get("required") is True
            and p.get("in") in ("query", "path", "header", "cookie")
            and _example(p) is None
            for p in parameters
        ):
            continue
        query = {
            str(p["name"]): str(_example(p))
            for p in parameters
            if p.get("required") is True and p.get("in") == "query" and "name" in p
        }
        address = absolute_url(bases.rstrip("/") + "/" + path.lstrip("/"), url)
        if not address:
            continue
        address = _with(address, query) if query else address
        security = operation.get("security")
        closed = bool(security) if security is not None else default_security
        (payload.auth_urls if closed else payload.next_urls).append(address)
    payload.next_urls = payload.next_urls[:200]
    payload.auth_urls = unique(payload.auth_urls)[:200]
    payload.total = len(payload.next_urls) + len(payload.auth_urls)
    return payload


def _servers(url: str, data: Mapping[str, Any]) -> str:
    servers = data.get("servers")
    if (
        isinstance(servers, list)
        and servers
        and isinstance(servers[0], dict)
        and isinstance(servers[0].get("url"), str)
    ):
        address = servers[0]["url"]
        variables = servers[0].get("variables")
        for name, variable in variables.items() if isinstance(variables, dict) else ():
            if isinstance(variable, dict):
                address = address.replace("{" + str(name) + "}", str(variable.get("default", "")))
        return absolute_url(address, url) or url
    if isinstance(data.get("host"), str):
        schemes = data.get("schemes")
        scheme = schemes[0] if isinstance(schemes, list) and schemes else urlsplit(url).scheme
        return f"{scheme}://{data['host']}{data.get('basePath') or ''}"
    return absolute_url(str(data.get("basePath") or "/"), url) or url


def _deref(parameter: Mapping[str, Any], shared: Any) -> Mapping[str, Any]:
    reference = parameter.get("$ref")
    if isinstance(reference, str) and isinstance(shared, dict):
        found = shared.get(reference.rsplit("/", 1)[-1])
        return found if isinstance(found, dict) else {}
    return parameter


def _example(parameter: Mapping[str, Any]) -> Any:
    schema = parameter.get("schema") if isinstance(parameter.get("schema"), dict) else {}
    return next(
        (
            value
            for value in (parameter.get("default"), schema.get("default"))
            if value is not None and not isinstance(value, (dict, list))
        ),
        None,
    )


def _returns_data(operation: Mapping[str, Any]) -> bool:
    responses = operation.get("responses")
    success = (
        next((value for key, value in responses.items() if str(key).startswith("2")), None)
        if isinstance(responses, dict)
        else None
    )
    content = success.get("content") if isinstance(success, dict) else None
    return (
        not isinstance(content, dict)
        or not content
        or any(re.search(r"json|xml|csv", str(kind)) for kind in content)
    )


# --------------------------------------------------------------------------- endpoints a page uses

_CALL = re.compile(
    r"(?:\bfetch\s*\(|\baxios(?:\.get)?\s*\(|\$\.(?:get|getJSON|ajax)\s*\(|\.open\s*\(\s*[\"'`]GET[\"'`]\s*,|\bnew\s+URL\s*\(|\b(?:url|uri|endpoint|apiUrl|api_url|dataUrl|baseUrl|baseURL|api)\s*[:=]\s*)\s*(?P<quote>[\"'`])(?P<url>[^\"'`\n\\]{2,500})(?P=quote)(?P<rest>[^;\n]{0,160})"
)
_QUOTED_API = re.compile(
    r"[\"'`](?P<url>(?:https?://[\w.:-]{3,120})?/(?:[\w.~-]{1,60}/){0,6}(?:api|rest|wp-json|ajax)/[^\"'`\s\\<>]{1,300})[\"'`](?P<rest>[^;\n]{0,160})"
)
_LOOKS_LIKE_DATA = re.compile(
    r"/(?:api|rest|wp-json|ajax|data)(?:/|$)|/v\d{1,2}/|\.(?:json|xml|geojson|csv)(?:$|\?)|/(?:feed|rss|atom)(?:/|$|\?)|/(?:openapi|swagger)",
    re.I,
)
_NOT_DATA = re.compile(
    r"analytics|telemetry|track(?:ing|er)?\b|metrics|beacon|pixel|collect\b|log(?:in|out|s|ging)?\b|sign(?:in|out|up)|auth|token|csrf|session|cart|checkout|basket|consent|cookie|captcha|heartbeat|ping\b|newsletter|subscribe|graphql|webpack|manifest\.json|locales?/|i18n|translations?|\.(?:js|css|map|png|jpe?g|svg|woff2?|gif|ico)(?:$|\?)",
    re.I,
)
_WRITE_CALL = re.compile(r"method\s*:\s*[\"'`](?:post|put|patch|delete)", re.I)


# Addresses that do something, or that are about the visitor: subscriptions, meters, accounts. Reading data is never a reason to call them.
_ACTS = re.compile(
    r"(?:^|[/_.])(?:remove|delete|update|create|save|submit|add|set|reset|unlock|activate|redeem|upload|send|register|vote|like|follow)(?=[/_.?-]|$)"
    r"|premium|paywall|meter(?:ed|ing)?\b|entitle|subscri|(?:^|[/_.-])accounts?\b|billing|wallet|user(?:s|info|profile|benefits|data)?\b|preferences|watchlist",
    re.I,
)
_NOT_PUBLIC = re.compile(
    r"(?:^|[.-])(?:staging|stage|stg|pre-?prod|dev|develop|test|testing|uat|qa|sandbox|internal|intranet)(?=[.-])",
    re.I,
)


def is_open_address(url: str) -> bool:
    """May a data address that turned up in a page's code be opened? Not when it acts, is about the visitor, or is a test system."""
    parts = urlsplit(url)
    where = f"{parts.path}?{parts.query}"
    return not (_NOT_DATA.search(where) or _ACTS.search(where) or _NOT_PUBLIC.search(parts.hostname or ""))


def find_api_endpoints(doc: PageDocument) -> list[str]:
    """Same-site endpoints that the page advertises in its markup or calls in its scripts. Only GET, never sign-in or tracking."""
    prepare(doc)
    base = base_url(doc)
    found: list[str] = []
    for node in doc.fast.css("link[rel][href], a[href]")[:5000]:
        href = node.attributes.get("href")
        rel = (node.attributes.get("rel") or "").lower()
        kind = (node.attributes.get("type") or "").lower()
        if node.tag == "link":
            if (
                "alternate" in rel.split() and re.search(r"json|rss|atom|xml", kind) and "oembed" not in kind
            ) or any(word in rel for word in ("service-desc", "api.w.org", "describedby")):
                found.append(absolute_url(href, base) or "")
        elif href and re.search(
            r"/(?:openapi|swagger)[\w.-]{0,20}\.json(?:$|\?)|/api-docs/?$|\.(?:rss|atom)$|/(?:feed|rss)(?:\.xml)?/?$",
            href,
            re.I,
        ):
            found.append(absolute_url(href, base) or "")
    for node in doc.fast.css(
        "[data-url], [data-api], [data-api-url], [data-endpoint], [data-source], [data-src], [data-json], [data-feed], [data-infinite-scroll-url], [data-next-url], [data-load-url], [hx-get]"
    )[:500]:
        for name, value in node.attributes.items():
            if (
                value
                and (name.startswith("data-") or name == "hx-get")
                and _LOOKS_LIKE_DATA.search(value[:500])
                and " " not in value.strip()
            ):
                found.append(absolute_url(value, base) or "")
    for node in doc.fast.css("script")[:300]:
        kind = (node.attributes.get("type") or "").lower()
        if node.attributes.get("src") or (
            kind and "javascript" not in kind and kind not in ("module", "text/babel")
        ):
            continue
        text = (node.text(deep=True) or "")[:1_000_000]
        for pattern in (_CALL, _QUOTED_API):
            for match in pattern.finditer(text):
                address = _literal(match["url"], match["rest"])
                if (
                    address
                    and _LOOKS_LIKE_DATA.search(address)
                    and not _WRITE_CALL.search(text[match.end("url") : match.end("url") + 250])
                ):
                    found.append(absolute_url(address, base) or "")
    return [url for url in unique(found) if _same_site(url, doc.url) and is_open_address(url)][:MAX_ENDPOINTS]


def _literal(url: str, rest: str) -> str:
    """Turn "/api/items?page=${page}" and "/api/items?page=" + page into an address that can be opened."""
    url = re.sub(r"^\$\{[^}]{0,80}\}(?=/)", "", url)
    path, mark, query = url.partition("?")
    if "${" in path or (not mark and rest.lstrip().startswith("+") and path.endswith("/")):
        return ""
    if not mark:
        return path
    pairs = []
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        if not name or "${" in name:
            continue
        if not equals or value == "" or "${" in value:  # filled in at run time: start at the first page
            if name.lower() in _PAGE_PARAMS:
                pairs.append(f"{name}=1")
            elif name.lower() in _OFFSET_PARAMS:
                pairs.append(f"{name}=0")
            continue
        pairs.append(f"{name}={value}")
    return path + ("?" + "&".join(pairs) if pairs else "")


def _same_site(url: str, page: str) -> bool:
    from omniscrape.net.urls import registrable_domain

    return bool(url) and registrable_domain(url) == registrable_domain(page)
