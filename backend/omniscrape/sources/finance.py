"""Finance sites and the permitted way into each.

Presets only use addresses that the owner publishes for programs or feed readers. For everything else the entry says what stands in
the way and where the official route is. Owners change terms and addresses, so `REVIEWED` says when this was last checked, and the
source check in the dashboard shows what a site answers today.
"""

from __future__ import annotations

from omniscrape.sources.models import Access, Category, Link, Need, Preset, Source

REVIEWED = "2026-12-23"

_IDENTITY = Need(
    kind="identity",
    text="SEC asks every program to say who is asking: your name or company, and an email address.",
    url="https://www.sec.gov/os/accessing-edgar-data",
)
_FRED_KEY = Need(
    kind="credential",
    text="A free API key from your FRED account.",
    url="https://fred.stlouisfed.org/docs/api/api_key.html",
    domain="api.stlouisfed.org",
    scheme="bearer",
)
_FRED_KEY_V1 = _FRED_KEY.model_copy(update={"scheme": "query", "name": "api_key"})


def _data(url: str, *, pages: int = 20, delay: float = 1.0, **more: object) -> dict[str, object]:
    """One data address and the pages that follow it, without crawling the site around it."""
    return {
        "start_urls": [url], "bot_types": ["api", "validation"], "data_types": ["api"], "max_pages": pages, "max_depth": 0, "use_sitemap": False, "crawl_delay_seconds": delay, "max_concurrency": 1, "render": "never",
    } | more  # fmt: skip


def _feed(*urls: str) -> dict[str, object]:
    return _data(urls[0], pages=max(5, len(urls)), start_urls=list(urls))


def _source(
    id: str,
    name: str,
    homepage: str,
    category: Category,
    access: Access,
    summary: str,
    *,
    region: str = "US",
    domains: str = "",
    note: str = "",
    presets: list[Preset] | None = None,
    links: dict[str, str] | None = None,
) -> Source:
    host = homepage.split("/")[2].removeprefix("www.")
    return Source(
        id=id,
        name=name,
        region=region,
        category=category,
        access=access,
        homepage=homepage,
        domains=[host, *domains.split()],
        summary=summary,
        note=note,
        presets=presets or [],
        links=[Link(label=label, url=url) for label, url in (links or {}).items()],
    )


_TERMS = (
    "Read the site's terms before you crawl its pages. Many market data sites rule out automated collection."
)
_SHUT = "When tried in December 2026, the site turned automated visitors away."
_PAYWALL = "Full articles are for subscribers. A page behind the paywall is reported, never worked around."
_ACCOUNT = "Accounts, balances and orders are behind a customer login, which is never automated. For your own data, use the bank's export or an account data provider you authorize."

FINANCE: list[Source] = [
    # ------------------------------------------------------------------ open data
    _source(
        "sec-edgar", "SEC EDGAR", "https://www.sec.gov/edgar", "filings", "open", "Every US company filing and the figures in it, as JSON.", domains="data.sec.gov",
        note="Limit: 10 requests a second. Requests without a declared identity get a 403.",
        presets=[
            Preset(id="tickers", label="All tickers and company numbers", description="One record per listed company, with the CIK that the other addresses need.", config=_data("https://www.sec.gov/files/company_tickers.json", delay=0.25), needs=[_IDENTITY]),
            Preset(id="filings", label="Filings of one company", description="Recent filings with form type and date. Replace the ten-digit CIK in the address; this one is Apple.", config=_data("https://data.sec.gov/submissions/CIK0000320193.json", delay=0.25), needs=[_IDENTITY]),
            Preset(id="revenue", label="A reported figure over time", description="One XBRL figure from every filing of a company, here Apple's net income.", config=_data("https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/NetIncomeLoss.json", delay=0.25), needs=[_IDENTITY]),
        ],
        links={"Access rules": "https://www.sec.gov/os/accessing-edgar-data", "Developer resources": "https://www.sec.gov/developer"},
    ),
    _source(
        "fred", "FRED, St. Louis Fed", "https://fred.stlouisfed.org", "macro", "api_key", "US and international economic series, with full history.", domains="api.stlouisfed.org stlouisfed.org",
        presets=[
            Preset(id="series", label="One series", description="All observations of a series. Change series_id; DGS10 is the 10-year Treasury yield.", config=_data("https://api.stlouisfed.org/fred/series/observations?series_id=DGS10&file_type=json"), needs=[_FRED_KEY_V1]),
            Preset(id="release", label="A whole release", description="Every series of one release, page by page. Change release_id.", config=_data("https://api.stlouisfed.org/fred/v2/release/observations?release_id=18&format=json", pages=50), needs=[_FRED_KEY]),
        ],
        links={"API documentation": "https://fred.stlouisfed.org/docs/api/fred/", "API terms": "https://fred.stlouisfed.org/docs/api/terms_of_use.html"},
    ),
    _source(
        "treasurydirect", "US Treasury auctions", "https://www.treasurydirect.gov/auctions/announcements-data-results/", "macro", "open", "Auction announcements, results, rates and yields, and the public debt, from the Treasury's Fiscal Data API.", domains="api.fiscaldata.treasury.gov fiscaldata.treasury.gov",
        presets=[
            Preset(id="auctions", label="Auction results", description="Newest first, with high yield, rate and price.", config=_data("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query?sort=-auction_date&page[size]=100", pages=10)),
            Preset(id="debt", label="Debt to the penny", description="Total public debt for every business day, newest first.", config=_data("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny?sort=-record_date&page[size]=100", pages=10)),
        ],
        links={"API documentation": "https://fiscaldata.treasury.gov/api-documentation/", "Auction data": "https://fiscaldata.treasury.gov/datasets/treasury-securities-auctions-data/"},
    ),
    _source("federal-reserve", "Federal Reserve Board", "https://www.federalreserve.gov", "macro", "feed", "Press releases, including rate decisions.", presets=[Preset(id="press", label="Press releases", description="The latest releases with date and link.", config=_feed("https://www.federalreserve.gov/feeds/press_all.xml"))]),
    _source(
        "rbi", "Reserve Bank of India", "https://www.rbi.org.in", "macro", "feed", "Press releases and notifications, with their full text.", region="India", domains="website.rbi.org.in",
        presets=[
            Preset(id="press", label="Press releases", description="The latest press releases.", config=_feed("https://rbi.org.in/pressreleases_rss.xml")),
            Preset(id="notifications", label="Notifications", description="Circulars and directions.", config=_feed("https://rbi.org.in/notifications_rss.xml")),
        ],
    ),
    _source(
        "nasdaq", "Nasdaq", "https://www.nasdaq.com/market-activity", "exchange", "pages", "The full list of listed securities, from the symbol directory that Nasdaq publishes for programs.", domains="nasdaqtrader.com data.nasdaq.com",
        note=f"Quote pages load their data with JavaScript. {_TERMS}",
        presets=[
            Preset(id="listed", label="Nasdaq-listed securities", description="Symbol, name and market category of every listing. Updated through the day.", config=_data("https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt", bot_types=["document", "validation"], data_types=["documents", "tables"])),
            Preset(id="other", label="Securities on other US exchanges", description="NYSE, NYSE American, Cboe and IEX listings.", config=_data("https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt", bot_types=["document", "validation"], data_types=["documents", "tables"])),
        ],
        links={"Symbol directory": "https://www.nasdaqtrader.com/Trader.aspx?id=symboldirdefs", "Nasdaq Data Link API": "https://docs.data.nasdaq.com/docs/getting-started"},
    ),
    # ------------------------------------------------------------------ crypto
    _source(
        "coingecko", "CoinGecko", "https://www.coingecko.com/en", "crypto", "open", "Price, market cap and volume of thousands of coins.", region="Global", domains="api.coingecko.com",
        note="Without a key you share a small limit with everyone on your network. A free key allows 100 calls a minute.",
        presets=[
            Preset(id="top", label="Top 1,000 coins", description="Four pages of 250 coins, largest first.", config=_data("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page=1", pages=4, delay=6)),
            Preset(id="top-inr", label="Top 1,000 coins in rupees", description="The same in INR.", config=_data("https://api.coingecko.com/api/v3/coins/markets?vs_currency=inr&order=market_cap_desc&per_page=250&page=1", pages=4, delay=6)),
        ],
        links={"Free key": "https://docs.coingecko.com/demo/reference/authentication", "Keyless API": "https://docs.coingecko.com/docs/keyless-public-api"},
    ),
    _source(
        "binance", "Binance", "https://www.binance.com/en/markets/overview", "crypto", "open", "24-hour statistics, order books and candles for every trading pair.", region="Global", domains="data-api.binance.vision",
        presets=[
            Preset(id="tickers", label="24-hour change, all pairs", description="Last price, change, high, low and volume.", config=_data("https://data-api.binance.vision/api/v3/ticker/24hr")),
            Preset(id="candles", label="Daily candles of one pair", description="Columns: open time, open, high, low, close, volume, and more. Change the symbol.", config=_data("https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=1000")),
        ],
        links={"Market data addresses": "https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only"},
    ),
    _source(
        "coinbase", "Coinbase", "https://www.coinbase.com/explore", "crypto", "open", "Trading pairs, statistics and candles from Coinbase Exchange.", region="Global", domains="api.exchange.coinbase.com",
        note="Using the API means accepting Coinbase's market data terms.",
        presets=[Preset(id="products", label="All trading pairs", description="Pair, currencies, status and limits.", config=_data("https://api.exchange.coinbase.com/products"))],
        links={"API documentation": "https://docs.cdp.coinbase.com/exchange/docs/rest-api"},
    ),
    # ------------------------------------------------------------------ news
    _source(
        "wsj", "The Wall Street Journal", "https://www.wsj.com/market-data", "news", "feed", "Headlines and summaries.", domains="feeds.content.dowjones.io", note=_PAYWALL,
        presets=[Preset(id="markets", label="Markets and business headlines", description="Title, summary, date and link.", config=_feed("https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", "https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness"))],
    ),
    _source(
        "ft", "Financial Times", "https://www.ft.com/markets", "news", "feed", "Headlines and one-line summaries of each section.", region="UK", note=_PAYWALL,
        presets=[Preset(id="markets", label="Markets headlines", description="The latest 25 stories. Any section page works with ?format=rss.", config=_feed("https://www.ft.com/markets?format=rss", "https://www.ft.com/global-economy?format=rss"))],
    ),
    _source("bloomberg", "Bloomberg", "https://www.bloomberg.com/markets", "news", "licensed", "Nothing without a licence: the terms rule out automated tools without written consent.", note="The site also checks for bots. Such a check is reported, never worked around.", links={"Terms": "https://www.bloomberg.com/notices/tos/"}),
    _source("barrons", "Barron's", "https://www.barrons.com/market-data", "news", "pages", "Public pages and article teasers.", note=_PAYWALL),
    _source("economist", "The Economist", "https://www.economist.com/finance-and-economics", "news", "feed", "Headlines and summaries.", region="UK", note=_PAYWALL, presets=[Preset(id="finance", label="Finance and economics", description="The latest stories with summary and link.", config=_feed("https://www.economist.com/finance-and-economics/rss.xml"))]),
    _source("cnbc", "CNBC Markets", "https://www.cnbc.com/markets/", "news", "feed", "Headlines and summaries.", note=f"Quotes on the pages are loaded with JavaScript. {_TERMS}", presets=[Preset(id="top", label="Top news", description="Title, summary, date and link.", config=_feed("https://www.cnbc.com/id/100003114/device/rss/rss.html"))]),
    _source("marketwatch", "MarketWatch", "https://www.marketwatch.com", "news", "feed", "Top stories with summaries.", domains="feeds.content.dowjones.io", note=_TERMS, presets=[Preset(id="top", label="Top stories", description="Title, summary, date and link.", config=_feed("https://feeds.content.dowjones.io/public/rss/mw_topstories"))]),
    _source(
        "economic-times", "The Economic Times", "https://economictimes.indiatimes.com/markets", "news", "feed", "Headlines and summaries for markets and stocks.", region="India",
        presets=[Preset(id="markets", label="Markets and stocks", description="Two feeds in one crawl.", config=_feed("https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"))],
    ),
    _source("livemint", "Mint", "https://www.livemint.com/market", "news", "feed", "Headlines and summaries.", region="India", presets=[Preset(id="markets", label="Markets and money", description="Two feeds in one crawl.", config=_feed("https://www.livemint.com/rss/markets", "https://www.livemint.com/rss/money"))]),
    _source("moneycontrol", "Moneycontrol", "https://www.moneycontrol.com", "news", "pages", "Its pages and its news feed refuse programs. Economic Times and Mint cover the same markets with open feeds.", region="India", note=f"{_SHUT} {_TERMS}"),
    # ------------------------------------------------------------------ exchanges
    _source(
        "nse", "NSE India", "https://www.nseindia.com/market-data/live-equity-market", "exchange", "licensed", "Use NSE's own data services. It also offers a server for AI tools with daily price files and history.", region="India", domains="nsearchives.nseindia.com",
        note="NSE's data portal terms rule out scraping without written consent, and the site turns most programs away.",
        links={"NSE market data server": "https://www.nseindia.com/nse-mcp", "Data products": "https://www.nseindia.com/nsedataandanalytics", "Terms": "https://www.nseindia.com/nse-terms-of-use"},
    ),
    _source("bse", "BSE India", "https://www.bseindia.com/markets/equity/EQReports/MarketWatch.html", "exchange", "pages", "Daily price files and public market pages.", region="India", note=f"{_SHUT} {_TERMS}"),
    _source("nyse", "NYSE", "https://www.nyse.com/listings_directory/stock", "exchange", "pages", "The listings directory. For a clean list, use the Nasdaq entry's preset for other US exchanges.", note=_TERMS),
    _source("lse", "London Stock Exchange", "https://www.londonstockexchange.com/live-markets/market-data-dashboard/price-explorer", "exchange", "pages", "Public price explorer, loaded with JavaScript.", region="UK", note=_TERMS),
    _source("cme", "CME Group", "https://www.cmegroup.com/markets/interest-rates.html", "exchange", "pages", "Public product and settlement pages.", note=_TERMS),
    _source("ice", "ICE Futures US", "https://www.ice.com/futures-us", "exchange", "pages", "Public product pages and reports.", note=_TERMS),
    _source("lme", "London Metal Exchange", "https://www.lme.com/Metals/Non-ferrous", "commodities", "pages", "Public metal pages with delayed prices.", region="UK", note=f"{_SHUT} {_TERMS}"),
    # ------------------------------------------------------------------ quotes and screeners
    _source("yahoo-finance", "Yahoo Finance", "https://finance.yahoo.com", "markets", "licensed", "Nothing at scale: the terms rule out collecting data by automated means.", region="Global", domains="yahoo.com", note="Use an exchange's own data or a market data API with a key instead.", links={"Terms": "https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html"}),
    _source("google-finance", "Google Finance", "https://www.google.com/finance", "markets", "pages", "Quote pages, loaded with JavaScript.", region="Global", note=f"In Google Sheets, the GOOGLEFINANCE function is the supported way to get these figures. {_TERMS}"),
    _source("tradingview", "TradingView", "https://www.tradingview.com", "markets", "pages", "Public symbol pages.", region="Global", note=_TERMS),
    _source("finviz", "Finviz", "https://finviz.com", "markets", "pages", "The public screener table.", note=f"Finviz Elite, the paid plan, has an export function. {_TERMS}"),
    _source("investing", "Investing.com", "https://www.investing.com/currencies/streaming-forex-rates-majors", "markets", "pages", "Public rate tables.", region="Global", note=f"The site checks for bots. Such a check is reported, never worked around. {_TERMS}"),
    _source("screener-in", "Screener.in", "https://www.screener.in", "markets", "pages", "Public company pages with ten years of financials.", region="India", note=f"Signed-in users can export a company to Excel. {_TERMS}"),
    _source("fxstreet", "FXStreet", "https://www.fxstreet.com/rates-charts/rates", "markets", "pages", "Public currency rates.", region="Global", note=_TERMS),
    _source("kitco", "Kitco", "https://www.kitco.com/charts/gold", "commodities", "pages", "Public gold and silver prices.", note=_TERMS),
    # ------------------------------------------------------------------ funds, ratings, private companies
    _source("morningstar", "Morningstar", "https://www.morningstar.com/funds", "funds", "pages", "Public fund pages. Ratings and research are for subscribers.", note=f"{_SHUT} {_TERMS}"),
    _source("etf-com", "ETF.com", "https://www.etf.com/etfanalytics/etf-finder", "funds", "pages", "The public ETF finder.", note=f"{_SHUT} {_TERMS}"),
    _source("value-research", "Value Research", "https://www.valueresearchonline.com/funds/selector/", "funds", "pages", "Public fund lists.", region="India", note=_TERMS),
    _source("reit-com", "Nareit", "https://www.reit.com/investing/reit-directory", "funds", "pages", "The public REIT directory.", note=_TERMS),
    _source("sp-global", "S&P Global Market Intelligence", "https://www.spglobal.com/marketintelligence/en/", "ratings", "pages", "Public articles. Data is sold under licence.", note=f"{_SHUT} {_TERMS}"),
    _source("moodys", "Moody's", "https://www.moodys.com/web/en/us/research-and-ratings.html", "ratings", "account", "Public articles. Ratings need a registered account.", note=_TERMS),
    _source("fitch", "Fitch Ratings", "https://www.fitchratings.com/", "ratings", "pages", "Public rating actions and commentary.", note=_TERMS),
    _source("finra", "FINRA", "https://www.finra.org/finra-data/fixed-income", "markets", "api_key", "Bond market aggregates and short interest through FINRA's own API.", domains="api.finra.org", links={"FINRA API": "https://developer.finra.org/"}),
    _source("pitchbook", "PitchBook", "https://pitchbook.com/profiles", "private_companies", "licensed", "Profile previews only. The data is sold under licence.", note=_TERMS),
    _source("crunchbase", "Crunchbase", "https://www.crunchbase.com/discover/organization.companies", "private_companies", "api_key", "Company data through Crunchbase's own API.", domains="api.crunchbase.com", note="The site checks for bots. Such a check is reported, never worked around.", links={"API": "https://data.crunchbase.com/docs"}),
    # ------------------------------------------------------------------ banks, brokers, comparison
    _source("chase", "Chase", "https://www.chase.com", "banking", "account", "Public product and rate pages.", note=_ACCOUNT),
    _source("bank-of-america", "Bank of America", "https://www.bankofamerica.com", "banking", "account", "Public product and rate pages.", note=_ACCOUNT),
    _source("fidelity", "Fidelity", "https://www.fidelity.com/news/overview", "brokerage", "account", "Public news and education pages.", note=_ACCOUNT),
    _source("robinhood", "Robinhood", "https://robinhood.com/us/en/stocks/AAPL/", "brokerage", "account", "Public stock pages.", note=_ACCOUNT),
    _source("schwab", "Charles Schwab", "https://www.schwab.com/research", "brokerage", "account", "Public research articles.", note=_ACCOUNT, links={"Trader API": "https://developer.schwab.com/"}),
    _source("zerodha", "Zerodha", "https://zerodha.com/markets/stocks/NSE/RELIANCE/", "brokerage", "pages", "Public stock pages.", region="India", note=_TERMS, links={"Kite Connect API": "https://kite.trade/docs/connect/v3/"}),
    _source("groww", "Groww", "https://groww.in/stocks/filter", "brokerage", "pages", "The public stock screener, loaded with JavaScript.", region="India", note=_TERMS),
    _source("bankbazaar", "BankBazaar", "https://www.bankbazaar.com/personal-loan.html", "banking", "pages", "Public loan and card comparison pages.", region="India", note=_TERMS),
    _source("paisabazaar", "Paisabazaar", "https://www.paisabazaar.com/credit-card/", "banking", "pages", "Public card and loan pages.", region="India", note=f"{_SHUT} {_TERMS}"),
    _source("nerdwallet", "NerdWallet", "https://www.nerdwallet.com/best/credit-cards/rewards", "banking", "pages", "Public card comparison pages.", note=f"{_SHUT} {_TERMS}"),
]  # fmt: skip
