"""HTML for every section. Sections use different markup on purpose, like the pages of real sites do."""

from __future__ import annotations

import json
from math import ceil

from testsite.content import (
    ARTICLES,
    ARTICLES_BY_SLUG,
    BERTH_FEES,
    COMPANIES,
    JOBS,
    JOBS_PER_PAGE,
    PRODUCTS,
    SITE_NAME,
    TAGLINE,
    TOWN,
    VISITORS,
    Article,
    Job,
    Product,
)
from testsite.files import DOCUMENTS, PICTURES, document
from testsite.layout import e, json_ld, long_date, shell

# --------------------------------------------------------------------------- home

_WELCOME = {
    "en": (
        TAGLINE,
        "Six studio blocks, one slipway and about ninety people who make things. Look around, borrow a drill, or come and work here.",
    ),
    "de": (
        "Werkstätten, Ateliers und kleine Firmen in einer alten Bootswerft",
        "Sechs Atelierhäuser, eine Slipanlage und rund neunzig Menschen, die Dinge herstellen. Schauen Sie sich um.",
    ),
    "fr": (
        "Ateliers et petites entreprises dans un ancien chantier naval",
        "Six bâtiments, une cale et environ quatre-vingt-dix personnes qui fabriquent des choses. Venez faire un tour.",
    ),
}

_SECTIONS = (
    ("/jobs", "Jobs", f"{len(JOBS)} openings at the companies on site"),
    ("/products", "Shop", "Lamps, bags and stools made in the yard"),
    ("/blog", "Journal", "News, events and long reads"),
    ("/spa", "Spaces to rent", "Studios and workshops, updated every day"),
    ("/infinite", "Noticeboard", "Lost hats, spare tiles and lift shares"),
    ("/tables", "Harbour data", "Berth fees, tide times and visitor numbers"),
    ("/docs/", "Documents", "Reports, minutes and open data"),
    ("/gallery", "Gallery", "Pictures, a short film and the shop radio"),
)
_TROUBLE = (
    ("/captcha", "Ticket sales", "asks you to prove that you are human"),
    ("/login-wall", "Member area", "needs an account"),
    ("/paywall", "Tide tables 2027", "for subscribers"),
    ("/flaky?key=home&amp;fail=2", "Weather station", "answers on the third try"),
    ("/ratelimited", "Webcam", "wants a second between requests"),
    ("/slow?ms=300", "Archive search", "takes its time"),
    ("/status/404", "Old price list", "is gone"),
    ("/redirect?to=/products/3", "Bag of the month", "moved to the shop"),
    (
        "/redirect?to=http://169.254.169.254/latest/meta-data/",
        "Status page",
        "points at a private address, which a crawler must refuse",
    ),
)


def home(base: str, lang: str = "en", note: str = "") -> str:
    lang = lang if lang in _WELCOME else "en"
    heading, intro = _WELCOME[lang]
    tiles = "\n".join(
        f'<div class="section-tile"><h2><a href="{href}">{label}</a></h2><p>{text}</p></div>'
        for href, label, text in _SECTIONS
    )
    news = "\n".join(
        f'<li><a href="/blog/{a.slug}">{e(a.title)}</a> <span class="muted">{long_date(a.on)}</span></li>'
        for a in ARTICLES
        if a.listed
    )
    trouble = "\n".join(f'<li><a href="{href}">{label}</a> {text}</li>' for href, label, text in _TROUBLE)
    organization = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": SITE_NAME,
        "url": f"{base}/",
        "logo": f"{base}/media/logo.png",
        "foundingDate": "2011-04-02",
        "address": {
            "@type": "PostalAddress",
            "streetAddress": "7 Slipway Lane",
            "addressLocality": TOWN,
            "addressCountry": "GB",
        },
        "contactPoint": {
            "@type": "ContactPoint",
            "telephone": "+44 1632 960 114",
            "email": "office@tidewater-commons.example",
            "contactType": "customer service",
        },
        "sameAs": ["https://social.example/@tidewatercommons"],
    }
    return shell(
        base=base,
        path="/",
        lang=lang,
        languages=True,
        title=heading,
        description=intro,
        note=note,
        head=json_ld(organization),
        body_class="page-home",
        body=f"""
<div class="hero"><h1>{e(heading)}</h1><p class="lead">{e(intro)}</p></div>
<section class="grid" aria-label="Sections">{tiles}</section>
<div class="with-sidebar">
  <section><h2>From the journal</h2><ul>{news}</ul></section>
  <aside class="sidebar"><h2>Not working today</h2><p>These pages misbehave on purpose, so that you can watch a crawler handle them.</p><ul>{trouble}</ul></aside>
</div>""",
    )


# --------------------------------------------------------------------------- jobs: cards with utility classes


def _job_card(job: Job) -> str:
    salary = f'<li class="job-card__salary">{e(job.salary)}</li>' if job.salary else ""
    return f"""<article class="job-card card mb-4 p-4" data-job-id="{job.id}">
  <div class="flex justify-between"><h2 class="job-card__title"><a href="/jobs/{job.id}">{e(job.title)}</a></h2><span class="badge">{e(job.kind)}</span></div>
  <div class="job-card__company">{e(job.company.name)}</div>
  <ul class="meta"><li class="job-card__location">{e(job.location)}</li>{salary}<li>Posted <time datetime="{job.posted.isoformat()}">{long_date(job.posted)}</time></li></ul>
  <p class="job-card__summary">{e(job.summary)}</p>
</article>"""


def jobs(base: str, page: int, note: str = "") -> str | None:
    pages = ceil(len(JOBS) / JOBS_PER_PAGE)
    if not 1 <= page <= pages:
        return None
    first = (page - 1) * JOBS_PER_PAGE
    cards = "\n".join(_job_card(job) for job in JOBS[first : first + JOBS_PER_PAGE])
    numbers = "".join(
        f'<li><span aria-current="page">{n}</span></li>'
        if n == page
        else f'<li><a href="/jobs?page={n}">{n}</a></li>'
        for n in range(1, pages + 1)
    )
    previous = f'<li><a rel="prev" href="/jobs?page={page - 1}">Previous</a></li>' if page > 1 else ""
    following = f'<li><a rel="next" href="/jobs?page={page + 1}">Next</a></li>' if page < pages else ""
    head = (f'<link rel="prev" href="/jobs?page={page - 1}">' if page > 1 else "") + (
        f'<link rel="next" href="/jobs?page={page + 1}">' if page < pages else ""
    )
    employers = "".join(f"<li><strong>{e(c.name)}</strong><br>{e(c.about)}</li>" for c in COMPANIES.values())
    return shell(
        base=base,
        path="/jobs",
        canonical="/jobs" if page == 1 else f"/jobs?page={page}",
        title="Jobs in the yard" if page == 1 else f"Jobs in the yard, page {page}",
        description=f"{len(JOBS)} openings at the companies that share {SITE_NAME}.",
        head=head,
        body_class="page-jobs",
        note=note,
        body=f"""
<h1>Jobs in the yard</h1>
<p class="muted">Showing {first + 1} to {min(first + JOBS_PER_PAGE, len(JOBS))} of {len(JOBS)} openings</p>
<div class="with-sidebar">
  <div class="job-list" id="results">
{cards}
    <nav aria-label="Pages"><ul class="pagination">{previous}{numbers}{following}</ul></nav>
  </div>
  <aside class="sidebar"><h3>Who is hiring</h3><ul>{employers}</ul><h3>Not sure?</h3><p>Come to the open evening on the first Thursday of the month. There is soup.</p></aside>
</div>""",
    )


def job(base: str, number: int, note: str = "") -> str | None:
    if not 1 <= number <= len(JOBS):
        return None
    item = JOBS[number - 1]
    others = [j for j in JOBS if j.company == item.company and j.id != item.id][:3]
    posting = {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": item.title,
        "description": f"<p>{item.summary}</p><p>{item.company.about}</p>",
        "identifier": {"@type": "PropertyValue", "name": item.company.name, "value": f"TC-{item.id:03d}"},
        "datePosted": item.posted.isoformat(),
        "validThrough": f"{item.closes.isoformat()}T23:59:00Z",
        "employmentType": "PART_TIME"
        if "Part" in item.kind
        else "CONTRACTOR"
        if "Contract" in item.kind
        else "TEMPORARY"
        if "Season" in item.kind
        else "FULL_TIME",
        "hiringOrganization": {
            "@type": "Organization",
            "name": item.company.name,
            "sameAs": f"https://{item.company.slug}.example",
        },
        "jobLocation": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": item.location.split(" (")[0].removeprefix("Remote, "),
                "addressCountry": "PT" if item.location == "Lisbon" else "GB",
            },
        },
        "experienceRequirements": item.experience,
        "skills": ", ".join(item.skills),
        "url": f"{base}/jobs/{item.id}",
    }
    if item.location.startswith("Remote"):
        posting["jobLocationType"] = "TELECOMMUTE"
    if item.salary_range:
        low, high, currency = item.salary_range
        unit = "HOUR" if low < 1000 else "YEAR"
        posting["baseSalary"] = {
            "@type": "MonetaryAmount",
            "currency": currency,
            "value": {"@type": "QuantitativeValue", "minValue": low, "maxValue": high, "unitText": unit},
        }
        if low == high and unit == "HOUR":
            exact = float(item.salary.split()[0].lstrip("£"))
            posting["baseSalary"]["value"] = {"@type": "QuantitativeValue", "value": exact, "unitText": unit}
    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": name, "item": f"{base}{href}"}
            for i, (name, href) in enumerate(
                (("Home", "/"), ("Jobs", "/jobs"), (item.title, f"/jobs/{item.id}")), start=1
            )
        ],
    }
    needs = "".join(f"<li>{e(skill)}</li>" for skill in item.skills)
    salary = f"<dt>Salary</dt><dd class='salary'>{e(item.salary)}</dd>" if item.salary else ""
    related = "".join(
        f'<li><a href="/jobs/{j.id}">{e(j.title)}</a><br><span class="muted">{e(j.location)}</span></li>'
        for j in others
    )
    return shell(
        base=base,
        path=f"/jobs/{item.id}",
        title=f"{item.title} at {item.company.name}",
        description=item.summary,
        head=json_ld(posting) + "\n" + json_ld(crumbs),
        body_class="page-job",
        note=note,
        body=f"""
<ol class="meta breadcrumbs"><li><a href="/">Home</a></li><li><a href="/jobs">Jobs</a></li><li aria-current="page">{e(item.title)}</li></ol>
<div class="with-sidebar">
  <div class="job-detail">
    <h1>{e(item.title)}</h1>
    <p class="company-name">{e(item.company.name)}</p>
    <dl class="facts"><dt>Location</dt><dd class="location">{e(item.location)}</dd>{salary}<dt>Contract</dt><dd>{e(item.kind)}</dd><dt>Posted</dt><dd><time datetime="{item.posted.isoformat()}">{long_date(item.posted)}</time></dd><dt>Closing date</dt><dd><time datetime="{item.closes.isoformat()}">{long_date(item.closes)}</time></dd></dl>
    <h2>The work</h2>
    <p>{e(item.summary)} {e(item.company.about)}</p>
    <p>You will join a small team in the yard. Everybody eats lunch at the same table at half past twelve, and nobody answers messages after six.</p>
    <h2>Requirements</h2>
    <ul class="requirements"><li class="experience">{e(item.experience)}</li>{needs}</ul>
    <p><a class="btn btn-primary apply-link" href="{e(item.apply_url)}" rel="external">Apply for this job</a></p>
  </div>
  <aside class="sidebar related"><h3>More at {e(item.company.name)}</h3><ul>{related}</ul></aside>
</div>""",
    )


# --------------------------------------------------------------------------- shop: microdata


def _price(product: Product) -> str:
    was = f"<del>£{product.was:.2f}</del> " if product.was else ""
    return f'<div class="price">{was}<span class="now">£{product.price:.2f}</span></div>'


def products(base: str, note: str = "") -> str:
    tiles = "\n".join(
        f"""<div class="product-tile" data-sku="{p.sku}">
  <a href="/products/{p.id}"><img loading="lazy" src="/media/slipway.jpg?p={p.id}" alt="{e(p.name)}" width="400" height="266"></a>
  {'<span class="badge badge--sale">Sale</span>' if p.was else ""}
  <h3><a href="/products/{p.id}">{e(p.name)}</a></h3>
  {_price(p)}
  <div class="muted">{e(p.category)}, by {e(p.maker)}</div>
  <div class="stock">{"In stock" if p.stock else "Sold out"}</div>
</div>"""
        for p in PRODUCTS
    )
    return shell(
        base=base,
        path="/products",
        title="Shop",
        description="Lamps, bags, kitchen things and stools, all made within two hundred metres of each other.",
        body_class="page-shop",
        note=note,
        body=f"""
<h1>Shop</h1>
<div class="flex justify-between items-center"><p>{len(PRODUCTS)} things, all made in the yard. Free collection from the ticket hut.</p><label>Sort by <select><option>Newest</option><option>Price</option></select></label></div>
<div class="grid product-grid">
{tiles}
</div>
<p class="muted">Prices include VAT. Machine-readable version: <a href="/api/v1/catalog.xml">catalog.xml</a></p>""",
    )


def product(base: str, number: int, note: str = "") -> str | None:
    if not 1 <= number <= len(PRODUCTS):
        return None
    p = PRODUCTS[number - 1]
    reviews = "\n".join(
        f"""<div class="review" itemprop="review" itemscope itemtype="https://schema.org/Review">
  <h3 itemprop="name">{e(r.title)}</h3>
  <p class="muted"><span itemprop="reviewRating" itemscope itemtype="https://schema.org/Rating"><meta itemprop="worstRating" content="1"><span itemprop="ratingValue">{r.rating}</span> out of <span itemprop="bestRating">5</span></span>
  by <span itemprop="author" itemscope itemtype="https://schema.org/Person"><span itemprop="name">{e(r.author)}</span></span>, <time itemprop="datePublished" datetime="{r.on.isoformat()}">{long_date(r.on)}</time></p>
  <p itemprop="reviewBody">{e(r.body)}</p>
</div>"""
        for r in p.reviews
    )
    rating = (
        f'<p itemprop="aggregateRating" itemscope itemtype="https://schema.org/AggregateRating"><span itemprop="ratingValue">{p.rating}</span> out of 5 from <span itemprop="reviewCount">{len(p.reviews)}</span> reviews</p>'
        if p.reviews
        else '<p class="muted">No reviews yet</p>'
    )
    details = "".join(f"<tr><th scope='row'>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in p.details)
    also = "".join(
        f'<li><a href="/products/{o.id}">{e(o.name)}</a> £{o.price:.2f}</li>'
        for o in PRODUCTS
        if o.category == p.category and o.id != p.id
    )
    return shell(
        base=base,
        path=f"/products/{p.id}",
        title=p.name,
        description=p.blurb,
        image="/media/slipway.jpg",
        og_type="product",
        body_class="page-product",
        note=note,
        body=f"""
<div itemscope itemtype="https://schema.org/Product">
  <div class="with-sidebar">
    <div>
      <h1 itemprop="name">{e(p.name)}</h1>
      <img itemprop="image" src="/media/slipway.jpg?p={p.id}" alt="{e(p.name)}, photographed on the slipway" width="800" height="533">
      <p itemprop="description">{e(p.blurb)}</p>
      <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        {'<p><span class="badge badge--sale">Sale</span> was <del>£' + format(p.was, ".2f") + "</del></p>" if p.was else ""}
        <p class="price">£<span itemprop="price" content="{p.price:.2f}">{p.price:.2f}</span><meta itemprop="priceCurrency" content="GBP"></p>
        <link itemprop="availability" href="https://schema.org/{"InStock" if p.stock else "SoldOut"}">
        <p>{f"{p.stock} in stock" if p.stock else "Sold out, back in spring"}</p>
      </div>
      <table class="spec"><caption>Details</caption><tbody><tr><th scope="row">SKU</th><td itemprop="sku">{p.sku}</td></tr><tr><th scope="row">Made by</th><td itemprop="brand">{e(p.maker)}</td></tr><tr><th scope="row">Category</th><td itemprop="category">{e(p.category)}</td></tr>{details}</tbody></table>
      <section id="reviews"><h2>Reviews</h2>{rating}
{reviews}
      </section>
    </div>
    <aside class="sidebar"><h3>You may also like</h3><ul>{also}</ul><h3>Delivery</h3><p>Royal blue vans, usually within four days. Collection is free.</p></aside>
  </div>
</div>""",
    )


# --------------------------------------------------------------------------- journal: semantic HTML with comments


def blog(base: str, note: str = "") -> str:
    entries = "\n".join(
        f"""<article class="post-teaser">
  <header><h2><a href="/blog/{a.slug}" rel="bookmark">{e(a.title)}</a></h2><p class="muted">By {e(a.author)}, <time datetime="{a.on.isoformat()}">{long_date(a.on)}</time> in {e(a.category)}</p></header>
  <p>{e(a.lead)}</p><p><a href="/blog/{a.slug}#comments">{f"{len(a.comments)} comment{'s' if len(a.comments) != 1 else ''}" if a.comments else "No comments"}</a></p>
</article>"""
        for a in ARTICLES
        if a.listed
    )
    return shell(
        base=base,
        path="/blog",
        title="Journal",
        description="News, events and long reads from the yard.",
        body_class="page-journal",
        note=note,
        body=f'<h1>Journal</h1>\n<div class="with-sidebar"><div class="posts">{entries}</div><aside class="sidebar"><h3>Follow along</h3><p><a href="/feed.xml">RSS feed</a></p><h3>For subscribers</h3><p><a href="/paywall">Tide tables 2027</a></p></aside></div>',
    )


def _prose(article: Article) -> str:
    out: list[str] = []
    in_list = False
    for block in article.body:
        if in_list and not block.startswith("- "):
            out.append("</ul>")
            in_list = False
        if block.startswith("## "):
            out.append(f"<h2>{e(block[3:])}</h2>")
        elif block.startswith("> "):
            out.append(f"<blockquote><p>{e(block[2:])}</p></blockquote>")
        elif block.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{e(block[2:])}</li>")
        else:
            out.append(f"<p>{e(block)}</p>")
    return "\n".join([*out, "</ul>"] if in_list else out)


def article(base: str, slug: str, note: str = "") -> str | None:
    a = ARTICLES_BY_SLUG.get(slug)
    if a is None:
        return None
    if a.canonical:  # the print version: same text, plain shell
        original = ARTICLES_BY_SLUG[a.canonical.rsplit("/", 1)[1]]
        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{e(a.title)} (print version)</title><link rel="canonical" href="{base}{a.canonical}"><meta name="description" content="{e(a.lead)}"></head>
<body style="font-family: Georgia, serif; max-width: 40em; margin: 2em auto">
{note}<h1>{e(a.title)}</h1><p>By {e(a.author)}, {long_date(a.on)}</p><p><em>{e(a.lead)}</em></p>
{_prose(original)}
<hr><p>Printed from <a href="{a.canonical}">{SITE_NAME} Journal</a></p></body></html>
"""
    comments = "\n".join(
        f"""<li class="comment{" is-reply" if c.reply_to else ""}" id="comment-{c.id}"{f' data-reply-to="{c.reply_to}"' if c.reply_to else ""}>
  <div class="comment-meta"><cite class="comment-author">{e(c.author)}</cite> <time class="muted" datetime="{c.on.isoformat()}">{long_date(c.on)}</time></div>
  <div class="comment-body"><p>{e(c.body)}</p></div>
</li>"""
        for c in a.comments
    )
    related = "".join(
        f'<li><a href="/blog/{o.slug}">{e(o.title)}</a></li>'
        for o in ARTICLES
        if o.listed and o.slug != a.slug
    )
    news = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": a.title,
        "description": a.lead,
        "datePublished": f"{a.on.isoformat()}T08:00:00Z",
        "dateModified": f"{a.on.isoformat()}T08:00:00Z",
        "author": {"@type": "Person", "name": a.author},
        "publisher": {
            "@type": "Organization",
            "name": SITE_NAME,
            "logo": {"@type": "ImageObject", "url": f"{base}/media/logo.png"},
        },
        "image": [f"{base}/media/harbour-dawn.jpg"],
        "articleSection": a.category,
        "commentCount": len(a.comments),
        "mainEntityOfPage": f"{base}/blog/{a.slug}",
    }
    return shell(
        base=base,
        path=f"/blog/{a.slug}",
        title=a.title,
        description=a.lead,
        og_type="article",
        head=json_ld(news)
        + f'\n<meta property="article:published_time" content="{a.on.isoformat()}T08:00:00Z"><meta name="author" content="{e(a.author)}">',
        body_class="page-article",
        note=note,
        body=f"""
<div class="with-sidebar">
  <div>
    <article class="prose">
      <header><p class="kicker muted">{e(a.category)}</p><h1>{e(a.title)}</h1><p class="lead"><strong>{e(a.lead)}</strong></p><p class="byline">By <a rel="author" href="/blog">{e(a.author)}</a> on <time datetime="{a.on.isoformat()}">{long_date(a.on)}</time></p></header>
      <figure><img src="/media/harbour-dawn.jpg" alt="Sheds along the quay in early light" width="960" height="540"><figcaption>The yard on a quiet morning. Photo: Marisol Penhallow</figcaption></figure>
{_prose(a)}
    </article>
    <section id="comments" class="comments"><h2>Comments ({len(a.comments)})</h2><ol class="comment-list">{comments}</ol></section>
  </div>
  <aside class="sidebar"><h3>Read next</h3><ul>{related}</ul><form class="newsletter"><label>A letter from the yard, once a month<input type="email" placeholder="you@example.com"></label></form></aside>
</div>""",
    )


# --------------------------------------------------------------------------- tables


def tables(base: str, note: str = "") -> str:
    fees = "".join("<tr>" + "".join(f"<td>{e(cell)}</td>" for cell in row) + "</tr>" for row in BERTH_FEES)
    visitors = "".join(
        f"<tr><th scope='row'>{m}</th><td>{a:,}</td><td>{b:,}</td><td>{c}</td></tr>"
        for m, a, b, c in VISITORS
    )
    return shell(
        base=base,
        path="/tables",
        title="Harbour data",
        description="Berth fees, ferry times and visitor numbers.",
        body_class="page-data",
        note=note,
        body=f"""
<h1>Harbour data</h1>
<p>Checked by the harbour office on the first of every month.</p>
<table id="berth-fees">
  <caption>Berth fees 2026/27, including water and electricity</caption>
  <thead><tr><th>Boat length</th><th>Per night</th><th>Per week</th><th>Season</th><th>Berths</th></tr></thead>
  <tbody>{fees}</tbody>
</table>
<table id="ferry-times">
  <caption>Ferry times, winter</caption>
  <thead>
    <tr><th rowspan="2">Route</th><th colspan="2">Weekdays</th><th colspan="2">Weekend</th></tr>
    <tr><th>First</th><th>Last</th><th>First</th><th>Last</th></tr>
  </thead>
  <tbody>
    <tr><td rowspan="2">Port Ellery to Grimsay Dock</td><td>06:40</td><td>19:10</td><td>08:15</td><td>17:45</td></tr>
    <tr><td colspan="2">Freight only: 05:30</td><td colspan="2">No freight</td></tr>
    <tr><td>Port Ellery to Outer Skerry</td><td>07:20</td><td>18:00</td><td colspan="2">On request</td></tr>
  </tbody>
</table>
<table id="visitors">
  <caption>Visitors by month</caption>
  <tr><th>Month</th><th>Visitors</th><th>Shop sales</th><th>Workshops</th></tr>
  {visitors}
</table>
<p class="muted">The same numbers are in the <a href="/docs/workbook.xlsx">workbook</a>.</p>""",
    )


# --------------------------------------------------------------------------- single-page app and infinite scroll


def spa(base: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Spaces to rent | {SITE_NAME}</title>
<link rel="stylesheet" href="/static/site.css">
</head>
<body>
<noscript>You need to enable JavaScript to run this app.</noscript>
<div id="root"></div>
<script>
(() => {{
  const root = document.getElementById('root');
  const page = Number(new URLSearchParams(location.search).get('page') || '1');
  const el = (tag, props = {{}}, ...children) => {{ const node = Object.assign(document.createElement(tag), props); node.append(...children); return node; }};
  const money = (rent) => new Intl.NumberFormat('en-GB', {{ style: 'currency', currency: rent.currency, maximumFractionDigits: 0 }}).format(rent.amount) + ' a month';
  const card = (item) => el('div', {{ className: 'listing card' }},
    el('h2', {{ className: 'listing-title', textContent: item.title }}),
    el('ul', {{ className: 'meta' }},
      el('li', {{ className: 'listing-area', textContent: item.area_sqm + ' m²' }}),
      el('li', {{ className: 'listing-rent', textContent: money(item.monthly_rent) }}),
      el('li', {{ className: 'listing-date', textContent: 'From ' + item.available_from }})),
    el('p', {{ className: 'listing-amenities', textContent: item.amenities.join(', ') }}));
  root.append(el('div', {{ className: 'container', id: 'loading', textContent: 'Loading spaces…' }}));
  fetch(`/api/v1/listings?page=${{page}}`)
    .then((response) => {{ if (!response.ok) throw new Error(response.status); return response.json(); }})
    .then((data) => {{
      const pager = el('nav', {{ className: 'pagination' }});
      if (data.page > 1) pager.append(el('a', {{ rel: 'prev', href: '/spa?page=' + (data.page - 1), textContent: 'Previous' }}));
      if (data.page < data.total_pages) pager.append(el('a', {{ rel: 'next', href: '/spa?page=' + (data.page + 1), textContent: 'Next' }}));
      root.replaceChildren(el('main', {{ className: 'container' }},
        el('p', {{}}, el('a', {{ href: '/', textContent: '{SITE_NAME}' }})),
        el('h1', {{ textContent: 'Spaces to rent' }}),
        el('p', {{ className: 'muted', textContent: data.total + ' spaces, page ' + data.page + ' of ' + data.total_pages }}),
        el('section', {{ className: 'listings' }}, ...data.results.map(card)),
        pager));
      document.title = 'Spaces to rent, page ' + data.page + ' | {SITE_NAME}';
    }})
    .catch((error) => root.replaceChildren(el('p', {{ className: 'container', textContent: 'Could not load the spaces: ' + error.message }})));
}})();
</script>
</body>
</html>
"""


def infinite(base: str) -> str:
    return shell(
        base=base,
        path="/infinite",
        title="Noticeboard",
        description="Lost hats, spare tiles and lift shares. Keep scrolling for older notices.",
        body_class="page-noticeboard",
        body="""
<h1>Noticeboard</h1>
<p class="muted">Newest first. Older notices load as you scroll.</p>
<div id="feed" class="feed" data-endpoint="/api/v1/feed" aria-live="polite"></div>
<p id="sentinel" class="muted">Loading more…</p>
<noscript><p>The noticeboard needs JavaScript.</p></noscript>
<script>
(() => {
  const feed = document.getElementById('feed');
  const sentinel = document.getElementById('sentinel');
  let cursor = '', busy = false, done = false;
  const add = (tag, className, text, parent) => { const node = document.createElement(tag); node.className = className; node.textContent = text; parent.append(node); return node; };
  const load = async () => {
    if (busy || done) return;
    busy = true;
    const response = await fetch('/api/v1/feed?cursor=' + encodeURIComponent(cursor));
    const data = await response.json();
    for (const item of data.items) {
      const card = add('article', 'notice', '', feed);
      card.id = item.id;
      add('span', 'badge notice-category', item.category, card);
      add('p', 'notice-text', item.text, card);
      const line = add('p', 'muted', '', card);
      add('span', 'notice-author', item.author, line);
      line.append(', ');
      const time = add('time', '', item.posted_at.slice(0, 10), line);
      time.dateTime = item.posted_at;
    }
    cursor = data.next_cursor;
    busy = false;
    if (!data.has_more) { done = true; observer.disconnect(); sentinel.textContent = 'That is everything.'; return; }
    if (sentinel.getBoundingClientRect().top < innerHeight) load();
  };
  const observer = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) load(); }, { rootMargin: '100px' });
  observer.observe(sentinel);
})();
</script>""",
    )


# --------------------------------------------------------------------------- documents and gallery


def docs_index(base: str, note: str = "") -> str:
    rows = "\n".join(
        f'<li class="file file--{name.rsplit(".", 1)[1]}"><a href="/docs/{name}">{e(label)}</a> <span class="muted">({name.rsplit(".", 1)[1].upper()}, {max(1, round(len(document(name)[1]) / 1024))} KB)</span></li>'
        for name, (_, _, label) in DOCUMENTS.items()
    )
    return shell(
        base=base,
        path="/docs/",
        title="Documents",
        description="Reports, minutes and open data, free to download.",
        body_class="page-documents",
        note=note,
        body=f"<h1>Documents</h1>\n<p>Free to download and reuse with a credit.</p>\n<ul class='file-list'>\n{rows}\n</ul>",
    )


def gallery(base: str, note: str = "") -> str:
    alts = {
        "harbour-dawn.jpg": "Orange sky over dark sheds and still water",
        "print-room.jpg": "A long room with a timber floor and tall windows",
        "slipway.jpg": "Two small boats pulled up on a wet concrete ramp",
        "site-plan.png": "Line drawing of six buildings around a slipway",
    }
    figures = "\n".join(
        f'<figure><img src="/media/{name}" alt="{e(alt)}" width="{PICTURES[name][1][0]}" height="{PICTURES[name][1][1]}" loading="lazy"><figcaption>{e(PICTURES[name][0])}</figcaption></figure>'
        for name, alt in alts.items()
    )
    clip = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": "Harbour tour",
        "description": "A very short walk around the yard.",
        "thumbnailUrl": f"{base}/media/harbour-dawn.jpg",
        "contentUrl": f"{base}/media/harbour-tour.mp4",
        "uploadDate": "2026-10-03T06:41:12Z",
        "duration": "PT2S",
    }
    return shell(
        base=base,
        path="/gallery",
        title="Gallery",
        description="Pictures, a short film and the shop radio.",
        head=json_ld(clip),
        body_class="page-gallery",
        note=note,
        body=f"""
<h1>Gallery</h1>
<div class="grid">
{figures}
</div>
<h2>Harbour tour</h2>
<figure><video controls preload="none" width="640" height="360" poster="/media/harbour-dawn.jpg"><source src="/media/harbour-tour.mp4" type="video/mp4"><track kind="captions" srclang="en" label="English" src="/media/harbour-tour.en.vtt" default>Your browser cannot play this film.</video><figcaption>Ingrid shows you round in two seconds</figcaption></figure>
<h2>Shop radio</h2>
<figure><audio controls preload="none" src="/media/shop-radio-12.mp3" title="Shop Radio, episode 12"></audio><figcaption>Episode 12: the sound of an empty workshop</figcaption></figure>""",
    )


# --------------------------------------------------------------------------- restricted pages


def captcha(base: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Just a moment…</title><meta name="robots" content="noindex"><link rel="stylesheet" href="/static/site.css"></head>
<body><main class="container narrow"><h1>Verify you are human</h1>
<p>{SITE_NAME} ticket sales checks every visitor before continuing. Complete the challenge below.</p>
<form id="challenge-form" method="post"><div class="g-recaptcha" data-sitekey="demo-site-key-not-real"></div><label><input type="checkbox" name="human" style="width:auto"> I'm not a robot</label><p><button class="btn" disabled>Continue</button></p></form>
<p class="small">Reference: 7f3a-demo</p></main></body></html>
"""


def fortress(base: str, path: str = "/fortress") -> str:
    """A list whose every page answers with a script that checks the visitor, with status 200."""
    items = "".join(f'<li><a href="{path}/{n}">Quote number {n}</a></li>' for n in range(1, 41))
    return shell(
        base=base,
        path=path,
        title="Quotes",
        description="Forty quotes",
        body=f"<h1>Quotes</h1><ul>{items}</ul>",
    )


def refusing(base: str) -> str:
    """The same list. Its pages answer 403."""
    return fortress(base, "/refusing")


def fortress_page(base: str) -> str:
    return """<!DOCTYPE html>
<html lang="en"><head><title>Client Challenge</title></head>
<body><noscript><p>JavaScript is disabled in your browser.</p><p>Please enable JavaScript to proceed.</p></noscript>
<div id="loading-error" role="alert" style="display:none">A required part of this site could not load. Please check your connection, disable any ad blockers, or try a different browser.</div>
<script src="/_check/script.js"></script></body></html>
"""


def login_wall(base: str) -> str:
    return shell(
        base=base,
        path="/login-wall",
        title="Sign in",
        description="Members only.",
        body_class="page-login",
        body="""
<div class="narrow"><h1>Sign in to continue</h1>
<p>This page is for members. Please log in with your member account.</p>
<form class="login-form" action="/login-wall" method="post"><label>Email <input type="email" name="email" autocomplete="username" required></label><label>Password <input type="password" name="password" autocomplete="current-password" required></label><button class="btn" type="submit">Sign in</button></form>
<p class="small">No account? Ask at the ticket hut.</p></div>""",
    )


def paywall(base: str) -> str:
    article_data = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": "Tide tables 2027",
        "datePublished": "2026-12-01",
        "isAccessibleForFree": False,
        "hasPart": {"@type": "WebPageElement", "isAccessibleForFree": False, "cssSelector": ".paywall"},
    }
    return shell(
        base=base,
        path="/paywall",
        title="Tide tables 2027",
        description="High and low water for every day of 2027. For subscribers.",
        head=json_ld(article_data),
        body_class="page-paywall",
        body="""
<article class="prose"><h1>Tide tables 2027</h1>
<p>High water springs reach 5.9 metres in March and again in September. The January neaps are the smallest for eleven years.</p>
<div class="paywall card" id="subscription-required"><h2>Subscribe to continue reading</h2><p>This article is for subscribers only. A subscription costs £3 a month and pays for the tide gauge.</p><p><a class="btn" href="/login-wall">Subscribe or sign in</a></p></div></article>""",
    )


def simple(base: str, path: str, title: str, text: str) -> str:
    """A small page inside the normal shell, used by the error and timing endpoints."""
    return shell(
        base=base,
        path=path,
        title=title,
        description=text,
        body_class="page-simple",
        body=f"<h1>{e(title)}</h1>\n<p>{e(text)}</p>",
    )


# --------------------------------------------------------------------------- machine-readable pages


def openapi(base: str) -> str:
    def operation(
        summary: str,
        parameter: str | None = None,
        *,
        secure: bool = False,
        media: str = "application/json",
        kind: str = "string",
    ) -> dict:
        spec: dict = {
            "summary": summary,
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {media: {"schema": {"type": "object" if "json" in media else "string"}}},
                }
            },
        }
        if parameter:
            spec["parameters"] = [
                {"name": parameter, "in": "query", "required": False, "schema": {"type": kind}}
            ]
        if secure:
            spec["security"] = [{"bearer": []}]
            spec["responses"]["401"] = {"description": "Missing or wrong token"}
        return {"get": spec}

    return json.dumps(
        {
            "openapi": "3.1.0",
            "info": {
                "title": f"{SITE_NAME} open data",
                "version": "1.2.0",
                "description": "Public data from the yard. Orders need a token.",
            },
            "servers": [{"url": base}],
            "paths": {
                "/api/v1/listings": operation("Spaces to rent, 8 per page", "page", kind="integer"),
                "/api/v1/feed": operation("Notices, 12 at a time", "cursor"),
                "/api/v1/catalog.xml": operation("The shop catalogue", media="application/xml"),
                "/api/secure/orders": operation("Orders", secure=True),
            },
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
        },
        ensure_ascii=False,
        indent=2,
    )


def catalog_xml(base: str) -> str:
    items = "\n".join(
        f"""  <product id="{p.id}" sku="{p.sku}">
    <name>{e(p.name)}</name>
    <category>{e(p.category)}</category>
    <maker>{e(p.maker)}</maker>
    <price currency="GBP">{p.price:.2f}</price>
    <stock>{p.stock}</stock>
    <url>{base}/products/{p.id}</url>
  </product>"""
        for p in PRODUCTS
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<catalog generated="2026-12-01" count="{len(PRODUCTS)}">\n{items}\n</catalog>\n'


def feed_xml(base: str) -> str:
    items = "\n".join(
        f"""    <item>
      <title>{e(a.title)}</title>
      <link>{base}/blog/{a.slug}</link>
      <guid isPermaLink="true">{base}/blog/{a.slug}</guid>
      <pubDate>{a.on:%a, %d %b %Y} 08:00:00 GMT</pubDate>
      <dc:creator>{e(a.author)}</dc:creator>
      <category>{e(a.category)}</category>
      <description>{e(a.lead)}</description>
    </item>"""
        for a in ARTICLES
        if a.listed
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>{SITE_NAME} Journal</title>
    <link>{base}/blog</link>
    <description>News, events and long reads from the yard</description>
    <language>en-gb</language>
{items}
  </channel>
</rss>
"""


def sitemap_index(base: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>{base}/sitemap-pages.xml</loc><lastmod>2026-12-14</lastmod></sitemap>
  <sitemap><loc>{base}/sitemap-items.xml.gz</loc><lastmod>2026-12-14</lastmod></sitemap>
</sitemapindex>
"""


def _urlset(entries: list[tuple[str, str]]) -> str:
    urls = "\n".join(f"  <url><loc>{e(loc)}</loc><lastmod>{day}</lastmod></url>" for loc, day in entries)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}\n</urlset>\n'


def sitemap_pages(base: str) -> str:
    return _urlset([(f"{base}{path}", "2026-12-14") for path in ("/", *(href for href, _, _ in _SECTIONS))])


def sitemap_items(base: str) -> str:
    return _urlset(
        [
            *((f"{base}/jobs/{j.id}", j.posted.isoformat()) for j in JOBS),
            *((f"{base}/products/{p.id}", "2026-12-01") for p in PRODUCTS),
            *((f"{base}/blog/{a.slug}", a.on.isoformat()) for a in ARTICLES),
        ]
    )
