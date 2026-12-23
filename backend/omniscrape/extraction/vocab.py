"""What field names, labels, class names and JSON keys mean.

A concept is a kind of information ("company", "salary") with the words people and websites use for it. Names are compared
as word sequences, so "company_name", "companyName", "Hiring organization" and "job-card__company" all meet at `company`.
Words nobody listed here still work: they are compared literally.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from omniscrape.enums import FieldType as T
from omniscrape.extraction.text import tokens


@dataclass(frozen=True, slots=True)
class Concept:
    name: str
    kind: T
    phrases: tuple[str, ...]
    generic: bool = False  # found on almost any block, so finding it proves little
    long: bool = False  # may hold paragraphs
    owner: bool = False  # a thing with its own name, link and picture: "company name" is the company


def _c(name: str, kind: T, phrases: str, **flags: bool) -> Concept:
    return Concept(name, kind, tuple(p.strip() for p in phrases.split(",")), **flags)


CONCEPTS: dict[str, Concept] = {
    c.name: c
    for c in (
        _c("title", T.TEXT, "title,name,headline,heading,job title,position title,product name,item name,full name,subject,designation,titel,titre,título,titulo,nombre,nom,bezeichnung,produktname,stellenbezeichnung", generic=True),
        _c("company", T.TEXT, "company,employer,hiring organization,organization,organisation,firm,business,unternehmen,firma,arbeitgeber,entreprise,société,empresa,azienda,bedrijf,recruiter", owner=True),
        _c("location", T.TEXT, "location,job location,place,city,office,region,area,where,work location,based in,venue,standort,ort,arbeitsort,einsatzort,lieu,localisation,ubicación,localidad,sede,locality,geo,office location,map marker,map pin,loc"),
        _c("country", T.TEXT, "country,land,pays,país,address country"),
        _c("region", T.TEXT, "state,province,county,bundesland,address region,state province"),
        _c("postal_code", T.TEXT, "postal code,zip,zip code,postcode,plz,code postal"),
        _c("address", T.TEXT, "address,street address,street,postal address,anschrift,adresse,dirección,mailing address"),
        _c("salary", T.CURRENCY, "salary,compensation,pay,wage,base salary,salary range,pay range,remuneration,earning,gehalt,vergütung,lohn,salaire,rémunération,salario,sueldo,retribuzione,ote,stipend,hourly rate,pay rate,estimated salary,salary estimate,compensation range"),
        _c("price", T.CURRENCY, "price,cost,amount,sale price,current price,our price,unit price,price current,price sale,price now,preis,prix,precio,prezzo,prijs,preço,fee,rent,tuition,price amount,selling price"),
        _c("old_price", T.CURRENCY, "old price,original price,list price,was price,regular price,rrp,msrp,price old,price was,price regular,price original,compare at price,price compare,strike price,previous price,uvp"),
        _c("discount", T.TEXT, "discount,saving,percent off,rabatt,price discount,remise"),
        _c("currency", T.TEXT, "currency,price currency,currency code,salary currency,währung,devise"),
        _c("application_url", T.URL, "application url,application link,apply url,apply link,apply,how to apply,apply now,apply here,application page,applicationurl,bewerbungslink,apply button,job apply url,direct apply url"),
        _c("url", T.URL, "url,link,href,permalink,detail url,detail link,web address,page url,source url,canonical url,web url,html url,absolute url,share url", generic=True),
        _c("website", T.URL, "website,homepage,web site,home page,webseite,site web,sitio web,external url,company url,company website,official website"),
        _c("date_posted", T.DATE, "date posted,posted,posted on,post date,posting date,published,published at,published on,publication date,publish date,pub date,date published,datepublished,created,created at,date created,creation date,listed,listed on,posted at,posted date,first published,veröffentlicht,veröffentlicht am,publié le,publicado,release date,released,online since,job posted,date added,added on"),
        _c("date", T.DATE, "date,datum,fecha,when,datetime,timestamp,month,trade date,trading date,trading day,observation date,record date"),
        _c("date_modified", T.DATE, "updated,last updated,updated at,updated on,date modified,last modified,modified,modified at,date updated,update date,aktualisiert"),
        _c("deadline", T.DATE, "deadline,closing date,close date,expire,expiry,apply by,apply before,application deadline,valid through,due date,closing on,bewerbungsfrist,expiration date,expiry date,expire on,application close,job expire,end of application"),
        _c("start_date", T.DATE, "start date,start,start at,start on,begin,event date,start time,startdate,beginn,starting date,date start,commencement date,door time"),
        _c("end_date", T.DATE, "end date,end,end at,end time,enddate,date end,until"),
        _c("rating", T.NUMBER, "rating,score,star,star rating,rating value,average rating,rating average,bewertung,avg rating,review score,overall rating,user rating,aggregate rating"),
        _c("review_count", T.NUMBER, "review count,number of review,num review,rating count,vote,total review,review total,no of review,count review,review number,user rating total"),
        _c("reviews", T.LIST, "review,customer review,user review,testimonial"),
        _c("author", T.TEXT, "author,byline,written by,by,writer,creator,posted by,autor,auteur,autore,reviewer,article author,published by,author name,verfasser", owner=True),
        _c("description", T.TEXT, "description,summary,excerpt,abstract,about,overview,teaser,blurb,body,content,text,message,post text,note text,intro,snippet,synopsis,beschreibung,descripción,descrizione,job description,product description,about the job,about this job,about the role,about this role,the role,job summary,role description,short description,detail,produktbeschreibung,stellenbeschreibung", generic=True, long=True),
        _c("requirements", T.TEXT, "requirement,qualification,what you bring,what you will bring,what we are looking for,what we re looking for,who you are,your profile,about you,must have,minimum qualification,basic qualification,required qualification,anforderung,dein profil,ihr profil,profil recherché,requisito,prerequisite,job requirement,what you need,you have", long=True),
        _c("responsibilities", T.TEXT, "responsibility,duty,what you will do,what you ll do,what you do,task,key responsibility,aufgabe,deine aufgaben,ihre aufgaben,your role,your mission,your task,day to day,the job", long=True),
        _c("benefits", T.TEXT, "benefit,perk,perks,what we offer,we offer,our offer,leistungen,wir bieten,avantage,perks and benefit,benefit and perks,why join us,job benefit", long=True),
        _c("experience", T.TEXT, "experience,experience requirement,experience required,required experience,year of experience,year experience,work experience,berufserfahrung,expérience,experiencia,min experience,minimum experience,experience level,seniority,seniority level,experience year,level of experience,career level"),
        _c("education", T.TEXT, "education,degree,education requirement,education level,qualification level,ausbildung,formation,minimum education"),
        _c("skills", T.LIST, "skill,technology,tech stack,stack,required skill,key skill,competency,fähigkeit,compétence,tech"),
        _c("tags", T.LIST, "tag,keyword,topic,subject tag,schlagwort"),
        _c("category", T.TEXT, "category,genre,kind,section,job category,product category,article section,occupational category,kategorie,catégorie,categoría,industry,sector,branche"),
        _c("department", T.TEXT, "department,team,division,function,business unit,abteilung,job function,bereich"),
        _c("employment_type", T.TEXT, "employment type,job type,contract type,contract,work type,employment,commitment,working time,anstellungsart,vertragsart,beschäftigungsart,time type,work schedule,type of employment,type of contract,position type,type de contrat,arbeitszeit"),
        _c("remote", T.BOOLEAN, "remote,is remote,work from home,remote status,workplace type,telecommute,remote work,remote ok,remote option,workplace,job location type"),
        _c("image", T.IMAGE, "image,photo,picture,thumbnail,thumb,img,logo,avatar,cover,cover image,image url,image src,poster,bild,foto,photo url,featured image,main image,picture url,hero image", generic=True),
        _c("email", T.EMAIL, "email,e mail,mail,contact email,email address,envelope,courriel,correo"),
        _c("phone", T.PHONE, "phone,telephone,tel,mobile,phone number,telefon,téléphone,teléfono,contact number,telephone number,contact phone,call us"),
        _c("brand", T.TEXT, "brand,manufacturer,maker,marke,marque,marca,hersteller,make", owner=True),
        _c("seller", T.TEXT, "seller,vendor,merchant,sold by,store,shop,verkäufer,offered by", owner=True),
        _c("sku", T.TEXT, "sku,product id,item number,model number,mpn,gtin,gtin13,ean,upc,isbn,part number,reference,ref,job id,requisition id,req id,identifier,article number,product code,reference number,job reference,artikelnummer,item code,catalog number,isbn13,job number,requisition number"),
        _c("id", T.TEXT, "id,uid,uuid,guid,object id"),
        _c("availability", T.TEXT, "availability,stock,in stock,stock status,stock level,verfügbarkeit,disponibilité,disponibilidad,inventory status,instock availability"),
        _c("opening_hours", T.TEXT, "opening hours,hours,business hours,öffnungszeiten,horaires,horario,opening time,hours of operation"),
        _c("duration", T.TEXT, "duration,length,runtime,running time,dauer,durée,duración"),
        _c("contact", T.TEXT, "contact,contact person,contact name,ansprechpartner,point of contact", owner=True),
        _c("language", T.TEXT, "language,sprache,langue,idioma"),
        _c("status", T.TEXT, "status,state of"),
        _c("job_title", T.TEXT, "occupation,profession,current position"),
        # Markets
        _c("symbol", T.TEXT, "symbol,ticker,ticker symbol,stock symbol,trading symbol,scrip code,scrip,nse code,bse code,nse symbol,security code,instrument,contract code"),
        _c("isin", T.TEXT, "isin,isin code,cusip,sedol"),
        _c("last_price", T.NUMBER, "last price,ltp,last traded price,last trade,latest price,cmp,current market price,last sale,market price,regular market price,price last,share price,stock price,spot price,last close price,settlement price,settle"),
        _c("change", T.NUMBER, "net change,price change,change value,absolute change,day change,point change,regular market change,change point,change abs"),
        _c("change_percent", T.NUMBER, "percent change,change percent,percent chg,chg percent,pct change,change pct,pct chg,chg pct,change in percent,p change,net change percent,day change percent,1d percent,24h percent,percent change 1d,percent change 24h,regular market change percent,change percentage,percentage change,1 day change,price change percentage 24h"),
        _c("volume", T.NUMBER, "volume,trading volume,traded volume,total volume,share volume,share traded,no of share traded,total traded quantity,traded quantity,volume 24h,24h volume,regular market volume"),
        _c("average_volume", T.NUMBER, "average volume,avg volume,avg vol,average daily volume,3 month average volume"),
        _c("turnover", T.NUMBER, "turnover,traded value,value traded,total traded value,turnover cr"),
        _c("market_cap", T.NUMBER, "market cap,mkt cap,m cap,mcap,market capitalization,market capitalisation,mar cap,market value,cap"),
        _c("open_price", T.NUMBER, "open price,opening price,today open,day open,regular market open,price open"),
        _c("high_price", T.NUMBER, "high price,day high,today high,intraday high,regular market day high,24h high"),
        _c("low_price", T.NUMBER, "low price,day low,today low,intraday low,regular market day low,24h low"),
        _c("close_price", T.NUMBER, "close price,closing price,adj close,adjusted close"),
        _c("previous_close", T.NUMBER, "previous close,prev close,prev close price,previous closing price,previous day close,yesterday close,regular market previous close"),
        _c("high_52w", T.NUMBER, "52 week high,52w high,52 wk high,52wh,year high,yearly high,fifty two week high,1 year high,52 w high"),
        _c("low_52w", T.NUMBER, "52 week low,52w low,52 wk low,52wl,year low,yearly low,fifty two week low,1 year low,52 w low"),
        _c("pe_ratio", T.NUMBER, "pe ratio,p e,p e ratio,pe,price earning,price to earning,price earning ratio,price to earning ratio,stock p e,trailing pe,pe ttm,p e ttm"),
        _c("pb_ratio", T.NUMBER, "pb ratio,p b,p b ratio,price to book,price to book value"),
        _c("eps", T.NUMBER, "eps,earning per share,eps ttm,diluted eps"),
        _c("dividend_yield", T.NUMBER, "dividend yield,div yield,yield percent,dividend yield percent,fwd dividend yield"),
        _c("bid", T.NUMBER, "bid,bid price,best bid"),
        _c("ask", T.NUMBER, "ask,ask price,best ask,offer price"),
        _c("nav", T.NUMBER, "nav,net asset value"),
        _c("aum", T.NUMBER, "aum,asset under management,fund size,net asset,total asset"),
        _c("expense_ratio", T.NUMBER, "expense ratio,ter,total expense ratio"),
        _c("coupon", T.NUMBER, "coupon,coupon rate,interest rate"),
        _c("bond_yield", T.NUMBER, "yield to maturity,ytm,high yield"),
        _c("maturity", T.DATE, "maturity,maturity date"),
    )
}  # fmt: skip

# Words that say something only in a label or a key. As class names they are layout, not meaning.
_LABEL_ONLY = frozenset(
    [
        "content",
        "body",
        "text",
        "detail",
        "about",
        "by",
        "when",
        "where",
        "section",
        "link",
        "start",
        "end",
        "until",
        "area",
        "apply",
        "where",
        "contact",
        "shop",
        "store",
        "make",
        "kind",
        "team",
        "function",
        "length",
        "level",
        "call",
        "place",
        "office",
        "tech",
        "stack",
        "state",
        "land",
        "employment",
        "contract",
        "duty",
        "task",
        "technology",
        "released",
        "expire",
        "created",
        "pay",
        "business",
        "firm",
        "firma",
        "score",
        "vote",
    ]
) | {
    "heading",
    "in stock",
    "you have",
    "the job",
    "the role",
    "hours",
    "status",
    "mail",
    "id",
    "img",
    "picture",
    "href",
    "url",
    "mobile",
    "ort",
}

# The same word can mean something else depending on what the records are.
_FAMILY_PHRASES: dict[str, dict[str, str]] = {
    "job": {"position": "title", "role": "title", "vacancy": "title", "opening": "title", "job": "title", "opportunity": "title", "job opening": "title", "type": "employment_type", "office": "location", "job name": "title", "stelle": "title", "job url": "url", "job link": "url", "client": "company", "level": "experience", "job summary": "description", "schedule": "employment_type", "post": "title", "poste": "title", "puesto": "title", "shop": "company", "store": "company"},
    "product": {"product": "title", "item": "title", "model": "title", "type": "category", "product url": "url", "product link": "url", "id": "sku", "code": "sku"},
    "event": {"event": "title", "date": "start_date", "event name": "title", "organizer": "company", "event url": "url"},
    "person": {"person": "title", "member": "title", "employee": "title", "job title": "job_title", "title": "job_title", "position": "job_title", "role": "job_title", "name": "title"},
    "organization": {"company": "title", "company name": "title", "business": "title", "business name": "title", "organization": "title", "store": "title", "restaurant": "title", "shop": "title", "type": "category", "url": "url", "employer": "title", "firm": "title", "vendor": "title"},
    "article": {"article": "title", "post": "title", "story": "title", "article url": "url", "date": "date_posted", "blog post": "title", "article title": "title"},
    "book": {"book": "title", "book title": "title", "writer": "author"},
    "review": {"review": "description", "comment": "description", "text": "description", "review text": "description", "name": "author", "user": "author", "reviewer name": "author", "customer": "author", "username": "author", "date": "date_posted", "review date": "date_posted", "review title": "title"},
    "property": {"property": "title", "listing": "title", "rent": "price", "type": "category", "price": "price"},
    "security": {
        "stock": "title", "share": "title", "company": "title", "company name": "title", "security": "title", "security name": "title", "stock name": "title", "instrument name": "title", "scheme name": "title", "fund name": "title",
        "fund": "title", "scheme": "title", "coin": "title", "index": "title", "pair": "symbol", "currency pair": "symbol", "currency": "title", "commodity": "title", "metal": "title", "contract": "title", "code": "symbol", "etf": "title",
        "price": "last_price", "current price": "last_price", "last": "last_price", "value": "last_price", "rate": "last_price", "trade": "last_price", "latest": "last_price", "change": "change", "chg": "change", "net": "change", "vol": "volume", "volume": "volume",
        "quantity": "volume", "qty": "volume", "open": "open_price", "high": "high_price", "low": "low_price", "close": "close_price", "prev": "previous_close", "prior": "previous_close", "previous": "previous_close", "prior settle": "previous_close",
        "yield": "dividend_yield", "offer": "ask", "sector": "category", "industry": "category", "time": "date", "price currency": "currency",
        "percent": "change_percent", "24h": "change_percent", "1d": "change_percent", "1 day": "change_percent", "chg percent 1d": "change_percent",
    },
}  # fmt: skip

_FAMILY_WORDS: dict[str, str] = {
    "job": "job opening vacancy career position role employment internship recruitment requisition posting opportunity stelle",
    "book": "book novel title ebook",
    "product": "product item good article_no phone laptop car vehicle deal offer sku gadget merchandise shoe toy wine",
    "event": "event concert meetup conference webinar show gig festival workshop screening",
    "person": "person people employee member staff speaker doctor lawyer attorney agent contact professor teacher player author profile physician",
    "organization": "company organization organisation business restaurant store shop hotel supplier vendor school university hospital clinic dealer place agency brand startup bar cafe venue exhibitor sponsor charity",
    "article": "article post news story blog press release",
    "review": "review comment testimonial feedback rating opinion",
    "property": "property apartment house flat rental home estate condo villa",
    "security": "stock share equity ticker security fund etf coin crypto cryptocurrency token index commodity future bond forex currency instrument treasury symbol metal",
}  # fmt: skip
_NO_WORDS: frozenset[str] = frozenset()
_ENTITY_WORDS = {family: frozenset(words.split()) for family, words in _FAMILY_WORDS.items()}
_FAMILY_OF = {word: family for family, words in _FAMILY_WORDS.items() for word in reversed(words.split())}
FAMILY_OF_TYPE: dict[str, str] = {
    "jobposting": "job", "product": "product", "productgroup": "product", "individualproduct": "product", "vehicle": "product", "car": "product", "offer": "product", "book": "book", "event": "event",
    "person": "person", "organization": "organization", "corporation": "organization", "localbusiness": "organization", "restaurant": "organization", "store": "organization", "hotel": "organization", "place": "organization",
    "ngo": "organization", "article": "article", "newsarticle": "article", "blogposting": "article", "techarticle": "article", "scholarlyarticle": "article", "reportagenewsarticle": "article",
    "review": "review", "comment": "review", "userreview": "review", "criticreview": "review", "apartment": "property", "house": "property", "residence": "property", "singlefamilyresidence": "property", "realestatelisting": "property", "accommodation": "property",
}  # fmt: skip
_SECURITY_CONCEPTS = frozenset(
    [
        "symbol",
        "isin",
        "last_price",
        "change_percent",
        "volume",
        "market_cap",
        "pe_ratio",
        "eps",
        "previous_close",
        "high_52w",
        "low_52w",
        "nav",
        "aum",
        "bid",
        "ask",
    ]
)
_COMPATIBLE = {frozenset(("product", "book")), frozenset(("product", "property"))}

_FILLER = frozenset(
    [
        "if",
        "available",
        "when",
        "any",
        "optional",
        "required",
        "requirement",
        "detail",
        "info",
        "information",
        "the",
        "of",
        "a",
        "an",
        "for",
        "all",
        "each",
        "per",
        "and",
        "or",
        "text",
        "value",
        "field",
        "data",
        "name",
        "type",
        "number",
        "exact",
        "full",
        "list",
        "expression",
    ]
)
NEUTRAL = frozenset(
    [
        "item",
        "card",
        "list",
        "listing",
        "entry",
        "field",
        "value",
        "text",
        "data",
        "info",
        "information",
        "detail",
        "meta",
        "wrapper",
        "wrap",
        "container",
        "content",
        "box",
        "block",
        "row",
        "col",
        "column",
        "cell",
        "inner",
        "outer",
        "group",
        "element",
        "el",
        "main",
        "primary",
        "secondary",
        "the",
        "of",
        "a",
        "an",
        "this",
        "our",
        "your",
        "result",
        "search",
        "view",
        "teaser",
        "tile",
        "summary",
        "display",
        "show",
        "page",
        "single",
        "post",
        "small",
        "large",
        "big",
        "sm",
        "md",
        "lg",
        "xl",
        "top",
        "bottom",
        "left",
        "right",
        "header",
        "body",
        "footer",
        "section",
        "area",
        "label",
        "title",
        "name",
        "span",
        "div",
        "link",
        "icon",
        "full",
        "short",
        "current",
        "base",
        "core",
        "average",
        "avg",
        "total",
        "public",
        "primary",
        "offer",
        "pricing",
        "component",
        "module",
        "widget",
        "ui",
        "props",
        "property",
        "attribute",
        "node",
        "object",
        "record",
        "model",
        "x",
        "s",
        "total",
        "test",
        "testid",
        "qa",
        "cy",
    ]
)

# Different concepts that still answer for each other, with how much to trust it.
_NEAR: dict[frozenset[str], float] = {
    frozenset(pair): weight
    for pair, weight in (
        (("date", "date_posted"), 0.85), (("date", "start_date"), 0.8), (("date", "date_modified"), 0.45), (("location", "address"), 0.75), (("location", "country"), 0.5), (("location", "region"), 0.55),
        (("company", "brand"), 0.4), (("company", "seller"), 0.45), (("brand", "seller"), 0.35), (("category", "tags"), 0.55), (("skills", "tags"), 0.6), (("category", "department"), 0.6), (("sku", "id"), 0.7),
        (("experience", "requirements"), 0.45), (("education", "requirements"), 0.35), (("skills", "requirements"), 0.35), (("remote", "location"), 0.3), (("website", "url"), 0.3), (("rating", "reviews"), 0.3),
        (("review_count", "reviews"), 0.6), (("application_url", "url"), 0.5), (("contact", "author"), 0.3), (("description", "responsibilities"), 0.4), (("date_posted", "date_modified"), 0.35), (("price", "last_price"), 0.85), (("last_price", "close_price"), 0.7), (("last_price", "nav"), 0.5), (("title", "symbol"), 0.35), (("symbol", "id"), 0.3), (("volume", "turnover"), 0.3), (("close_price", "previous_close"), 0.4), (("dividend_yield", "bond_yield"), 0.5),
    )
}  # fmt: skip


def _table(phrases: dict[str, str]) -> dict[tuple[str, ...], str]:
    return {tokens(phrase): concept for phrase, concept in phrases.items()}


_BASE_TABLE = _table({phrase: concept.name for concept in CONCEPTS.values() for phrase in concept.phrases})
_TABLES = {family: {**_BASE_TABLE, **_table(extra)} for family, extra in _FAMILY_PHRASES.items()}
_LABEL_ONLY_KEYS = {tokens(phrase) for phrase in _LABEL_ONLY}
_FAMILY_KEYS = {
    family: set(_table(extra)) - {("position",), ("role",)} for family, extra in _FAMILY_PHRASES.items()
}
_LONGEST = max(len(key) for key in _BASE_TABLE)
_ATTRIBUTES = frozenset(
    {"url", "website", "image", "email", "phone", "description", "id", "rating", "review_count"}
)


@dataclass(frozen=True, slots=True)
class Ident:
    """What a name was understood as."""

    words: tuple[str, ...]
    concept: str | None = None
    owner: str | None = None  # "company" in "company_url"
    rest: tuple[str, ...] = ()  # meaningful words the concept doesn't cover, "shipping" in "shipping_cost"


def family_of(entity: str) -> str | None:
    """The kind of record an entity name describes: "software_job_openings" -> job."""
    for word in reversed(tokens(entity)):
        if word in _FAMILY_OF:
            return _FAMILY_OF[word]
    return None


def families_match(left: str | None, right: str | None) -> bool:
    return left is None or right is None or left == right or frozenset((left, right)) in _COMPATIBLE


@lru_cache(maxsize=32768)
def identify(words: tuple[str, ...], family: str | None = None, as_class: bool = False) -> Ident:
    """Find the concept a sequence of words stands for. The last one wins: "company location" is a location."""
    if not words or len(words) > 9:
        return Ident(words[:9])
    table = _TABLES.get(family or "", _BASE_TABLE)
    whole = table.get(words)
    if whole and not (
        as_class and (words in _LABEL_ONLY_KEYS or words in _FAMILY_KEYS.get(family or "", ()))
    ):
        return Ident(words, whole)
    spans: list[tuple[str, int, int]] = []
    position = 0
    while position < len(words):
        for length in range(min(_LONGEST, len(words) - position), 0, -1):
            key = words[position : position + length]
            concept = table.get(key)
            if concept and not (
                as_class and (key in _LABEL_ONLY_KEYS or key in _FAMILY_KEYS.get(family or "", ()))
            ):
                spans.append((concept, position, position + length))
                position += length
                break
        else:
            position += 1
    if not spans:
        return Ident(words, None, None, tuple(word for word in words if word not in NEUTRAL))
    head = spans[-1][0]
    owner = None
    for concept, _, _ in reversed(spans[:-1]):
        known = CONCEPTS.get(concept)
        if not known or concept == head:
            continue
        if known.owner:
            if head == "title":  # "company name", "author title"
                head = concept
            elif head in _ATTRIBUTES:
                owner = concept
            break
        if head in ("title", "description", "url") and not known.generic and family != "person":
            if head == "title":  # "location name", "category title"
                head = concept
            break
    covered = {index for _, first, last in spans for index in range(first, last)}
    entity = _ENTITY_WORDS.get(family or "", _NO_WORDS)
    rest = tuple(
        word
        for index, word in enumerate(words)
        if index not in covered and word not in NEUTRAL and word not in entity
    )
    return Ident(words, head, owner, rest)


def family_of_words(words: tuple[str, ...]) -> str | None:
    """The family a field name hints at: "job_title" -> job. A bare "title" or "company" hints at nothing."""
    if len(words) > 1 and words[0] in ("stock", "fund", "coin", "share", "crypto"):
        return "security"
    if _BASE_TABLE.get(words) in _SECURITY_CONCEPTS:
        return "security"
    return (
        _FAMILY_OF.get(words[0])
        if len(words) > 1
        and words[0]
        in ("job", "product", "book", "event", "article", "property", "employee", "restaurant", "review")
        else None
    )


def core_words(words: tuple[str, ...]) -> tuple[str, ...]:
    """A field name without filler: ("salary", "if", "available") -> ("salary",)."""
    kept = tuple(word for word in words if word not in _FILLER)
    return kept or words


def nearness(left: str, right: str) -> float:
    return 1.0 if left == right else _NEAR.get(frozenset((left, right)), 0.0)
