"""Cleans up what people type before the parser looks at it: characters, bullets, typos and sentence boundaries."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from omniscrape.planner.grammar import FORMATS
from omniscrape.planner.vocabulary import (
    COMMON_FIELDS,
    ENTITIES,
    FIELD_GROUPS,
    FILLER_ADJECTIVES,
    GENERIC_NOUNS,
    KINDS,
    plural,
    singular,
)
from omniscrape.planner.words import REAL_WORDS

_BULLET = re.compile(r"^\s*(?:[-*•·▪◦‣–—+]|\(?\d{1,2}[.)]|\(?[a-z]\)|\[[ xX]?\])\s+")
_SENTENCE_END = re.compile(r"(?<=[\w)\]\"'%])[.!?]+(?=\s|$)")
_VERB_FIRST = re.compile(
    r"^(?:please\s+)?(?:find|get|extract|scrape|collect|go|visit|open|crawl|download|grab|fetch|gather|capture|retrieve|navigate|save|export|return|search|look|start|for (?:each|every)|don't|do not|skip|ignore)\b",
    re.I,
)
_REPLACEMENTS = (
    (re.compile(r"[\u2018\u2019\u02bc`´]"), "'"),
    (re.compile(r"[\u201c\u201d\u00ab\u00bb]"), '"'),
    (re.compile(r"\be\.\s?g\.?,?", re.I), "such as"),
    (re.compile(r"\bi\.\s?e\.?,?", re.I), ","),
    (re.compile(r"\betc\b\.?", re.I), "etc"),
    (re.compile(r"\b(incl|excl|vs|approx|no|st|dr|mr|mrs|ms|inc|ltd|co)\.(?=\s+\w)", re.I), r"\1"),
    (re.compile(r"\bw/\s*", re.I), "with "),
    (re.compile(r"(?<=\S)[ ]*(?:\t+|\s\|\s)[ ]*(?=\S)"), ", "),  # a header row pasted from a table
    (re.compile(r"[ \t\u00a0\u202f]+"), " "),
)


@dataclass(slots=True)
class Clause:
    """One sentence, or a lead-in with the bullet points under it."""

    text: str
    items: list[str] = field(default_factory=list)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    for pattern, replacement in _REPLACEMENTS:
        text = pattern.sub(replacement, text)
    return text.strip()


# Terms of the markets that ordinary grammar would tear apart: a slash or "%" gets lost, "open", "record" and "return" look like
# verbs, "in OI" like a place. Written as one key, they stay whole.
_MARKET_TERMS = [
    (re.compile(rf"(?<![\w/]){pattern}(?![\w/])", re.I), key)
    for pattern, key in (
        (r"(forward|trailing)\s+p\s*/\s*e(?:\s+ratio)?", r"\1_pe"),
        (r"p\s*/\s*e(?:\s+ratio)?", "pe_ratio"),
        (r"p\s*/\s*(b|s|cf|fcf|bv)(?:\s+ratio)?", r"p\1_ratio"),
        (r"ev\s*/\s*(ebitda|ebit|sales|revenue)", r"ev_\1"),
        (r"(?:d\s*/\s*e|debt\s*/\s*equity)(?:\s+ratio)?", "debt_to_equity"),
        (
            r"(?:%|percent|pct\.?)\s?(?:change|chg)|(?:change|chg)\.?\s?(?:in\s)?(?:\(?%\)?|percent|pct)",
            "change_percent",
        ),
        (r"return on (equity|assets?|capital employed|invested capital|capital|investment)", r"return_on_\1"),
        (r"(?<!\bchange in )open[ -](interest|price|time|date|rate|value)s?", r"open_\1"),
        (r"change in (?:oi|open interest)", "change_in_open_interest"),
        (r"all[ -]time (high|low)", r"all_time_\1"),
        (r"(record date|book value|coupon rate|listing price|listing date|listing gains?)", r"\1"),
        (r"total (assets|liabilities|equity|debt)", r"total_\1"),
        # a number beside other fields, while "list open issues with title" asks for the issues
        (
            r"(?<=, )open (issues|positions|pull requests)(?=,|\s+(?:and|of|for|from|in|on)\b|\s*$)",
            r"open_\1",
        ),
        (r"cash (?:and|&) (?:cash )?equivalents", "cash_and_equivalents"),
    )
]
# "open" on its own is a column when it stands in a list, above all among the other prices of a day.
_DAY_PRICE = r"(?:high|low|close|volume|vwap|ltp|bid|ask|last(?! (?:updated|modified|seen|name))|(?:prev(?:ious)?|adj(?:usted)?)\.? close)"
_ANY_PRICE = rf"(?:{_DAY_PRICE}|(?:last |current )?price|change(?:_percent)?)"
_COMMA = r"\s*[,;/&|+]\s*(?:and\s+)?(?:the\s+)?"
_ITEM_END = r"(?:\s*(?:[,;/&|+.:)]|$)|\s+(?:and|or|of|for|from|in|on|at|by|with|per|prices?|values?)\b)"
_OPEN_PRICE = re.compile(
    rf"\bopen\b(?={_COMMA}{_ANY_PRICE}{_ITEM_END}|(?:\s+and\s+|\s+){_DAY_PRICE}(?:{_ITEM_END}|\s+{_DAY_PRICE}\b))"
    rf"|(?P<before>\b{_ANY_PRICE}(?:\s+prices?)?(?:{_COMMA}|\s+and\s+|\s+)|,\s*)open\b(?={_ITEM_END}|\s+{_DAY_PRICE}\b)"
    r"|(?P<lead>^\W*(?:get|extract|scrape|collect|fetch|show|give me)\s+(?:the\s+)?)open\b(?=\s*,)",
    re.I,
)
_OHLC = re.compile(
    r"\b(?:(?:daily|weekly|monthly|hourly|intraday|historical)\s+)*ohlc(?P<v>v)?\b(?:\s+(?:data|prices?|values?|candles?|bars?))?"
    r"(?P<more>\s+(?:with|and|plus|including)\s+(?:the\s+)?volumes?\b)?",
    re.I,
)
# The columns "1h", "24h" and "7d" of a price list are changes
_SPAN = re.compile(
    r"(?P<before>[,;|]\s*(?:and\s+)?|\band\s+)(?P<span>\d{1,3}\s?(?:h|d|w|m|y|hr|yr)s?)\s?%?(?=\s*(?:[,;|.]|$)|\s+and\b)",
    re.I,
)


def name_market_terms(text: str) -> str:
    for pattern, key in _MARKET_TERMS:
        text = pattern.sub(lambda m, key=key: re.sub(r"\s+", "_", m.expand(key)).lower(), text)
    text = _OHLC.sub(
        lambda m: "dayopen, high, low, close" + (", volume" if m["v"] or m["more"] else ""), text
    )
    # "high/low" is not one field with two names
    text = re.sub(
        r"\b((?:52[ -]?w(?:eek|k)?|day'?s?|daily) )?(high|open|bid)\s*/\s*(low|close|ask)\b",
        r"\1\2, \1\3",
        text,
        flags=re.I,
    )
    text = _SPAN.sub(lambda m: f"{m['before']}change_{m['span'].replace(' ', '')}".lower(), text)
    text = re.sub(
        r"\b(each|every) index\b", r"\1 indices", text, flags=re.I
    )  # "the index" is a page of the site
    marked = _OPEN_PRICE.sub(
        lambda m: f"{m['before'] or m['lead'] or ''}dayopen", text
    )  # an alias of "open", see ALIASES
    return re.sub(r"\b(high|low|close)\s+prices?\b", r"\1", marked) if "dayopen" in marked else text


def split_clauses(text: str) -> list[Clause]:
    """Sentences and bullet lists in order. Bullets belong to the sentence before them."""
    clauses: list[Clause] = []
    in_list = False
    for line in text.split("\n"):
        if not line.strip():
            in_list = in_list and bool(clauses) and not clauses[-1].items
            continue
        bullet = _BULLET.match(line)
        content = line[bullet.end() :].strip() if bullet else line.strip()
        short = len(content.split()) <= 8 and not _SENTENCE_END.search(content[:-1])
        if (bullet or (in_list and short)) and not _VERB_FIRST.match(content):
            if not clauses:
                clauses.append(Clause(""))
            clauses[-1].items.append(content.rstrip(" .;,"))
            continue
        clauses += [Clause(part) for part in sentences(content)]
        in_list = content.endswith(":")
    return clauses


def sentences(text: str) -> list[str]:
    return [part.strip(" ,;") for part in _SENTENCE_END.split(text) if part and part.strip(" ,;.")]


# --------------------------------------------------------------------------- spelling

_FUNCTION_WORDS = frozenset(
    """a about above across after all also along an and any are around as at available be because before below between both
    but by can contain containing could different do does don't download each either every everything except excluding export
    extract fetch find first following for from gather get give go good has have here how if in include included includes
    including into is it its just last less list listed looking make many may me missing more most must my near need never no
    not of on once one only open optional or other our out over page pages per please possible posted price priced publicly
    published put required retrieve same save scrape section see should show since skip so some such than that the their them
    then there these they this those through to together too under until up use using very want was website websites were what
    when where whether which while who will with within without would you your collect capture grab located based related
    attached separate general natural special specific""".split()  # noqa: SIM905
)
# Real words that are one typo away from a vocabulary word.
_NOT_TYPOS = frozenset(
    """teaches teach taught reaches touches watches states prince princes station stations tile tiles steam steams plane planes panel panels through though thought form
    forms from quite quiet sport sports short shorts report reports resort export import price prize prizes ranting raving
    county counties could cloud martial marital material trail trial trials diary dairy desert dessert desserts angel angle
    lose loose chose choose sale sales scale stall state steak stake store stores score scores shore stock stack stick
    addition edition editions emotion motion section session sessions mission missions passion fashion ration nation nations
    national rational international mobile model module modules modern medal medals metal metals mental dental rental central
    county country course coarse courts court count counts account accounts discount amount mount mounts current currents
    currant green greens gene genes scene scenes science sciences silence license person persons personal personnel prison
    poison product produce products project projects protect province provinces provide provider providers prove private
    pirate primate climate estimate intimate ultimate review revive relive believe region religion religions legion lesion
    lessons lesson listen letter letters later latter ladder leader leaders loader header headers reader readers render
    vendor vendors tender tenders gender genders sender senders slides sides slices spices prices space spaces special
    species spider spiders author authors other others mother brother winter winner winners dinner diner diners inner tutor
    tutors editor editors auditor visitor visitors color colors colon colony collar dollar dollars scholar scholars school
    schools tools pools rules roles holes hotels hostels motels models novel novels level levels lever never clever compare
    company compact contact contract contracts contrast content contents contest contests context comment commend command
    comments commerce connect collect correct direct director directors direction directions election section elections
    electric electrics image imagine engine engineer engineers engineering enquiry inquiry industry duty beauty bounty
    quality equality quantity county identity density entity activity activities cities ladies bodies babies parties
    charities varieties societies universe university diverse reverse inverse investor investors inventor inventors
    inventory history theory victory factory battery bakery bakeries grocery groceries jewelry poetry pottery lottery
    gallery salary celery library military minority priority authority security""".split()  # noqa: SIM905
)


def _known_words() -> frozenset[str]:
    phrases = [p for e in ENTITIES for p in (*e.phrases, *e.hints)] + [
        p for group in KINDS.values() for p in group
    ]
    phrases += [
        *COMMON_FIELDS,
        *(name.replace("_", " ") for name in FIELD_GROUPS),
        *FILLER_ADJECTIVES,
        *GENERIC_NOUNS,
    ]
    words = {word for phrase in phrases for word in re.findall(r"[a-z]+", phrase)}
    return frozenset(
        words | {plural(w) for w in words if len(w) > 2} | {singular(w) for w in words} | _FUNCTION_WORDS
    )


KNOWN_WORDS = _known_words()
_BY_LETTER: dict[str, list[str]] = {}
for _word in sorted(KNOWN_WORDS):
    if len(_word) >= 5:
        _BY_LETTER.setdefault(_word[0], []).append(_word)


@lru_cache(maxsize=8192)
def correct_word(word: str) -> str:
    """The vocabulary word this lower-case word is a likely typo of, otherwise the word itself.

    Only slips of the finger count: swapped neighbours, one missing, extra or doubled letter, and one wrong letter in
    longer words. The first letter has to be right, which rules out most false matches.
    """
    if (
        len(word) < 4
        or word in KNOWN_WORDS
        or word in _NOT_TYPOS
        or word in REAL_WORDS
        or not word.isalpha()
        or singular(word) in KNOWN_WORDS
    ):
        return word
    best, best_cost = word, 99.0
    for candidate in _BY_LETTER.get(word[0], ()):
        if abs(len(candidate) - len(word)) > 2 or _DERIVED.fullmatch(_after_stem(word, candidate)):
            continue
        cost = _typo_cost(word, candidate)
        if cost < best_cost:
            best, best_cost = candidate, cost
    longest = max(len(word), len(best))
    allowed = 1.0 if longest < 7 else 1.5 if longest < 10 else 2.0
    return best if best_cost <= allowed else word


_DERIVED = re.compile(r"e?rs?|ors?|ing|ed|ly|ists?|al|ics?|ment|able|ish|i?ty|ness|t?ion|ation")


def _after_stem(word: str, candidate: str) -> str:
    """What `word` adds to `candidate`: "photographer" is a word of its own, not a typo of "photograph"."""
    stem = candidate.removesuffix("e")
    return word[len(stem) :] if word.startswith(stem) else ""


def _typo_cost(typed: str, meant: str) -> float:
    """Edit distance where swapped neighbours count once and a wrong letter costs more than a missing or extra one."""
    rows = [[0.0] * (len(meant) + 1) for _ in range(len(typed) + 1)]
    for i in range(len(typed) + 1):
        rows[i][0] = i
    for j in range(len(meant) + 1):
        rows[0][j] = j
    for i, a in enumerate(typed, 1):
        for j, b in enumerate(meant, 1):
            best = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + (0 if a == b else 1.5))
            if i > 1 and j > 1 and a == meant[j - 2] and typed[i - 2] == b:
                best = min(best, rows[i - 2][j - 2] + 0.9)
            rows[i][j] = best
    return rows[-1][-1]


def fix_spelling(text: str) -> str:
    """Corrects likely typos of words the planner knows. Names inside a sentence are left alone."""
    words = re.findall(r"[A-Za-z]{3,}", text)
    headline = (
        sum(w[0].isupper() for w in words) > len(words) * 0.6
    )  # capitals mean nothing in a title or in all caps

    def fix(match: re.Match[str]) -> str:
        word, before = match.group(), text[: match.start()].rstrip(" \t")
        if word.lower() in FORMATS:
            return word
        if word[0].isupper() and not headline and before and before[-1] not in ".!?:\n-*•":
            return word
        fixed = correct_word(word.lower())
        return word if fixed == word.lower() else fixed

    return re.sub(r"(?<![\w@./-])[A-Za-z]{4,}(?![\w@/]|[.-]\w)", fix, text)
