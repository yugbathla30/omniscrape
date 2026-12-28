"""What the rules planner knows about records, fields and English word forms. Data first, a few helpers after."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from omniscrape.contracts import DataType
from omniscrape.enums import FieldType


def _split(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class Entity:
    name: str
    phrases: tuple[str, ...]  # singular, as people write them
    fields: tuple[str, ...]  # used when no fields are named
    identity: tuple[str, ...]  # the first one names the record
    hints: tuple[str, ...] = ()  # words in addresses and link texts, besides the phrases
    place: str | None = None  # the fields that answer "in Berlin", "under 50 euros" and "since May"
    money: str | None = None
    date: str | None = None
    data_type: DataType | None = None  # an extractor of its own handles it, so a schema is optional
    covered: tuple[str, ...] = ()  # fields that extractor returns anyway


def _entity(name: str, phrases: str, fields: str, identity: str, hints: str = "", **kwargs) -> Entity:
    return Entity(name, _split(phrases), _split(fields), _split(identity), _split(hints), **kwargs)


ENTITIES: tuple[Entity, ...] = (
    _entity(
        "job_opening",
        "job opening, job, job posting, job listing, job offer, job ad, job advert, job vacancy, vacancy, opening, open position, position, open role, role, career opportunity, career, internship, employment opportunity, hiring position, work opportunity",
        "job_title, company, location, salary, posted_date, application_url",
        "job_title, company, location",
        "job, jobs, career, careers, opening, openings, position, positions, vacancy, vacancies, hiring, join-us, work-with-us",
        place="location", money="salary", date="posted_date",
    ),
    _entity(
        "product",
        "product, item for sale, sku, shop item, store item, merchandise, good, article for sale, gadget, laptop, phone model, smartphone, shoe, sneaker, toy, garment, dress, shirt, appliance, accessory, part number, spare part",
        "name, price, description, image, url",
        "name, brand",
        "product, products, shop, store, catalog, catalogue, category, item, collection",
        money="price", date="release_date",
    ),
    _entity(
        "article",
        "article, news, news article, news story, blog post, blog article, blog entry, blog, post, story, press release, editorial, column, publication, tutorial, guide, case study, essay, news item, newsletter, documentation, documentation page, wiki page, help page",
        "title, author, published_date, text, url",
        "title, url",
        "article, articles, news, blog, post, posts, story, stories, press",
        date="published_date", data_type="articles",
        covered=_split("title, headline, author, byline, date, published_date, publish_date, publication_date, date_published, text, body, content, full_text, article_text, summary, description, excerpt, url, link, language, site_name, tags, categories, image"),
    ),
    _entity(
        "review",
        "review, customer review, user review, product review, testimonial, customer feedback, feedback",
        "author, rating, text, date",
        "text, author",
        "review, reviews, rating, ratings, testimonial, testimonials, feedback",
        date="date", data_type="comments",
        covered=_split("author, reviewer, reviewer_name, rating, stars, text, review_text, comment, body, content, date, review_date, title"),
    ),
    _entity(
        "comment",
        "comment, user comment, public comment, reply, discussion, forum post, forum thread, thread, message, discussion thread",
        "author, text, date",
        "text, author",
        "comment, comments, discussion, forum, thread, threads, topic",
        date="date", data_type="comments",
        covered=_split("author, commenter, username, text, comment, comment_text, body, content, date, comment_date, likes, votes"),
    ),
    _entity(
        "event",
        "event, conference, concert, meetup, workshop, webinar, show, festival, exhibition, seminar, performance, gig, match, fixture, tournament, screening",
        "name, start_date, location, description, url",
        "name, start_date, location",
        "event, events, calendar, agenda, schedule, whats-on, programme, program",
        place="location", money="price", date="start_date",
    ),
    _entity(
        "property",
        "property, real estate listing, property listing, apartment, flat, house, home for sale, home, condo, rental, villa, studio apartment, room for rent, office space, plot, vacation rental, holiday home",
        "title, price, address, bedrooms, bathrooms, area, url",
        "title, address",
        "property, properties, listing, listings, real-estate, for-sale, for-rent, rent, homes, apartments",
        place="address", money="price", date="available_from",
    ),
    _entity(
        "hotel", "hotel, hostel, resort, accommodation, bed and breakfast, guesthouse, motel, lodging, airbnb",
        "name, location, price, rating, url", "name, location", "hotel, hotels, accommodation, rooms, stay",
        place="location", money="price",
    ),
    _entity(
        "restaurant", "restaurant, cafe, bar, pub, eatery, diner, coffee shop, bistro, food truck",
        "name, address, phone, cuisine, rating, url", "name, address", "restaurant, restaurants, dining, food, eat",
        place="address", money="price_range",
    ),
    _entity("menu_item", "menu item, dish, menu, meal, food item, drink, beverage", "name, description, price", "name", "menu, menus, food, drinks", money="price"),
    _entity(
        "recipe", "recipe, cooking recipe", "name, ingredients, instructions, prep_time, cook_time, servings, image", "name",
        "recipe, recipes, cooking, food",
    ),
    _entity("book", "book, ebook, audiobook, novel, textbook", "title, author, price, rating, isbn, url", "title, author", "book, books, catalogue, catalog, title", money="price", date="published_date"),
    _entity("movie", "movie, film, tv show, tv series, series, anime, documentary", "title, release_date, director, rating, genres, url", "title, release_date", "movie, movies, film, films, title, show, shows", date="release_date"),
    _entity("podcast_episode", "podcast episode, episode, podcast", "title, published_date, duration, description, audio_url", "title, published_date", "podcast, podcasts, episode, episodes", date="published_date"),
    _entity("song", "song, track, album, single, playlist", "title, artist, duration, release_date", "title, artist", "song, songs, music, track, album, albums", date="release_date"),
    _entity("game", "game, video game, board game", "title, price, release_date, rating, url", "title", "game, games", money="price", date="release_date"),
    _entity("app", "app, mobile app, application software, plugin, extension, add-on, software product, software package, software tool, tool", "name, developer, rating, price, description, url", "name", "app, apps, plugin, plugins, extension, extensions, tools", money="price"),
    _entity(
        "person",
        "person, people, team member, staff member, staff, employee, everyone, everybody, team, speaker, member, faculty member, faculty, professor, teacher, doctor, dentist, lawyer, attorney, agent, consultant, founder, leader, executive, board member, player, athlete, actor, artist, contributor, researcher, therapist, politician, candidate, user, profile, customer, freelancer",
        "name, role, email, phone, profile_url",
        "name, role",
        "team, people, staff, about, member, members, directory, faculty, speakers, profile",
        place="location",
    ),
    _entity(
        "company",
        "company, business, firm, startup, organization, organisation, supplier, vendor, manufacturer, partner, agency, exhibitor, sponsor, contractor, retailer, dealer, client, investor, nonprofit, charity",
        "name, website, description, location, email, phone",
        "name, website",
        "company, companies, directory, business, members, partners, vendors, suppliers",
        place="location",
    ),
    _entity("store_location", "store location, branch, office location, office, shop location, location, atm, showroom, warehouse, clinic, hospital, pharmacy, gym, museum, park", "name, address, phone, opening_hours", "name, address", "location, locations, stores, branches, store-locator, find-us, offices", place="address"),
    _entity("contact", "contact, contact detail, contact information, contact info, contact person", "name, email, phone, address", "email, phone", "contact, contacts, contact-us, about, impressum, imprint, team, support"),
    _entity("course", "course, class, lesson, online course, training, program, degree, bootcamp, curriculum", "title, instructor, price, duration, start_date, url", "title, instructor", "course, courses, class, classes, training, programs, learn", money="price", date="start_date"),
    _entity("vehicle", "vehicle, car, motorcycle, truck, used car, van, boat, bike, bicycle, motorbike", "title, price, year, mileage, location, url", "title, year", "car, cars, vehicle, vehicles, inventory, used, listing", place="location", money="price", date="year"),
    _entity("paper", "paper, research paper, scientific paper, study, journal article, preprint, academic paper, thesis", "title, authors, published_date, abstract, doi, url", "title, authors", "paper, papers, publication, publications, research, abstract, article", date="published_date"),
    _entity("repository", "repository, repo, github repository, open source project, code repository", "name, description, stars, language, url", "name", "repository, repositories, repo, repos, projects"),
    _entity("project", "project, case, portfolio item, work sample", "name, description, client, url", "name", "project, projects, portfolio, work, case-studies"),
    _entity("faq", "faq, frequently asked question, question, help article, q&a, question and answer, question answer pair", "question, answer", "question", "faq, faqs, help, support, questions, knowledge-base"),
    _entity("quote", "quote, quotation, saying", "text, author, tags", "text, author", "quote, quotes, author, tag"),
    _entity("package", "package, software package, python package, npm package, library, module, crate, gem, open source project", "name, version, summary, author, license, release_date, url", "name", "package, packages, project, projects, library, libraries, crates, gems"),
    _entity("plan", "pricing plan, plan, subscription plan, subscription, tier, pricing tier, pricing package", "name, price, features", "name", "pricing, plans, price, subscription", money="price"),
    _entity("service", "service, service offering, offering", "name, description, price, url", "name", "service, services, solutions, what-we-do", money="price"),
    _entity("deal", "deal, coupon, discount code, voucher, promotion, promo code, special offer, offer, sale", "title, code, discount, expiry_date, url", "title, code", "deal, deals, coupon, coupons, offers, sale, promo", money="price", date="expiry_date"),
    _entity("flight", "flight, train, bus route, ferry, connection, train connection", "departure, destination, departure_time, airline, price", "departure, destination, departure_time", "flight, flights, travel, routes, timetable, schedule", money="price", date="date"),
    _entity("tour", "tour, trip, holiday package, travel package, excursion, cruise", "name, destination, price, duration, start_date, url", "name, start_date", "tour, tours, trip, trips, travel, packages", money="price", date="start_date"),
    _entity("tender", "tender, grant, funding opportunity, contract notice, rfp, procurement notice, scholarship, competition", "title, organization, deadline, amount, url", "title, organization", "tender, tenders, grant, grants, funding, procurement, opportunities", money="amount", date="deadline"),
    _entity("stock", "stock price, share price, cryptocurrency, coin, crypto, crypto price, coin price, cryptocurrency price, crypto coin, stock quote, ticker, fund", "symbol, name, price, change", "name, symbol", "stocks, market, markets, quotes, coins, currencies, prices", money="price"),
    _entity("category", "category, department, product category, topic, section", "name, url", "name, url", "category, categories, department, topics"),
    _entity("link", "link, hyperlink, url, internal link, external link, web address", "text, url", "url", ""),
    _entity("page", "page title, page heading, headings, meta description, canonical url, page metadata, seo metadata, seo data, meta tag, heading, title tag, web page title", "page_title, meta_description, canonical_url, h1", "canonical_url, page_title", ""),
    _entity("listing", "listing, classified ad, classified, ad, advert", "title, price, location, description, url", "title, url", "listing, listings, classifieds, ads", place="location", money="price", date="posted_date"),
    _entity("item", "item, entry, record, result, search result, card, row", "name, description, url", "name", "", money="price", date="date", place="location"),
)  # fmt: skip

ENTITY_BY_NAME = {entity.name: entity for entity in ENTITIES}

# Records that also have a schema.org type sites commonly publish.
SCHEMA_ORG = frozenset(
    _split(
        "job_opening, product, article, review, event, property, hotel, restaurant, menu_item, recipe, book, movie, podcast_episode, song, game, app, person, company, store_location, course, vehicle, paper, faq, deal, contact"
    )
)

# Words for whole kinds of content. A dedicated bot or extractor returns these without a schema.
KINDS: dict[DataType, tuple[str, ...]] = {
    "media": _split(
        "image, image url, image link, image file, image address, video url, video link, video file, photo url, photo, picture, photograph, video, audio, audio file, media, media file, thumbnail, gallery, logo, icon, illustration, infographic, clip, graphic, sound file, mp3, mp4, jpg, png, gif, podcast audio, video caption, transcript, subtitle"
    ),
    "documents": _split(
        "pdf, document, doc, pdf file, pdf document, docx, word document, word file, excel file, excel sheet, spreadsheet, xlsx, csv file, csv, powerpoint, pptx, slide deck, presentation, slide, report file, file, attachment, download, downloadable file, whitepaper, brochure, datasheet, manual, annual report, report, ebook pdf, markdown file, text file"
    ),
    "tables": _split(
        "table, data table, html table, tabular data, exchange rate, league table, standings, price list, statistics table"
    ),
    "structured": _split(
        "json-ld, json ld, jsonld, schema.org, schema.org data, schema.org markup, structured data, microdata, rdfa, opengraph, open graph, open graph tag, opengraph tag, og tag, structured metadata, embedded json, rich snippet"
    ),
    "api": _split(
        "api, json api, rest api, public api, api endpoint, json endpoint, endpoint, json feed, rss feed, rss, atom feed, xml feed, feed, graphql, graphql api, json data, xml data, xml, json, api data, api response, open api, openapi"
    ),
}
KIND_HINTS: dict[DataType, tuple[str, ...]] = {
    "media": _split("gallery, image, images, photo, photos, video, videos, media"),
    "documents": _split(
        "document, documents, download, downloads, pdf, file, files, report, reports, docs, publications, resources"
    ),
    "tables": _split("table, tables, data, statistics"),
    "api": _split("api, feed, json, rss"),
}
TABLES_COVERED = frozenset(
    _split(
        "header_row, header, headers, column_name, column_header, rows, row, columns, column, caption, title, cells, cell, data, values, value"
    )
)
MEDIA_COVERED = frozenset(
    _split(
        "alt_text, alt, caption, captions, filename, file_name, url, image_url, video_url, src, link, title, width, height, size, dimension, dimensions, format, type, file_size, duration, transcript, source, page_url, source_page, metadata, exif, exif_data, description, image, thumbnail"
    )
)
DOCUMENT_COVERED = frozenset(
    _split(
        "title, name, author, url, link, date, filename, file_name, file_size, size, page_count, pages, number_of_pages, text, content, full_text, tables, table, metadata, type, format, created_date, modified_date"
    )
)

# --------------------------------------------------------------------------- fields

ALIASES: dict[str, str] = {
    "dayopen": "open",  # see name_market_terms()
    "e_mail": "email", "mail": "email", "email_address": "email", "mail_address": "email", "e_mail_address": "email", "contact_email": "email",
    "phone_number": "phone", "telephone": "phone", "telephone_number": "phone", "tel": "phone", "phone_no": "phone", "mobile": "phone", "mobile_number": "phone", "contact_number": "phone", "cell_phone": "phone",
    "meta_title": "page_title", "title_tag": "page_title", "seo_title": "page_title", "meta_desc": "meta_description", "h1_heading": "h1", "h1_tag": "h1", "h1_title": "h1",
    "link": "url", "hyperlink": "url", "href": "url", "web_address": "url", "page_link": "url", "page_url": "url", "detail_page": "url", "detail_url": "url", "detail_link": "url", "source_url": "url",
    "picture": "image", "photo": "image", "photograph": "image", "main_image": "image", "img": "image", "pic": "image",
    "web_site": "website", "homepage": "website", "website_url": "website", "website_link": "website",
    "desc": "description", "cost": "price", "pricing": "price", "qty": "quantity", "addr": "address", "star_rating": "rating", "ratings": "rating",
    "published": "published_date", "date_published": "published_date", "publish_date": "published_date", "publication_date": "published_date", "publishing_date": "published_date",
    "posted": "posted_date", "date_posted": "posted_date", "posting_date": "posted_date", "post_date": "posted_date",
    "apply_url": "application_url", "apply_link": "application_url", "application_link": "application_url", "link_to_apply": "application_url", "url_to_apply": "application_url",
    "opening_time": "opening_hours", "hour": "opening_hours", "business_hours": "opening_hours", "open_hours": "opening_hours",
    "review_count": "review_count", "reviews_count": "review_count", "number_of_reviews": "review_count", "num_reviews": "review_count",
}  # fmt: skip

# One request that stands for several fields.
FIELD_GROUPS: dict[str, tuple[str, ...]] = {
    "contact_detail": ("email", "phone", "address"),
    "contact_details": ("email", "phone", "address"),
    "contact_information": ("email", "phone", "address"),
    "contact_info": ("email", "phone", "address"),
    "contact": ("email", "phone"),
    "contact_data": ("email", "phone", "address"),
}

# Field names people use often. They tell a list of fields from a list of records and are what typos are corrected to.
COMMON_FIELDS: frozenset[str] = frozenset(
    _split(
        "title, name, headline, heading, label, subtitle, description, summary, abstract, excerpt, text, body, content, bio, biography, note, notes, caption, alt text, detail, "
        "price, cost, salary, wage, compensation, fee, rent, discount, shipping cost, currency, amount, budget, revenue, tuition, original price, sale price, list price, price range, "
        "rating, score, rank, stars, votes, likes, views, review count, number of reviews, count, quantity, year, age, "
        "date, time, posted date, publish date, published date, publication date, release date, start date, end date, due date, deadline, expiry date, closing date, created date, updated date, last updated, duration, prep time, cook time, reading time, "
        "url, link, website, application url, application link, apply link, image, photo, picture, thumbnail, logo, image url, video url, audio url, source, "
        "email, email address, phone, phone number, telephone, fax, address, street, city, state, zip code, postal code, country, region, location, venue, latitude, longitude, coordinates, opening hours, "
        "company, company name, employer, brand, manufacturer, seller, vendor, supplier, organizer, organization, department, team, job title, role, position, seniority, employment type, contract type, job type, remote, "
        "experience, experience requirements, experience level, requirements, qualifications, skills, benefits, responsibilities, education, industry, "
        "author, byline, photographer, creator, owner, developer, host, agent, publisher, editor, artist, director, instructor, speaker, host, username, reviewer, "
        "category, tags, keywords, topic, genre, genres, type, language, status, condition, availability, stock, in stock, sku, isbn, ean, upc, gtin, asin, doi, id, code, symbol, model, make, version, license, "
        "size, sizes, color, colour, colors, material, weight, dimensions, width, height, length, area, square footage, bedrooms, bathrooms, beds, baths, rooms, floor, mileage, fuel type, transmission, specifications, specs, features, amenities, "
        "ingredients, instructions, servings, calories, nutrition, cuisine, difficulty, question, answer, mpn, population, capital, revenue, employees, founded, percentage, market cap, change, volume, rate"
    )
)

URL_WORDS = frozenset(
    _split(
        "url, link, href, website, homepage, permalink, webpage, linkedin, twitter, facebook, instagram, github, uri"
    )
)
IMAGE_WORDS = frozenset(
    _split("image, photo, picture, thumbnail, logo, avatar, cover, headshot, icon, screenshot, poster")
)
MONEY_WORDS = frozenset(
    _split(
        "price, cost, salary, wage, compensation, fee, rent, pay, fare, tuition, revenue, budget, amount, msrp, rrp, income, funding, deposit, valuation, turnover, charge, bid, premium, prize, cap, earnings, donation"
    )
)
DATE_WORDS = frozenset(
    _split(
        "date, deadline, birthday, dob, expiry, expiration, expires, published, posted, updated, created, modified, released, datetime, timestamp"
    )
)
NUMBER_WORDS = frozenset(
    _split(
        "rating, score, count, quantity, year, age, votes, vote, likes, like, views, view, stars, star, rooms, bedrooms, bedroom, bathrooms, bathroom, beds, bed, baths, bath, mileage, population, rank, percentage, percent, latitude, longitude, downloads, followers, subscribers, number, calories, servings, capacity, rate, employees, seats, attendees, upvotes, points, shares, goals, wins, losses, pages, citations, floor, odometer"
    )
)
LIST_WORDS = frozenset(
    _split(
        "tags, categories, ingredients, skills, features, benefits, amenities, sizes, colors, colours, languages, keywords, topics, genres, specifications, specs, authors, qualifications, responsibilities, links, highlights, steps, variants, options, technologies, actors, speakers, sponsors, services, facilities, allergens, awards, headings, subjects, materials, artists, images, photos, perks, tools, certifications, hashtags"
    )
)
BOOLEAN_WORDS = frozenset(
    _split(
        "in stock, available, remote, verified, featured, free shipping, sold out, on sale, sponsored, active, is open, organic, vegan, vegetarian, gluten free, furnished, refundable, wheelchair accessible, pet friendly, pets allowed"
    )
)
# Fields whose names contain a word that would mislead the type rules.
TEXT_FIELDS = frozenset(
    _split(
        "price_level, link_text, url_slug, logo_text, image_alt, image_alt_text, image_caption, payment_method, pay_frequency, rate_type, date_range_text, phone_number_type, isbn, serial, contact_name, cover_letter, currency, currency_name, currency_code, age_range, age_rating, year_range, website_name, link_title, image_title, coverage, experience_level"
    )
)
NAME_WORDS = frozenset(_split("name, title, headline, heading, question"))
KEEP_PLURAL = frozenset(
    _split(
        "address, status, news, series, business, species, access, class, process, bus, gas, basis, analysis, canvas, campus, sales, hours, requirements, instructions, dimensions, coordinates, notes, details, facts, stars, votes, likes, views, bedrooms, bathrooms, beds, baths, rooms, servings, calories, employees, terms, pros, cons, reviews, comments, followers, downloads, pages, always, various, previous, contents, headquarters, earnings, points, seats, attendees, upvotes, subscribers, shares, citations, goals, wins, losses, press, express, wireless, odds, atlas, lens, tennis, chess, diagnosis, thesis, crisis, axis, maths, physics, politics, economics, mathematics, electronics, statistics, analytics, logistics, robotics, graphics, genetics, ethics, athletics, aerobics, ceramics"
    )
) | LIST_WORDS  # fmt: skip
_IRREGULAR = {
    "people": "person", "children": "child", "men": "man", "women": "woman", "movies": "movie", "cookies": "cookie", "zombies": "zombie", "series": "series", "criteria": "criterion",
    "media": "media", "data": "data", "ads": "ad", "ids": "id", "curricula": "curriculum", "theses": "thesis", "analyses": "analysis", "matches": "match", "indices": "index", "buses": "bus", "gases": "gas", "statuses": "status",
    "addresses": "address", "businesses": "business", "classes": "class", "houses": "house", "courses": "course", "databases": "database", "cases": "case", "licenses": "license", "releases": "release",
    "warehouses": "warehouse", "leaves": "leaf", "wives": "wife", "knives": "knife", "shelves": "shelf", "shoes": "shoe", "prizes": "prize", "sizes": "size", "faqs": "faq", "menus": "menu", "goods": "good", "caches": "cache", "axes": "axe", "phrases": "phrase",
    "calories": "calorie", "categories": "category", "castles": "castle", "movie": "movie", "ties": "tie", "pies": "pie", "dies": "die",
}  # fmt: skip


@lru_cache(maxsize=4096)
def singular(word: str) -> str:
    """The singular of one lower-case English word, for matching. Words that only look plural stay as they are."""
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if len(word) <= 3 or not word.endswith("s"):
        return word
    if word in KEEP_PLURAL - LIST_WORDS and word not in _FORCE:
        return word
    if word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    if word.endswith(("ches", "shes", "sses", "xes", "zzes", "oes")):
        return word[:-2]
    return word[:-1]


# Plural in a field name, singular when they are the records themselves ("collect all reviews").
_FORCE = frozenset(
    _split(
        "reviews, comments, employees, notes, details, downloads, pages, requirements, stars, votes, likes, views, followers, subscribers, bedrooms, bathrooms, beds, baths, attendees, seats"
    )
)


@lru_cache(maxsize=4096)
def plural(phrase: str) -> str:
    """The plural of a readable phrase: "job opening" -> "job openings"."""
    head, _, last = phrase.rpartition(" ")
    lead = f"{head} " if head else ""
    reverse = {one: many for many, one in _IRREGULAR.items() if one != many}
    if last in reverse:
        return lead + reverse[last]
    if last in ("series", "news", "media", "data", "species") or (
        last in KEEP_PLURAL and singular(last) == last and last.endswith("s") and not last.endswith("ss")
    ):
        return lead + last
    if last.endswith("y") and last[-2:-1] not in "aeiou":
        return f"{lead}{last[:-1]}ies"
    if last.endswith(("s", "x", "z", "ch", "sh")):
        return f"{lead}{last}es"
    return f"{lead}{last}s"


def slug(phrase: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", phrase.lower()).strip("_")


_SPELLINGS = {word: word.upper() for word in _split("url, id, sku, isbn, ean, upc, gtin, asin, doi, faq, vat, api, pdf, h1, mpn, rss, seo, gps, cv, gpu, cpu, ram, tdp, usd, eur, gbp, tv, dob, msrp, abv")} | {
    "imdb": "IMDb", "linkedin": "LinkedIn", "github": "GitHub", "twitter": "Twitter", "facebook": "Facebook", "instagram": "Instagram", "whatsapp": "WhatsApp"
}  # fmt: skip


def readable(name: str) -> str:
    """ "application_url" -> "application URL" """
    return " ".join(_SPELLINGS.get(word, word) for word in name.split("_"))


def join_words(items: list[str], last: str = "and") -> str:
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} {last} {items[-1]}"


_PAY_PERIODS = frozenset(
    _split(
        "hourly, daily, nightly, weekly, monthly, yearly, annual, day, night, room, shipping, rental, freelance"
    )
)


def infer_type(name: str) -> FieldType:
    """The most likely type for a snake_case field name. The last word decides, as in "price currency" or "image url"."""
    words = name.split("_")
    last, phrase = words[-1], name.replace("_", " ")
    if name in TEXT_FIELDS:
        return FieldType.TEXT
    if name.startswith(
        ("number_of_", "years_of_", "num_", "no_of_", "total_number", "count_of", "how_many")
    ) or last in (
        "count",
        "number_of",
    ):
        return FieldType.NUMBER
    if (
        phrase in BOOLEAN_WORDS
        or words[0] in ("is", "has", "whether", "can", "accepts", "allows")
        or (len(words) > 1 and words[-2:] == ["in", "stock"])
    ):
        return FieldType.BOOLEAN
    if "email" in words or "e_mail" in name:
        return FieldType.EMAIL
    if words[-1] in ("phone", "telephone", "mobile", "fax", "whatsapp", "tel", "cell") or any(
        w in words for w in ("phone", "telephone", "fax")
    ):
        return FieldType.PHONE
    if IMAGE_WORDS & set(words) and (
        last in IMAGE_WORDS or last in URL_WORDS or singular(last) in IMAGE_WORDS
    ):
        return FieldType.IMAGE
    if last in LIST_WORDS:
        return FieldType.LIST
    if (
        last in URL_WORDS
        or (last in ("page", "profile", "form") and len(words) > 1 and URL_WORDS & set(words))
        or words[0] in ("url", "link")
    ):
        return FieldType.URL
    if ("year" in words and not MONEY_WORDS & set(words)) or last in (
        "footage",
        "ft",
        "sqft",
        "sqm",
        "feet",
        "m2",
    ):
        return FieldType.NUMBER
    if (
        last in DATE_WORDS
        or "date" in words
        or (last in ("at", "on") and words[0] in DATE_WORDS)
        or (
            words[0] in ("last", "date", "first")
            and last in ("updated", "posted", "published", "modified", "seen", "added")
        )
    ):
        return FieldType.DATE
    if last in (
        "range",
        "estimate",
        "min",
        "max",
        "minimum",
        "maximum",
        "low",
        "high",
        "from",
        "to",
        "night",
        "month",
        "hour",
        "unit",
        "week",
        "day",
        "person",
        "year",
        "sqft",
        "sqm",
    ) and MONEY_WORDS & set(words):
        return FieldType.CURRENCY
    if (
        last in MONEY_WORDS
        or (last == "value" and len(words) > 1)
        or (last == "rate" and _PAY_PERIODS & set(words))
    ):
        return FieldType.CURRENCY
    if last == "number" and len(words) > 1:
        return FieldType.TEXT  # "patent number" is a name made of digits
    if last in NUMBER_WORDS and "text" not in words:
        return FieldType.NUMBER
    return FieldType.TEXT


# --------------------------------------------------------------------------- words with a job in the grammar

FILLER_ADJECTIVES = frozenset(
    _split(
        "publicly, public, listed, available, current, currently, open, existing, visible, individual, different, various, main, full, complete, entire, whole, single, separate, relevant, useful, important, possible, single, displayed, shown, published, active, online, the, a, an, all, every, each, any, these, those, this, that, their, its, our, my, your, his, her, and, other, single, unique, distinct, actual, basic, key, following, please, just, only, latest, recent, newest, new, upcoming, live, of, posted, detailed, raw, clean, structured, accessible, downloadable, embedded, corresponding, respective, associated, related, more, some, many, multiple, several, both, per, web, website, site, no, not, to, in, on, for, from, first, top, best"
    )
)
GENERIC_NOUNS = frozenset(
    _split(
        "data, information, info, detail, content, everything, stuff, thing, page, website, site, web page, webpage, record, entry, result, text, anything, all, it, them, web, material, value, field, attribute, property value, column, list, dictionary, object, line, array, json object, kind, type, way, set, collection, bunch, part, section, area, homepage, home, whole, rest, metadata"
    )
)
