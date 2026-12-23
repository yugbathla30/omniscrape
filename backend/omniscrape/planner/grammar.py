"""The phrases the instruction parser recognizes, as patterns. `parser.py` decides what to do with them."""

from __future__ import annotations

import re
from collections.abc import Callable

from omniscrape.enums import FieldType
from omniscrape.planner.vocabulary import (
    ALIASES,
    COMMON_FIELDS,
    ENTITIES,
    FIELD_GROUPS,
    GENERIC_NOUNS,
    KINDS,
    singular,
    slug,
)

# --------------------------------------------------------------------------- word lists as patterns

STRONG_VERBS = "extract|get|collect|scrape|grab|fetch|gather|capture|retrieve|harvest|parse"
WEAK_VERBS = "find|pull|include|return|export|give|show|record|save|store|download|list|note|write down|output|identify|provide|compile|take|keep|add|look for|search for|look up|build|create|make|tell|crawl|check|see|know|have|report|display|produce|generate|locate|discover|copy|index|monitor|track|read"
DETERMINER = r"(?:the|a|an|all|every|each|any|its|their|his|her|these|those|this|that|both|some)"
LEAD_IN = re.compile(
    r"^(?:please|pls|plz|kindly|hey|hi|hello|ok|okay|so|now|then|also|and|or|next|finally|first|second|just|only|simply|basically|"
    r"(?:can|could|would|will) you(?: please)?|"
    r"(?:need|want|wanted|looking for|interested in)(?: to)?|(?:i|we)(?: would|'d| am|'m| are|'re)? ?(?:want|need|like|love|wish|looking for|interested in|after|trying|care about|only care about|only need|only want|just need|just want)(?: you)?(?: to)?|"
    r"(?:my|the|your) (?:task|goal|job|aim) is(?: to)?|help me(?: to)?|try to|let's|lets|let us|make sure(?: to| you)?|be sure to|"
    r"what (?:is|are|were)|what's|which|there (?:is|are)|to|me|us|up|out|together|down|as well|too)\b[\s,:]*",
    re.I,
)
LEAD_VERB = re.compile(rf"^(?:{STRONG_VERBS}|{WEAK_VERBS})\b[\s,:]*", re.I)
ITEM_LEAD = re.compile(
    r"^(?:(?:and|also|then|plus|just|only|please|finally|as well as|i (?:want|need)|we (?:want|need))\b[\s,:]*)+",
    re.I,
)
ITEM_VERB = re.compile(
    rf"^(?:(?:{STRONG_VERBS})\s+(?:me\s+|us\s+)?|(?:{WEAK_VERBS})\s+(?:me\s+|us\s+)?(?={DETERMINER}\s))", re.I
)
COURTESY = re.compile(
    r"^(?:many )?(?:thanks?|thank you|thx|cheers|hi|hello|hey|please|regards|best|good (?:morning|afternoon|day))\b[\w ,!]{0,40}$",
    re.I,
)
COURTESY_END = re.compile(r"\s*,?\s*\b(?:please|pls|plz|thanks|thank you|thx|asap|for me)[\s!.]*$", re.I)
POSSESSIVE = re.compile(
    r"^(?:(?:all|every|each|the|any)\s+)*(?P<noun>[\w][\w -]*?)(?:'s|s')\s+(?P<rest>.+)$", re.I
)
SPLIT_VERBS = re.compile(
    rf"(?:\s*,\s*|\s+)(?:(?:and|then|to)\s+)*(?:(?:also|please|then)\s+)*(?=(?:{STRONG_VERBS})\b(?!\s*(?:by|date)\b)|(?:{WEAK_VERBS})\s+(?:(?:me|us)\s|{DETERMINER}\s)|(?<=\band )(?:return|include|export|record)\s+(?!date|time|flight|trip|label)[\w -]+,)",
    re.I,
)
BROWSE_LEAD = re.compile(
    r"^(?:go (?:to|through|over|into)|visit|open|navigate(?: to)?|start (?:at|from|on|with)|browse|crawl|(?:search|scan)(?! for)|explore|walk through|look (?:at|through|in)|head to|loop (?:over|through)|iterate (?:over|through)|follow)\b\s*",
    re.I,
)

URL = re.compile(
    r"\bhttps?://[^\s<>\"')\]]+|\bwww\.[\w-]+(?:\.[\w-]+)+[^\s<>\"')\]]*|(?<![@\w.])(?:[\w-]+\.)+(?:com|org|net|io|dev|co|gov|edu|de|fr|es|it|nl|uk|ai|app|info|biz|eu|ch|at|shop|jobs)\b(?:/[^\s<>\"')\]]*)?",
    re.I,
)
PATH = re.compile(r"(?<![\w/.<])/[a-z][\w\-/]*\b", re.I)
FORMATS = {
    "csv": "csv", "json": "json", "jsonl": "jsonl", "ndjson": "jsonl", "json lines": "jsonl", "excel": "xlsx", "xlsx": "xlsx", "spreadsheet": "xlsx", "google sheet": "xlsx", "google sheets": "xlsx",
    "sqlite": "sqlite", "sql": "postgres", "postgres": "postgres", "postgresql": "postgres", "database": "postgres",
}  # fmt: skip
FORMAT_NAME = r"(csv|jsonl|ndjson|json lines|json|excel|xlsx|spreadsheet|google sheets?|sqlite|postgres(?:ql)?|sql|database)"
OUTPUT_FORMAT = re.compile(
    r"(?:[,;]?\s*\b(?:and|then)\s+)*(?:\b(?:save|export|output|return|store|write|give|deliver|put|download|format|convert|dump|provide|present|send)\b\s*(?:it|them|this|that|me|us|everything|(?:all |the )*(?:results?|data|output|records?))?(?: all)?(?: back)?\s*)?"
    rf"\b(?:to|as|in|into)\s+(?:an?\s+|the\s+|my\s+)?(?:clean |structured |single |valid |nice |local )?{FORMAT_NAME}\b(?![\s-]*(?:ld\b|api|feed|endpoint|response))(?:\s+(?:format|file|files|document|spreadsheet|sheet|table|array|list|output|database))?",
    re.I,
)
# The format on its own: "... with title and price. CSV please", "output: JSON lines", "and download JSON".
LONE_FORMAT = re.compile(
    rf"(?:[.,;:!?]|\boutput|\bformat|\bdownload|\bexport|\bsave|\band)\s*(?:as\s+)?(?:an?\s+)?{FORMAT_NAME}(?:\s+(?:file|format|output|download|export))?(?:,?\s+(?:please|pls|thanks|thank you))?\s*(?=[.!]?\s*$|[.!]\s)",
    re.I,
)
FORMAT_LEAD = re.compile(
    rf"\b(?:an?|the)\s+{FORMAT_NAME}(?:\s+(?:file|sheet|spreadsheet|table))?\s+(?=(?:of|with|containing|listing)\b)",
    re.I,
)

SITE = r"(?:web\s?-?site|site|web\s?-?page|page|url|domain|home\s?page|web|web shop|webshop|web store|portal|link|address|platform|directory|index)s?"
SCOPE = re.compile(
    rf"\s*(?:\b(?:which|that) (?:are|is) )?(?:\b(?:listed|available|found|published|posted|shown|displayed|hosted|visible|currently|present|that exist)\s+)*\b(?:on|from|in|at|across|within|throughout|of|over|for)\s+(?:all (?:of )?)?(?:the|this|that|these|those|our|my|their|its|your|each|every|all|any|a|an|given|following|provided)\s+(?:(?:entire|whole|full|given|following|above|provided|target|current|main|company|company's|web|listing|result|results|search|product|public|individual|single|separate|different|various|other|linked|sub)\s+)*{SITE}\b(?!\s+(?:title|heading|of))(?:\s+(?:here|below|above|provided|i gave|given|linked))?",
    re.I,
)
SITE_FOR = re.compile(rf"\b(?:the|this|that|my|our|their|its)\s+(?:\w+\s+)?{SITE}\s+(?:for|and|to)\s+", re.I)
EMPLOYER = re.compile(
    r"\s+(?:at|within)\s+(?:this|our|my|the|their)\s+(?:company|organi[sz]ation|business|firm|agency|startup|employer|university|school)\b",
    re.I,
)
IN_STOCK = re.compile(
    r"(?<![,'])(?<!\band)(?<!\bis)(?<!\bare)(?<!\bit's)(?<!\bbe)(?<!\bif)\s+(?:that are |which are |currently )*(?:in stock|on sale|out of stock|sold out)\b(?=$|[.;]|\s+(?:with|and|including|along))",
    re.I,
)
NARRATION = re.compile(
    r"^(?:we|i)(?:'re| are|'m| am|'ve been| have been)\s+(?!looking|interested|after|trying|searching)\w+ing\s+",
    re.I,
)
STORE = re.compile(
    r"\s+(?:in|from|on|at|across)\s+(?:the|their|this|that|your|our|its)\s+(?:online |whole |entire |web )*(?:shop|store|catalog(?:ue)?|inventory|archive|marketplace|forum|blog|newsroom|database|directory|job board|careers site)\b(?!\s+(?:locator|page|section|post|location))",
    re.I,
)
SECTION = re.compile(
    r"\s*\b(?:on|from|in|at|under|within|inside|to|of|visit|open)\s+(?:the|their|its|this|that|our)\s+((?:(?!(?:on|in|of|from|this|that|the|with|and|for|by)\b)[\w&'-]+\s+){1,3}?)(section|page|pages|tab|area|part|directory|folder|subsite|subdomain|category|categories|department|menu|aisle|collection)\b",
    re.I,
)
PAGING = re.compile(
    r"\s*(?:[,;]\s*)?\b(?:and\s+|then\s+|also\s+|please\s+|make sure (?:to|you)\s+|by\s+)*(?:follow(?:ing)?|go(?:ing)? through|click(?:ing)?(?: through| on)?|iterat(?:e|ing)(?: over| through)?|handle|handling|paginat(?:e|ing)(?: through)?|navigat(?:e|ing)(?: through)?|visit(?:ing)?|crawl(?:ing)?|loop(?:ing)? (?:through|over)|scroll(?:ing)?(?: through| down)?|load(?:ing)?|cover(?:ing)?)\s+(?:all\s+|the\s+|every\s+|each\s+|any\s+|of\s+)*(?:pagination|next|pages?\b|page links|sub-?pages|numbered pages|load more|show more|to the (?:bottom|end)|down|infinite|more (?:results|items|pages))[^.;,]*"
    r"|\s*,?\s*\b(?:with|including|across|on|over|from|through)\s+(?:all\s+|the\s+|every\s+|each\s+|multiple\s+|several\s+)*(?:pagination|paginated pages|result pages|pages of results|pages)\b(?!\s+(?:title|count))",
    re.I,
)
BROWSER = re.compile(
    r"\b(?:java\s?script|js[- ]rendered|scroll(?:ing|s)?|infinite scroll|load more|dynamic(?:ally)?(?: loaded)?|headless|browser|single[- ]page app(?:lication)?|spa)\b",
    re.I,
)

ABOUT_SITE = re.compile(
    r"^(?:the|this|it|its|their|content|pages?|results?|items?)\b.*\b(?:uses?|is|are|has|needs?|requires?|loads?|loaded)\b",
    re.I,
)

ALL_TEXT = re.compile(
    r"^(?:all |the |this |any |full |main |body |readable |plain |page |visible )*(?:text|text content|copy|prose)$",
    re.I,
)

AVAILABLE = r"(?:available|present|possible|any|listed|shown|given|provided|there|specified|mentioned|applicable|known|disclosed|published|stated|exists?|displayed|included|found|public|visible|needed|relevant|offered|set|has one|have one|have them|has them|you can find (?:it|them|one)|one exists)"
OPTIONAL = re.compile(
    rf"\(?\s*\b(?:but\s+)?(?:only\s+)?(?:if|when|where|wherever|whenever|as)\s+(?:(?:it|they|that|this|there|one)(?:'s|'re)?\s+)?(?:(?:is|are|has been|have been|was|were)\s+)?(?:there\s+)?{AVAILABLE}\b(?:\s+(?:one|on the page|for it))?\s*\)?"
    r"|\(?\s*\b(?:optional(?:ly)?|not required|nice to have|may be (?:missing|empty)|can be (?:missing|empty)|or (?:null|blank|empty|n/?a|none)(?: (?:if|when|otherwise)[^,;)]*)?)\b\s*\)?|\(opt\)",
    re.I,
)
REQUIRED = re.compile(
    r"\(\s*(?:is\s+)?(?:required|mandatory|must[- ]have|must|compulsory|always|obligatory|necessary|needed|important)\s*\)|\b(?:required|mandatory|compulsory|obligatory|must[- ]have)\b(?!\s+(?:experience|skill|qualification|document|field))|(?<=\w)\s?\*(?=$|,)",
    re.I,
)
MUST_HAVE = re.compile(
    r"\b(?P<verb>must|should|has to|have to|needs? to|required to)\s+(?:always\s+|at least\s+)?(?:have|include|contain|come with|show|provide)\s*:?\s+(?:at least\s+)?",
    re.I,
)
MUST_SKIP = re.compile(
    r"\b(?:skip|ignore|drop|exclude|discard|leave out|omit|filter out)\s+(?P<what>(?:(?!without|missing|with no)[\w']+\s+){0,4}?)(?:without|missing|with no|that have no|that lack|lacking)\s+",
    re.I,
)
FLAGGED = re.compile(
    r"(?P<names>[\w][\w \-,&/]*?)\s+(?:is|are|must be|should be|has to be|have to be|needs? to be|can be|may be|could be)\s+(?:always\s+)?(?P<flag>required|mandatory|compulsory|necessary|essential|present|filled(?: in)?|a must|optional|empty|missing|blank|left (?:blank|empty|out)|nice to have)\b",
    re.I,
)
EXCLUDE = re.compile(
    r"(?:\s*,)?\s*\(?\b(?:(?:but|and)\s+)?(?:please\s+)?(?:(?:i\s+)?(?:don't|do not|dont|no need to|not|never|without)\s+(?:want|need|include|including|get|collect|extract|scrape|care about|download|the need for)|no need for|except(?: for)?|excluding|exclude|ignore|ignoring|skip|skipping|omit|omitting|leave out|leaving out|other than|apart from|but not|and not|without|minus)\s+(?P<what>[^.;:()]+?)\)?(?=$|[.;:)]|,?\s+(?:but|just|only)\s|,\s*(?:and\s+)?(?:extract|get|collect|scrape|include|then)\b)",
    re.I,
)

AMOUNT = r"(?:[$€£¥]|usd|eur|gbp|us\$)?\s?\d[\d.,]*\s?(?:k|m|mio|million|thousand)?\+?\s?(?:usd|eur|gbp|chf|dollars?|euros?|pounds?|bucks|cents?|[$€£¥%]|percent)?"
COMPARE = r"(?:under|below|less than|fewer than|cheaper than|lower than|smaller than|over|above|more than|higher than|greater than|bigger than|larger than|at least|at most|up to|no more than|not more than|no less than|exceeding|starting (?:at|from)|minimum(?: of)?|maximum(?: of)?|max\.?|min\.?|between|>=?|<=?)"
NUMERIC_FILTER = re.compile(
    rf"\s*,?\s*(?:\b(?:only|just)\s+)?(?:\b(?:those|the ones|ones)\s+)?(?:\b(?:that|which|who|where|if|when|whose)\s+)?(?:\b(?:with|having|has|have|for|at|of|by)\s+)?(?:\b(?:an?|the|its|their)\s+)?(?:\b(?:average|minimum|maximum|total|starting|star|user|customer|guest|overall|review)\s+)*(?P<what>(?:\b(?:cost|costs|costing|priced?|prices|salary|salaries|pay|paying|pays|rated|rating|ratings|score|rent|fee|discount|budget|mileage|age|area|size|reviews?)\b\s*)?)(?:\b(?:is|are|of|at)\s+)?(?:{COMPARE})\s*{AMOUNT}(?:\s*(?:and|to|-)\s*{AMOUNT})?(?:\s*(?P<unit>stars?|reviews?|comments?|votes?|likes?|points?|bedrooms?|beds?|rooms?|years?|months?|weeks?|days?|hours?|km|miles|kg|sqm|sq ?ft|m2|people|employees|pages?|words|items|per (?:hour|month|year|night|week|day|person))\b(?:\s+(?:of experience|old|or more|or higher|and up))?)?(?:\s+(?:or (?:more|less|higher|lower|above|below|better)|and (?:up|above|below|over)))?(?!\w)",
    re.I,
)
WITH_NO = re.compile(r"\s*\bwith\s+no\s+[^,.;:]+", re.I)
COUNTED = re.compile(
    r"\s*(?:\b(?:with|rated|having|that have|which have)\s+(?:a\s+)?(?:rating of\s+)?\d+(?:\.\d)?\+?|(?<![\w.])\d+(?:\.\d)?\+)\s*(?:or more\s+)?(?:stars?|bedrooms?|beds?|bathrooms?|rooms?|reviews?|years?|seats?|doors?|guests?|people)\b(?:\s+(?:or (?:more|higher|better)|and up|of experience))?",
    re.I,
)
DATE_FILTER = re.compile(
    r"\s*,?\s*(?:\b(?:only|just)\s+)?(?:\b(?:those|the ones|ones)\s+)?(?:\b(?:that|which)\s+(?:are|were|have been)\s+)?(?:\b(?:posted|published|released|updated|added|created|written|dated|listed|starting|happening|held|taking place|made|launched|expiring|closing)\s+)?"
    r"(?:\b(?:in|within|during|from|over|of|since|after|before|until|through|for|by|on)\s+(?:the\s+)?(?:(?:last|past|previous|next|coming|this|current)\s+(?:\d+\s+|few\s+|couple of\s+|two\s+|three\s+|six\s+)?(?:hour|day|week|weekend|month|quarter|year|decade)s?\b|(?:early |late |mid-?)?(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+)?(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?(?:19|20)\d\d(?:s)?(?:\s*(?:to|-|and|until)\s*(?:19|20)\d\d)?\b|(?:january|february|march|april|june|july|august|september|october|november|december)\b|today\b|yesterday\b|tomorrow\b|now on\b)"
    r"|\b(?:newer|older|earlier|later|more recent)\s+than\s+[^,.;]+|\b(?:posted|published|released|updated|added|created|happening)\s+(?:today|yesterday|recently|this (?:week|month|year)|tomorrow)\b|\bbetween\s+(?:19|20)\d\d\s+and\s+(?:19|20)\d\d\b)",
    re.I,
)
LIMIT = re.compile(
    r"\b\d+\s+(?P<count>pages?)\s+of\b|\b(?:(?:only|just)\s+)?(?:the\s+)?(?:(?:first|top|latest|last|newest|best|most recent)\s+(?:\d+|ten|five|twenty|fifty|hundred)|(?:up to|at most|no more than|max(?:imum)?(?: of)?|limit(?:ed)? to|stop after|a maximum of)\s+\d+)(?:\s+(?P<pages>(?:result\s+)?pages?)(?:\s+(?:only|of results))?)?\b(?!\s*(?:[$€£%]|usd|eur|gbp|dollars|euros|k\b|stars?|years?|months?|weeks?|days?|hours?|minutes?|quarters?))",
    re.I,
)
SORT = re.compile(
    r"\s*,?\s*(?:\band\s+)?\b(?:sort(?:ed)?|order(?:ed)?|group(?:ed)?|rank(?:ed)?)\s+(?:(?:it|them|results?|the results?|everything)\s+)?by\s+[^.;]+",
    re.I,
)
OFFERED_BY = re.compile(
    r"\s+(?:offered|provided|sold|published|made|hosted|run|listed|posted|written|organized|held)\s+(?:by|in|at|on)\s+(?:the|this|their|our)\s+(?!(?:last|past|previous|next|coming|current|week|month|year|quarter)\b|\d)[\w' -]+?(?=$|[,.;:]|\s+(?:with|along|including|and)\b)",
    re.I,
)
RELATIVE = re.compile(
    r"\s*,?\s*(?:\b(?:but\s+)?only\s+)?(?:\b(?:those|the ones|ones)\s+)?\b(?:that|which|who|whose)\s+(?:(?:is|are|was|were|has|have|had|offer|offers|cost|costs|mention|mentions|contain the word|require|requires|need|needs|work|works|match|matches|start|starts|end|ends|allow|allows|support|supports|accept|accepts|do|does|don't|doesn't|can|speak|live|lives|ship|ships|come from|comes from|belong|belongs)\b|(?:\w+)\s+(?:is|are|contains?|starts?|ends?|mentions?)\b)[^,.;:]*",
    re.I,
)
ONLY = re.compile(
    r"\s*,?\s*\b(?:but\s+)?(?:only|just)\s+(?:(?:those|the ones|ones|if|when|where|for|from|in|at|by|on|near|with|within|about)\b)[^.;:]*?(?=$|[.;:]|,\s*(?:and\s+)?(?:with|including|extract|get|collect)\b)",
    re.I,
)
PLACE = re.compile(
    r"\s*\bfrom\s+(?P<start>[A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*)*)\s+to\s+[A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*)*|\s*\b(?:(?:but\s+)?only\s+)?(?:(?:based|located|situated|available|living|happening|held|open|hiring)\s+)?(?:in|near|around|outside)\s+(?:the\s+)?(?P<place>[A-Z][\w'.-]*(?:[\s,]+(?:(?:and|or|of|the|&)\s+)?[A-Z][\w'.-]*)*)",
)
FROM_THE = re.compile(
    r"\s+(?:from|in|on|at|across)\s+(?:the|their|its|this|our)\s+(?P<place>[\w' -]{3,40})$", re.I
)
PLACE_LOWER = re.compile(
    r"\s*\b(?:(?:based|located|situated|living|happening|held|hiring)\s+)?(?:in|near|around)\s+(?P<place>[a-z][a-z'-]+(?:\s+[a-z][a-z'-]+){0,2}?)(?=$|[,.;:]|\s+(?:with|and|including|along|that|which|for)\b)"
)
BY_NAME = re.compile(
    r"\s*\b(?:written |published |made |sold |posted |offered )?by\s+(?P<name>[A-Z][\w'.-]*(?:\s+(?:(?:and|or|of|de|van|von|&)\s+)?[A-Z][\w'.-]*)*)"
)
ABOUT = re.compile(
    r"\s*\b(?:about|regarding|related to|relating to|concerning|on the (?:topic|subject) of|mentioning|covering|tagged(?: with| as)?|focused on)\s+(?P<topic>[^,.;:]+?)(?=$|[,.;:]|\s+(?:with|including|along with|and (?:their|its|the)|for)\b)",
    re.I,
)
NOT_PLACES = frozenset(
    "json csv excel xlsx english german french spanish usd eur gbp euros dollars pounds html markdown stock total detail details general order addition particular progress sale charge question full text pdf xml sql utc iso uk_format one it them bold italics table tables list lists title titles headings sync python".split()  # noqa: SIM905
)

CONNECTOR = re.compile(
    r"\s*,\s*(?:and\s+)?(?:their|its)\s+|\s*[,(]?\s*\b(?:with|including|includes?|included|along with|together with|containing|contains?|showing|shows?|such as|like|consisting of|featuring|having|as well as|"
    r"(?:that|which) (?:show|include|contain|list|have)s?|(?:and|plus|&) (?:their|its|the|each one's|all (?:the|their)|also)|incl)\b\s*:?\s*",
    re.I,
)
PREPOSITION = re.compile(r"\s+(?=(?:of|for|from|about|on|per|in|across|by|at)\s)", re.I)
MEASURE_OF = re.compile(r"\b(?:number|amount|count|total|type|kind|level|range|sort)s?$", re.I)
OF_RECORD = re.compile(
    rf"\s+(?:of|for|from|about|on|per(?!\s+(?:person|night|day|week|month|hour|year|unit|kg|sqm|item|piece)\b)|in|across|by|at)\s+(?P<det>(?:{DETERMINER}\s+(?:of\s+(?:the|these|those)\s+)?)*)(?P<noun>[^,;:]+)$",
    re.I,
)
FOR_EACH = re.compile(
    r"^(?:for|from|on|in|per|of)\s+(?:each|every|all|any|the)\s+(?:of the\s+|single\s+|individual\s+)?(?P<noun>[^,:]+?)(?:\s*[,:]\s*|\s+(?:i|we)\s+(?:want|need|would like)\s+|\s*$)",
    re.I,
)
LIST_OF = re.compile(
    r"^(?:(?:an?|the|full|complete|comprehensive|entire|whole|big|structured|simple|clean|up-to-date|detailed)\s+)*(?:lists?|listings?|directory|collection|database|data\s?base|dataset|data set|overview|sets?|catalogu?e|inventory|summary|index|names? and details|details?|information|info|data|contents?|records?|copy|copies)\s+(?:of|on|about|for|from)\s+",
    re.I,
)
LIST_LABEL = re.compile(
    r"^\s*(?:the\s+)?(?:following\s+)?(?:columns?|fields?|attributes?|properties|details|data points?|keys?)\s*:?\s+(?=\w)(?!and\b|names?\s*$)",
    re.I,
)
FIELDS_LABEL = re.compile(
    r"\b(?:fields?|keys?|columns?|attributes?|properties|data points?|details|values|information|info|following|include|includes|these|data)\s*$",
    re.I,
)
ITEM_SPLIT = re.compile(
    r"\s*[,;\n]\s*(?:and\s+|or\s+|plus\s+|then\s+|also\s+|&\s*)*|\s+(?:and|&|plus|as well as|along with|together with|\+|and/or|with|including)\s+(?:also\s+)?",
    re.I,
)
ALTERNATIVES = re.compile(r"\s*/\s*|\s+or\s+", re.I)
PROTECTED = (
    "terms and conditions",
    "pros and cons",
    "bed and breakfast",
    "food and drink",
    "q and a",
    "research and development",
    "health and safety",
)
NATURAL = tuple(
    (re.compile(pattern, re.I), replacement)
    for pattern, replacement in (
        (
            r"^how much (?:does |do |is |are |did )?(?:it|they|each(?: one)?|every(?: one)?|this|that)(?: costs?)?$",
            "price",
        ),
        (r"^what (?:it|they|each(?: one)?) costs?$", "price"),
        (r"^how much (?:it|they|each|one) (?:pays?|earns?)$|^what (?:it|they) pays?$", "salary"),
        (r"^who (?:wrote|authored|created|made|published|posted)\b.*$", "author"),
        (
            r"^when (?:it|they|this) (?:was|were|is|are|got) (posted|published|released|updated|created|added)$",
            r"\1 date",
        ),
        (r"^when (?:it|they) (?:starts?|begins?|takes? place|happens?)$", "start date"),
        (r"^when (?:it|they) (?:ends?|closes?|expires?)$", "end date"),
        (r"^where (?:it|they|this)(?:'s| is| are)?(?: located| based| held| taking place)?$", "location"),
        (r"^where to (?:apply|sign up)$|^how to apply$", "application url"),
        (r"^how many (.+?)(?: (?:does|do|did|is|are|it|they|there|each)\b.*)?$", r"number of \1"),
        (r"^how (?:long) (?:it|they) (?:takes?|lasts?|is|are)$", "duration"),
        (r"^(?:whether|if)(?: or not)? (?:it|they|this|the \w+)(?:'s| is| are) (.+)$", r"is \1"),
        (
            r"^(?:whether|if)(?: or not)? (?:it|they|this|the \w+) (?:has|have|includes?|offers?) (.+)$",
            r"has \1",
        ),
        (r"^what (?:it|they|each)(?:'s| is| are) (?:called|named)$", "name"),
        (r"^what (?:it|they)(?:'s| is| are) about$", "description"),
    )
)
WHO = {"teach": "instructor", "wrote": "author", "write": "author", "sell": "seller", "make": "manufacturer", "made": "manufacturer", "direct": "director", "organi": "organizer", "host": "host", "own": "owner", "publish": "publisher", "offer": "provider"}  # fmt: skip
QUESTIONS: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    (
        re.compile(
            r"\bhow much (?:does |do |is |are )?((?:each|every|the|all|a|an|these|those)\s+[\w -]+?) costs?\b",
            re.I,
        ),
        r"the price of \1",
    ),
    (
        re.compile(
            r"\bwho (teach|wrote|write|sell|make|made|direct|organi|host|own|publish|offer)\w*\s+(?:it|them|each(?: one)?|this|these|those)\b",
            re.I,
        ),
        lambda m: WHO[m.group(1).lower()],
    ),
    (
        re.compile(r"^\s*how many (.+?) (?:does|do) (each|every|all|the) (.+?) have\s*$", re.I),
        r"number of \1 of \2 \3",
    ),
    (re.compile(r"^\s*who works (?:here|there|at .*|for .*)$", re.I), "all employees"),
    (
        re.compile(
            r"^\s*(?:what|which)\s+(?!is\b|are\b|do\b|does\b)([\w -]+?)\s+(?:are|is|do|does|can|exist)\b.*$",
            re.I,
        ),
        r"all \1",
    ),
)
MENTIONS = re.compile(
    r"\b(?:(?:every|all|any|each)\s+)?(?:mentions?|references?|occurrences?)\s+(?:of|to)\s+", re.I
)
OFFER = re.compile(
    r"(?:\s+(?:that|which)\s+(?:are|is)(?:\s+currently)?)?\s+(?:up\s+)?for\s+(rent|sale|hire)\b", re.I
)
TYPE_WORDS = {
    **dict.fromkeys(("number", "numeric", "integer", "int", "float", "decimal", "num"), FieldType.NUMBER),
    **dict.fromkeys(("text", "string", "str"), FieldType.TEXT),
    **dict.fromkeys(("date", "datetime", "timestamp", "iso date"), FieldType.DATE),
    **dict.fromkeys(("currency", "money"), FieldType.CURRENCY),
    **dict.fromkeys(("url", "link", "uri", "href"), FieldType.URL),
    **dict.fromkeys(("boolean", "bool", "yes/no", "true/false", "yes or no", "true or false"), FieldType.BOOLEAN),
    **dict.fromkeys(("list", "array", "multiple"), FieldType.LIST),
    "email": FieldType.EMAIL, "phone": FieldType.PHONE, "image": FieldType.IMAGE,
}  # fmt: skip
FILLER_ITEM = re.compile(
    r"^(?:go|visit|open|browse|crawl|scan|search|look|start|navigate|etc|and so on|so on|so forth|more|others?|other (?:details?|info|information|data|fields?|stuff|things?)|anything (?:else|useful|relevant).*|everything (?:else|relevant|useful).*|(?:all |any )?(?:other |additional |further )?(?:relevant|useful|important|available|related) (?:details?|info|information|data|fields?)|details?|info|information|data|fields?|stuff|things?|whatever.*|all of (?:it|them|that|this)|it|them|that|this|these|those|one|ones|each|all|every|here|below|above|results?|records?)$",
    re.I,
)
# When no record is named, one telling field gives it away.
GIVEAWAYS = (
    (
        "job_opening",
        {
            "salary",
            "job_title",
            "employment_type",
            "application_url",
            "job_description",
            "experience_requirements",
            "employer",
            "wage",
        },
    ),
    ("recipe", {"ingredients", "cook_time", "prep_time", "servings"}),
    ("property", {"bedrooms", "bathrooms", "square_footage", "beds", "baths"}),
    ("vehicle", {"mileage", "fuel_type", "transmission"}),
    ("book", {"isbn", "book_title"}),
    ("paper", {"abstract", "doi", "citations"}),
    ("faq", {"answer"}),
    ("article", {"headline", "byline", "article_title", "article_text", "publisher"}),
    (
        "product",
        {
            "price",
            "sku",
            "brand",
            "in_stock",
            "stock",
            "availability",
            "product_name",
            "sale_price",
            "original_price",
        },
    ),
    ("company", {"company_name", "industry", "employees", "founded"}),
    ("event", {"venue", "event_name", "event_date"}),
)

PHRASES: dict[str, tuple[str, str]] = {}
for _kind, _names in KINDS.items():
    for _name in _names:
        PHRASES[" ".join(singular(w) for w in _name.split())] = ("kind", _kind)
for _entity in ENTITIES:
    for _name in _entity.phrases:
        PHRASES[" ".join(singular(w) for w in _name.split())] = ("entity", _entity.name)
SITEWIDE = frozenset(("url", "email", "phone", "heading", "headings", "page_title", "meta_description"))
LONGEST_PHRASE = max(len(p.split()) for p in PHRASES)
FIELD_SLUGS = (
    frozenset(slug(name) for name in COMMON_FIELDS)
    | frozenset(ALIASES)
    | frozenset(ALIASES.values())
    | frozenset(FIELD_GROUPS)
)
# Words that are fields far more often than records when they stand in a list.
PARTICIPLES = frozenset(
    (
        "offered",
        "sold",
        "held",
        "provided",
        "included",
        "used",
        "found",
        "made",
        "there",
        "here",
        "mentioned",
        "advertised",
        "hosted",
    )
)
FURNITURE = re.compile(
    r"^(?:the |any |all )*(?:sidebars?|nav(?:igation)?(?: menus?| bars?)?|menus?|footers?|headers?|ads?|adverts?|advertisements?|cookie (?:banners?|notices?)|pop-?ups?|boilerplate|breadcrumbs?|share buttons?|html(?: tags?)?|scripts?|duplicates?|duplicate (?:entries|records|items|rows)|empty (?:rows|fields|values|records))$",
    re.I,
)
TRAILING_NOISE = GENERIC_NOUNS | frozenset(("listing", "list", "posting", "entry", "profile", "card", "row"))


MEANINGS = {"title": "name", "headline": "name", "heading": "name", "label": "name", "summary": "description", "abstract": "description", "excerpt": "description", "colour": "color", "company": "employer", "body": "content", "text": "content"}  # fmt: skip
