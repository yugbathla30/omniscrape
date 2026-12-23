"""Recognise pages that are closed (CAPTCHA, sign-in, paywall) and pages that need JavaScript.

Nothing here opens a closed page. The point is to report it instead of storing the notice as content. A page counts as
closed only when it holds little else: a login link, a reCAPTCHA on a contact form or an article about paywalls is not enough.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from omniscrape.contracts import PageDocument
from omniscrape.enums import ErrorClass
from omniscrape.extraction.dom import CHROME, CONTENT, Dom, dom_of, prepare
from omniscrape.extraction.structured import read_json_ld
from omniscrape.extraction.text import clean

# Names that bot-protection services give their checking pages. They come with status 200 as often as with 403.
_CHECK_TITLE = (
    r"just a moment|one moment,? please|attention required|security check|human verification|bot verification|client challenge|robot check|robot or human|"
    r"are you (?:a )?(?:human|robot)|verify(?:ing)? |pardon our interruption|access to this page has been denied|vercel security checkpoint|ddos-guard|request unsuccessful"
)
_CHALLENGE = re.compile(
    _CHECK_TITLE.replace("|verify(?:ing)? |", "|")
    + r"|verify(?:ing)? (?:that )?you(?:'re| are) (?:a |not a )?(?:human|robot)|are you (?:a )?(?:human|robot)|prove you(?:'re| are) (?:human|not a robot)|human verification|security check|"
    r"unusual traffic|checking your browser|complete the (?:captcha|challenge|security check)|solve (?:the|this) (?:captcha|puzzle|challenge)|confirm (?:that )?you(?:'re| are) (?:human|not a (?:ro)?bot)|i'?m not a robot|bot (?:detection|protection)|press (?:&|and) hold",
    re.I,
)
_WIDGETS = (
    ".g-recaptcha", ".h-captcha", ".cf-turnstile", "#captcha", ".captcha", "#px-captcha", "#challenge-form", "#challenge-stage", "#cf-challenge-running", "[data-captcha]", "#challenge-container", "#sec-if-cpt-container", 'iframe[src*="_Incapsula_Resource"]',
    'iframe[src*="recaptcha/api2/anchor"]', 'iframe[src*="hcaptcha.com"]', 'iframe[src*="captcha-delivery.com"]', 'iframe[src*="challenges.cloudflare.com"]', 'img[src*="captcha"]', 'input[name*="captcha"]', 'script[src*="captcha-delivery.com"]', 'script[src*="/challenge-platform/"]',
)  # fmt: skip
_SIGN_IN = re.compile(
    r"\b(?:log ?in|sign ?in|sign in to|anmelden|einloggen|connexion|se connecter|iniciar sesión|accedi|members? only|authentication required|login required)\b",
    re.I,
)
_SIGN_IN_WALL = re.compile(
    r"(?:please |you must |you need to |must be )(?:log(?:ged)? ?in|sign(?:ed)? ?in|be logged in|be signed in|create an account)|(?:log|sign) ?in (?:or (?:sign up|register|join|create an account) )?to (?:view|continue|see|access|read)|"
    r"(?:login|sign[- ]in|authentication) (?:is )?required|available to (?:registered users|members) only|bitte (?:melden sie sich an|einloggen)|connectez-vous pour",
    re.I,
)
_PAYWALL_TEXT = re.compile(
    r"subscribe (?:now )?to (?:continue|keep|read|unlock|access)|(?:continue|keep) reading (?:with|for|this article)[^.]{0,40}(?:subscri|trial|account)|(?:this|the) (?:article|content|story) is (?:for|available to|reserved for|exclusive to) (?:\w+ ){0,2}(?:subscribers|members)|"
    r"(?:for|to) (?:paying |paid |premium )?subscribers only|subscriber[- ]only|already a (?:subscriber|member)\?|to (?:read|continue reading) the (?:full|rest of (?:the|this)) (?:article|story|post)|unlock (?:this|the full|full) (?:article|story|access)|"
    r"you(?:'ve| have) (?:reached|used|read) (?:your|all|the)[^.]{0,40}(?:limit|free articles)|start your (?:free )?(?:trial|subscription) to (?:read|continue)|jetzt abonnieren und weiterlesen|réservé aux abonnés|contenido exclusivo para suscriptores",
    re.I,
)
_PAYWALL_CLASS = re.compile(
    r"(?:^|[\s_-])(?:paywall(?:ed)?|pay-wall|subscriber-only|subscription-wall|regwall|premium-content-lock|piano-offer|tp-container|metered-content|article-gate|gated-content)",
    re.I,
)
_CLOSED_TYPES = frozenset(
    [
        "article",
        "newsarticle",
        "blogposting",
        "webpage",
        "creativework",
        "report",
        "reportagenewsarticle",
        "analysisnewsarticle",
        "opinionnewsarticle",
        "podcastepisode",
    ]
)
_JS_NOTICE = re.compile(
    r"(?:enable|requires?|activate|turn on|need|without) (?:\w+ ){0,3}java ?script|java ?script (?:is |has been |must be |to be )?(?:disabled|required|enabled|turned off|needed)|javascript aktivieren|activer javascript",
    re.I,
)
_ROOTS = (
    "#root", "#app", "#__next", "#___gatsby", "#__nuxt", "#main-app", "#application", "#app-root", "#react-root", "#ember-app", "#svelte", "#spa", "#mount", "app-root", "my-app", "[ng-app]", "[data-reactroot]", "[ng-version]", "[data-server-rendered]", "#q-app", "#vue-app", "#react-app", "#app-mount",
)  # fmt: skip
_LOADING = re.compile(
    r"^\W*(?:loading|please wait|lädt|chargement|cargando|initiali[sz]ing)\b[\w\s]{0,30}\W*$", re.I
)
_FETCHES = re.compile(r"\bfetch\s*\(|XMLHttpRequest|axios|\$\.(?:ajax|get|getJSON|post)\b|EventSource\(")
_WRITES = re.compile(
    r"innerHTML|appendChild|insertAdjacentHTML|\.append\(|replaceChildren|createElement|render\("
)


def find_restriction(doc: PageDocument) -> ErrorClass | None:
    dom = dom_of(doc)
    content = sum(node.size for node in _content_blocks(dom))
    title = _headline(doc)
    if _captcha(doc, dom, content, title):
        return ErrorClass.CAPTCHA
    if _login(doc, dom, content, title):
        return ErrorClass.AUTH_REQUIRED
    if _paywall(doc, dom, content):
        return ErrorClass.PAYWALL
    return None


def _content_blocks(dom: Dom) -> list:
    """Highest nodes outside navigation, headers and footers."""
    out = []
    stack = [dom.root]
    while stack:
        node = stack.pop()
        if node.region == CHROME or node.tag == "form":
            continue
        if any(
            child.region == CHROME or child.tag == "form" or _wraps_chrome(child) for child in node.children
        ):
            stack.extend(node.children)
        else:
            out.append(node)
    return out


def _wraps_chrome(node: object) -> bool:
    return any(inner.region == CHROME or inner.tag == "form" for inner in list(node.walk())[:200])  # type: ignore[attr-defined]


def _headline(doc: PageDocument) -> str:
    title = doc.fast.css_first("title")
    parts = [clean(title.text(), 200) if title else ""]
    parts += [clean(node.text(deep=True), 200) for node in doc.fast.css("h1, h2")[:4]]
    return " | ".join(part for part in parts if part)


def _captcha(doc: PageDocument, dom: Dom, content: int, title: str) -> bool:
    if content > 1500:
        return False
    said = _CHALLENGE.search(title) or (content < 900 and _CHALLENGE.search(dom.root.text(3000)))
    widget = None
    for selector in _WIDGETS:
        node = doc.fast.css_first(selector)
        if (
            node is not None
            and node.attributes.get("data-size") != "invisible"
            and "badge" not in (node.attributes.get("class") or "")
        ):
            widget = node
            break
    if widget is None:
        return (
            bool(said)
            and (doc.status_code in (403, 429, 503) or _is_challenge_title(title))
            and content < 700
        )
    if said:
        return True
    form = widget
    while form is not None and form.tag != "form":
        form = form.parent
    if form is not None and _real_inputs(form):
        return False  # a contact or sign-up form that happens to be protected
    if doc.status_code in (403, 429, 503):
        return True
    return content < 400 and not _real_inputs(doc.fast.body)


def _is_challenge_title(title: str) -> bool:
    return re.match(_CHECK_TITLE, title, re.I) is not None


def _real_inputs(node: object) -> bool:
    """The form asks for something besides the CAPTCHA answer."""
    if node is None:
        return False
    for field in node.css("input, textarea, select"):  # type: ignore[attr-defined]
        kind = (field.attributes.get("type") or "text").lower()
        name = f"{field.attributes.get('name') or ''} {field.attributes.get('id') or ''}".lower()
        if kind in ("hidden", "submit", "button", "checkbox", "image", "reset") or "captcha" in name:
            continue
        return True
    return False


def _login(doc: PageDocument, dom: Dom, content: int, title: str) -> bool:
    if doc.status_code == 401:
        return True
    if content > 1200:
        return False
    password = doc.fast.css_first('input[type="password"]')
    wall = _SIGN_IN_WALL.search(dom.root.text(4000))
    if password is None:
        return bool(wall) and content < 500 and bool(_SIGN_IN.search(title))
    in_header = False
    node = password
    while node is not None:
        if (
            node.tag in ("header", "nav", "footer")
            or node.attributes.get("hidden") is not None
            or node.attributes.get("role") == "dialog"
        ):
            in_header = True
        node = node.parent
    if in_header:  # a small login box beside the content
        return bool(wall) and content < 400
    return bool(_SIGN_IN.search(title) or wall) or content < 250


def _paywall(doc: PageDocument, dom: Dom, content: int) -> bool:
    closed = False
    for item in read_json_ld(doc):
        if item.type.lower() not in _CLOSED_TYPES:
            continue
        closed = closed or _not_free(item.data)
        # The usual way to mark an article whose first lines are open: the part under the paywall is named and called not free. Some
        # sites deliver that part all the same, in the page or in its scripts. It is still not ours to take.
        parts = item.data.get("hasPart")
        if any(
            isinstance(part, dict) and _not_free(part)
            for part in (parts if isinstance(parts, list) else [parts])
        ):
            return True
    marked = said = False
    for node in dom.root.walk():
        if node.region == CHROME or node.size > 2500:
            continue
        if not marked and (node.klass or node.id) and _PAYWALL_CLASS.search(f"{node.klass} {node.id}"):
            marked = node.size > 0 or not node.children
        if (
            not said
            and 10 < node.size <= 400
            and node.region == CONTENT
            and _PAYWALL_TEXT.search(node.text(500))
        ):
            said = True
        if marked and said:
            break
    if closed:
        return marked or said or content < 1500
    return (marked and said and content < 6000) or (said and content < 1500 and _asks_to_subscribe(doc))


def _not_free(data: Mapping[str, Any]) -> bool:
    return str(data.get("isAccessibleForFree")).strip().lower() == "false"


def _asks_to_subscribe(doc: PageDocument) -> bool:
    """A subscription offer, not a newsletter box: it links to a plan or an offer."""
    return any(
        re.search(
            r"/(?:subscri|abo|offers?|plans?|pricing|premium|membership)",
            node.attributes.get("href") or "",
            re.I,
        )
        for node in doc.fast.css("a[href]")[:400]
    )


# --------------------------------------------------------------------------- JavaScript


def javascript_signs(doc: PageDocument) -> tuple[bool, list[str]]:
    """Whether the useful content is missing until scripts run, with the reasons in words."""
    if doc.rendered:
        return False, []
    dom = dom_of(doc)
    prepare(doc)
    content = sum(node.size for node in _content_blocks(dom))
    reasons: list[str] = []
    inline = 0
    external = 0
    fills_page = False
    for node in doc.fast.css("script")[:300]:
        kind = (node.attributes.get("type") or "").lower()
        if kind and "javascript" not in kind and kind not in ("module", "text/babel", "text/jsx"):
            continue
        if node.attributes.get("src"):
            external += 1
            continue
        text = node.text(deep=True) or ""
        inline += len(text)
        if len(text) < 500_000 and _FETCHES.search(text) and _WRITES.search(text):
            fills_page = True
    if not inline and not external:
        return False, []
    empty_root = ""
    for selector in _ROOTS:
        node = doc.fast.css_first(selector)
        if node is None:
            continue
        clone = "".join(
            part.text(deep=True)
            for part in node.iter()
            if part.tag not in ("script", "style", "noscript", "template")
        )
        text = clean(clone, 200)
        if len(text) < 40 or _LOADING.match(text):
            empty_root = selector
        break
    if empty_root and content < 800:
        reasons.append(f"The app container {empty_root} is empty in the HTML")
    notice = any(
        _JS_NOTICE.search(node.text(deep=True)[:2000] or "") for node in doc.fast.css("noscript")[:10]
    )
    if notice and content < 400:
        reasons.append("The page asks for JavaScript and has almost no text of its own")
    if fills_page and content < 400 and _has_empty_container(dom):
        reasons.append("A script on the page loads the content into an empty container")
    if not reasons and content < 60 and (external >= 2 or inline > 3000) and not _real_inputs(doc.fast.body):
        reasons.append(f"Only {content} characters of text beside {external + (1 if inline else 0)} scripts")
    if (
        not reasons
        and content < 200
        and _LOADING.match(" ".join(node.text(80) for node in _content_blocks(dom))[:80] or "-")
    ):
        reasons.append("The content area only says that it is loading")
    return bool(reasons), reasons


def _has_empty_container(dom: Dom) -> bool:
    """A list or box with a name and nothing in it, waiting for a script."""
    for node in dom.root.walk():
        if (
            node.region != CHROME
            and node.tag in ("div", "ul", "ol", "tbody", "section", "main", "table")
            and (node.id or node.klass)
            and (node.size == 0 or _LOADING.match(node.text(60)))
            and not any(child.tag == "img" for child in node.children)
        ):
            return True
    return False


_SCROLL_LISTENER = re.compile(
    r"addEventListener\(\s*[\"']scroll[\"']|\bonscroll\b|\.on\(\s*[\"']scroll[\"']|\.scroll\(\s*(?:function|\()"
)
_BOTTOM = re.compile(r"scrollHeight|offsetHeight|getBoundingClientRect|document\)\.height\(\)")
_OBSERVER = re.compile(r"new\s+IntersectionObserver")
_MORE = re.compile(
    r"\b(?:load|fetch|get|next)_?(?:More|Next|Page|Items|Batch)\b|\bcursor\b|nextPage|next_page|\bpage\s*(?:\+\+|\+=\s*1)|hasMore|has_more|loadMore"
)
_SCROLL_LIBRARY = re.compile(
    r"infinite-?scroll|react-infinite|vue-infinite|jscroll|waypoints/lib/shortcuts/infinite", re.I
)


def infinite_scroll_signs(doc: PageDocument) -> tuple[bool, list[str]]:
    """Whether more items load while scrolling. Watching elements for lazy images alone doesn't count."""
    prepare(doc)
    reasons: list[str] = []
    for node in doc.fast.css("script")[:300]:
        source = node.attributes.get("src") or ""
        if source:
            if _SCROLL_LIBRARY.search(source):
                reasons.append(f"Loads the script {clean(source.rsplit('/', 1)[-1], 60)}")
            continue
        text = node.text(deep=True) or ""
        if len(text) > 500_000:
            continue
        loads = _FETCHES.search(text) and _MORE.search(text)
        if loads and _OBSERVER.search(text):
            reasons.append("A script watches the end of the list and requests more items")
        elif loads and _SCROLL_LISTENER.search(text) and _BOTTOM.search(text):
            reasons.append("A script requests more items when the page is scrolled to the bottom")
    for selector in (
        "[data-infinite-scroll]",
        "[data-infinite]",
        "[infinite-scroll]",
        "[data-infinite-scroll-url]",
        ".infinite-scroll",
        ".infinite-scroll-component",
        '[hx-trigger*="revealed"]',
        '[hx-trigger*="intersect"]',
        "[wire\\:scroll]",
    ):
        try:
            if doc.fast.css_first(selector):
                reasons.append(f"The markup contains {selector}")
                break
        except ValueError:
            continue
    return bool(reasons), list(dict.fromkeys(reasons))[:4]
