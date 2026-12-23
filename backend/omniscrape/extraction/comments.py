"""Public comments and reviews on a page, read with BeautifulSoup.

A comment is an element that calls itself one (class, id, itemprop or itemtype) and holds text plus an author or a date.
`review` records have a rating or sit in review markup, everything else is a `comment`. Replies keep `parent_id`.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from omniscrape.contracts import PageDocument, RecordDraft
from omniscrape.extraction import values
from omniscrape.extraction.dom import prepare
from omniscrape.extraction.schema_match import name_of
from omniscrape.extraction.structured import read_json_ld
from omniscrape.extraction.text import absolute_url, clean, clean_block, tokens

MAX_COMMENTS = 1000
_HINT = re.compile(r"comment|review|testimonial|\breply|\breplies|feedback", re.I)
_ITEM = frozenset(["comment", "review", "testimonial", "reply"])
_PART = frozenset(
    [
        "body",
        "text",
        "content",
        "author",
        "name",
        "date",
        "time",
        "meta",
        "header",
        "footer",
        "title",
        "form",
        "count",
        "total",
        "list",
        "section",
        "container",
        "wrapper",
        "area",
        "rating",
        "score",
        "link",
        "button",
        "action",
        "box",
        "input",
        "summary",
        "average",
        "count",
        "number",
        "stats",
        "head",
        "heading",
        "avatar",
        "image",
        "photo",
        "add",
        "write",
        "new",
        "submit",
        "post_btn",
        "load",
        "more",
        "toggle",
        "tab",
        "thread",
        "vote",
        "helpful",
        "reply_link",
        "reply_btn",
        "field",
        "label",
        "nav",
        "pagination",
        "page",
        "all",
        "see",
        "sort",
        "filter",
        "block",
        "group",
        "overview",
        "histogram",
        "info",
        "user",
    ]
)
_AUTHOR = re.compile(
    r"author|user-?name|reviewer|commenter|(?:^|[\s_-])(?:name|by|byline|user|fn|nick(?:name)?)(?:$|[\s_-])",
    re.I,
)
_DATE = re.compile(r"date|time|posted|published|ago", re.I)
_BODY = re.compile(
    r"(?:comment|review|reply|testimonial)[\w-]{0,12}[_-]{0,2}(?:body|text|content|message|copy|description)|(?:^|[\s_-])(?:body|text|content|message|description|quote|copy)(?:$|[\s_-])",
    re.I,
)
_TITLE = re.compile(r"title|headline|subject|summary", re.I)
_RATING = re.compile(r"rating|star|score", re.I)
_CONTROLS = re.compile(
    r"^(?:reply|report|share|like|helpful\??|permalink|edit|flag|quote|upvote|downvote|answer|delete|show more|read more|was this (?:review )?helpful\??|yes|no|\d+|[·|•,\s]+|\d+ (?:likes?|points?|repl(?:y|ies)))$",
    re.I,
)


def _names(tag: Tag) -> str:
    parts = [
        *(tag.get("class") or []),
        str(tag.get("id") or ""),
        str(tag.get("itemprop") or ""),
        str(tag.get("data-testid") or ""),
    ]
    return " ".join(str(part) for part in parts if part)


def _is_item(tag: Tag) -> bool:
    kind = str(tag.get("itemtype") or "")
    if re.search(r"schema\.org/(?:User|Critic)?(?:Review|Comment)\b", kind):
        return True
    if tag.name in (
        "form",
        "button",
        "a",
        "input",
        "textarea",
        "h1",
        "h2",
        "h3",
        "h4",
        "ul",
        "ol",
        "label",
        "span",
        "time",
        "p",
        "nav",
    ):
        return False
    if str(tag.get("itemprop") or "") in ("review", "comment"):
        return True
    for name in [*(tag.get("class") or []), str(tag.get("id") or ""), str(tag.get("data-testid") or "")]:
        words = tokens(str(name))
        if (
            words
            and _ITEM & set(words)
            and str(name).lower() not in ("comments", "reviews", "replies", "testimonials")
        ):
            rest = {word for word in words if word not in _ITEM and not word.isdigit()}
            if not rest & _PART:
                return True
    return False


def extract_comments(doc: PageDocument) -> list[RecordDraft]:
    prepare(doc)
    if not _HINT.search(doc.html):
        return []
    found = _from_markup(doc)
    if found:
        return found
    return _from_json_ld(doc)


def _from_markup(doc: PageDocument) -> list[RecordDraft]:
    # Only the parts of the page that mention comments are parsed again; BeautifulSoup is slow on whole pages.
    regions = doc.tree.xpath(
        "//body//*[contains(translate(concat(@class,' ',@id,' ',@itemprop,' ',@itemtype,' ',@data-testid),'COMENTRVIWSAL','comentrviwsal'),'comment') or "
        "contains(translate(concat(@class,' ',@id,' ',@itemprop,' ',@itemtype,' ',@data-testid),'COMENTRVIWSAL','comentrviwsal'),'review') or "
        "contains(translate(concat(@class,' ',@id),'TESIMONAL','tesimonal'),'testimonial')]"
    )
    top: list[Any] = []
    inside: set[Any] = set()
    for el in regions:
        if any(up in inside for up in el.iterancestors()):
            continue
        inside.add(el)
        top.append(el)
        if len(top) >= 200:
            break
    from lxml import html as lxml_html

    drafts: list[RecordDraft] = []
    seen: set[tuple[str, str]] = set()
    budget = 1_500_000
    # Siblings are parsed together so that a thread keeps its order and nesting.
    pieces = []
    for el in top:
        source = lxml_html.tostring(el, encoding="unicode", with_tail=False)
        budget -= len(source)
        if budget < 0:
            break
        pieces.append(source)
    soup = BeautifulSoup("<div>" + "".join(pieces) + "</div>", "lxml")
    for junk in soup.find_all(["script", "style", "noscript", "template", "form", "textarea", "svg"]):
        junk.decompose()
    items = [tag for tag in soup.find_all(True) if _is_item(tag)]
    chosen = {id(tag) for tag in items}
    # <li class="comment"><article class="comment-1"> is one comment: keep the outer element when the inner one is its only comment.
    for tag in items:
        inner = [other for other in tag.find_all(True) if id(other) in chosen]
        if len(inner) == 1 and len(clean(inner[0].get_text(" "))) >= len(clean(tag.get_text(" "))) * 0.8:
            chosen.discard(id(inner[0]))
    items = [tag for tag in items if id(tag) in chosen]
    for tag in items[:MAX_COMMENTS]:
        draft = _read(tag, doc.url, chosen)
        if draft:
            key = (str(draft.data.get("author")), str(draft.data["text"])[:300])
            if key not in seen:
                seen.add(key)
                drafts.append(draft)
    return drafts


def _own(tag: Tag, chosen: set[int]) -> list[Tag]:
    """Elements of this comment, not of the replies inside it."""
    out: list[Tag] = []
    stack = [child for child in reversed(list(tag.children)) if isinstance(child, Tag)]
    while stack and len(out) < 300:
        node = stack.pop()
        if id(node) in chosen:
            continue
        out.append(node)
        stack.extend(child for child in reversed(list(node.children)) if isinstance(child, Tag))
    return out


def _read(tag: Tag, base: str, chosen: set[int]) -> RecordDraft | None:
    parts = _own(tag, chosen)
    author = date = body = title = link = None
    rating: float | None = None
    bodies: list[Tag] = []
    meta_tags: list[Tag] = []
    for node in parts:
        names = _names(node)
        prop = str(node.get("itemprop") or "")
        text = clean(node.get_text(" "), 300)
        if (
            author is None
            and (prop == "author" or node.name == "cite" or _AUTHOR.search(names))
            and prop != "name"
            and not _DATE.search(names)
            and not _TITLE.search(names)
        ):
            candidate = clean(
                re.sub(
                    r"^(?:(?:posted|written|review(?:ed)?|comment)\s)?by\s+|\s+says:?$",
                    "",
                    text or str(node.get("content") or ""),
                    flags=re.I,
                )
            )
            if (
                candidate
                and len(candidate) <= 80
                and not values.is_date(candidate)
                and any(c.isalnum() for c in candidate)
            ):
                author = candidate
                meta_tags.append(node)
        if date is None and (
            node.name == "time" or prop in ("datePublished", "dateCreated") or _DATE.search(names)
        ):
            raw = str(node.get("datetime") or node.get("content") or "") or text
            if values.is_date(raw) or (len(raw) < 60 and values.parse_date(raw)):
                date = clean(raw, 60)
                meta_tags.append(node)
        if rating is None and (prop in ("ratingValue", "reviewRating") or _RATING.search(names)):
            raw = (
                str(node.get("content") or "")
                or text
                or str(node.get("aria-label") or node.get("title") or "")
            )
            rating = (
                values.find_rating(raw)
                or (values.parse_number(raw) if re.fullmatch(r"\d(?:[.,]\d)?", raw.strip()) else None)
                or values.find_rating(str(node.get("aria-label") or ""))
                or values.rating_from_class(" ".join(node.get("class") or []))
            )
        if (
            prop in ("reviewBody", "text", "commentText", "description")
            or (_BODY.search(names) and not _AUTHOR.search(names))
        ) and len(text) > 1:
            bodies.insert(0, node) if prop else bodies.append(node)
        if (
            title is None
            and node.name in ("h3", "h4", "h5", "strong", "b", "div", "span", "p")
            and (prop == "name" or _TITLE.search(names))
            and 2 < len(text) <= 200
        ):
            title = text
        if (
            link is None
            and node.name == "a"
            and node.get("href")
            and (
                _DATE.search(names)
                or "permalink" in names
                or re.search(r"#(?:comment|review)", str(node["href"]))
            )
        ):
            link = absolute_url(node["href"], base) or (
                base.split("#")[0] + str(node["href"]) if str(node["href"]).startswith("#") else None
            )
    # "comment-body" often wraps the whole comment, so the text is the first candidate without author and date inside.
    body_tag = next(
        (node for node in bodies if not any(node in meta.parents or node is meta for meta in meta_tags)), None
    )
    if body_tag is not None:
        body = _text_without_replies(body_tag, chosen)
    else:
        blocks = [
            node
            for node in parts
            if node.name in ("p", "blockquote")
            and not _AUTHOR.search(_names(node))
            and not _DATE.search(_names(node))
        ]
        body = "\n".join(
            text
            for node in blocks
            if (text := clean(node.get_text(" "), 5000))
            and text not in (author, date, title)
            and not _CONTROLS.match(text)
        )
        if not body:
            lines = [clean(line) for line in _text_without_replies(tag, chosen).split("\n")]
            body = "\n".join(
                line
                for line in lines
                if line
                and line not in (author, date, title)
                and not _CONTROLS.match(line)
                and not values.is_date(line)
            )
    body = clean_block(body, 20_000)
    if len(body) < 2 or not (author or date or rating is not None):
        return None
    kind = (
        "review"
        if rating is not None
        or re.search(r"review|testimonial", _names(tag) + str(tag.get("itemtype") or ""), re.I)
        else "comment"
    )
    identifier = (
        clean(
            tag.get("id") or tag.get("data-comment-id") or tag.get("data-review-id") or tag.get("data-id"),
            100,
        )
        or None
    )
    parent = next((up for up in tag.parents if id(up) in chosen), None)
    data = {
        "author": author, "date": date, "rating": rating, "title": title if title != body else None, "text": body, "url": link, "id": identifier,
        "parent_id": clean(parent.get("id") or parent.get("data-comment-id"), 100) or None if isinstance(parent, Tag) else None,
    }  # fmt: skip
    confidence = (
        0.6
        + 0.12 * bool(author)
        + 0.1 * bool(date)
        + 0.08 * (body_tag is not None)
        + 0.05 * (rating is not None)
    )
    return RecordDraft(
        kind,
        {key: value for key, value in data.items() if value is not None},
        "comments",
        round(min(confidence, 0.95), 3),
        base,
    )


def _text_without_replies(tag: Tag, chosen: set[int]) -> str:
    out: list[str] = []
    stack: list[Any] = list(reversed(list(tag.children)))
    while stack:
        node = stack.pop()
        if isinstance(node, Tag):
            if id(node) in chosen or node.name in ("button", "nav"):
                continue
            if node.name in ("p", "div", "br", "li", "blockquote", "header", "footer"):
                out.append("\n")
                stack.append("\n")
            stack.extend(reversed(list(node.children)))
        else:
            out.append(str(node))
    return clean_block("".join(out))


def _from_json_ld(doc: PageDocument) -> list[RecordDraft]:
    """Reviews and comments that the page only publishes as JSON-LD."""
    drafts: list[RecordDraft] = []
    for item in read_json_ld(doc):
        nested = [item.data] if item.type.lower() in ("review", "comment", "userreview") else []
        for key in ("review", "reviews", "comment"):
            value = item.data.get(key)
            nested += [
                entry for entry in (value if isinstance(value, list) else [value]) if isinstance(entry, dict)
            ]
        for entry in nested[:MAX_COMMENTS]:
            text = clean_block(
                name_of(entry.get("reviewBody") or entry.get("text") or entry.get("description")), 20_000
            )
            if not text:
                continue
            rating = entry.get("reviewRating")
            score = rating.get("ratingValue") if isinstance(rating, dict) else None
            data = {
                "author": clean(name_of(entry.get("author")), 200) or None,
                "date": clean(entry.get("datePublished") or entry.get("dateCreated"), 60) or None,
                "rating": values.parse_number(str(score)) if score is not None else None,
                "title": clean(name_of(entry.get("name")), 300) or None,
                "text": text,
            }
            kind = "review" if score is not None or key != "comment" else "comment"
            drafts.append(
                RecordDraft(
                    kind,
                    {name: value for name, value in data.items() if value is not None},
                    "json_ld",
                    0.9,
                    doc.url,
                )
            )
    return drafts
