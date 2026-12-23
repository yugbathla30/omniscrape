"""Fixed content for the demo site. Every company, person and place here is invented."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

SITE_NAME = "Tidewater Commons"
TOWN = "Port Ellery"
TAGLINE = "Workshops, studios and small companies sharing one old boatyard"


# --------------------------------------------------------------------------- jobs


@dataclass(frozen=True)
class Company:
    name: str
    slug: str
    about: str


COMPANIES = {
    c.slug: c
    for c in (
        Company(
            "Quillfeather Software",
            "quillfeather",
            "Quillfeather builds scheduling tools for clinics and vets.",
        ),
        Company("Larkspur Robotics", "larkspur", "Larkspur makes inspection robots for sea walls and piers."),
        Company("Osprey Grid", "osprey-grid", "Osprey Grid balances power for small island networks."),
        Company(
            "Saltmarsh Labs", "saltmarsh", "Saltmarsh Labs measures water quality with low-cost sensors."
        ),
        Company("Copperline Logistics", "copperline", "Copperline moves chilled freight along the coast."),
        Company(
            "Bramble & Byte", "bramble-byte", "Bramble & Byte is a design and web studio of eleven people."
        ),
    )
}


@dataclass(frozen=True)
class Job:
    id: int
    title: str
    company: Company
    location: str
    posted: date
    salary: str | None
    salary_range: tuple[int, int, str] | None
    kind: str
    experience: str
    skills: tuple[str, ...]
    summary: str

    @property
    def apply_url(self) -> str:
        return f"https://careers.{self.company.slug}.example/apply/{4100 + self.id}"

    @property
    def closes(self) -> date:
        return self.posted + timedelta(days=45)


def _job(number: int, row: tuple) -> Job:
    title, company, location, days_ago, salary, salary_range, kind, experience, skills, summary = row
    posted = date(2026, 12, 14) - timedelta(days=days_ago)
    return Job(
        number,
        title,
        COMPANIES[company],
        location,
        posted,
        salary,
        salary_range,
        kind,
        experience,
        skills,
        summary,
    )


_JOB_ROWS: tuple[tuple, ...] = (
    (
        "Senior Backend Engineer",
        "quillfeather",
        "Port Ellery (hybrid)",
        0,
        "£68,000 – £82,000 a year",
        (68000, 82000, "GBP"),
        "Full-time",
        "5+ years building web services in Python or Go",
        ("Python", "PostgreSQL", "Redis"),
        "Own the booking engine that 900 clinics rely on every morning.",
    ),
    (
        "Frontend Engineer",
        "quillfeather",
        "Remote, UK",
        1,
        "£52,000 – £64,000 a year",
        (52000, 64000, "GBP"),
        "Full-time",
        "3+ years with TypeScript and React",
        ("TypeScript", "React", "Accessibility"),
        "Make a dense calendar feel calm, on a phone held in one hand.",
    ),
    (
        "Embedded Software Engineer",
        "larkspur",
        "Port Ellery",
        2,
        "£60,000 – £75,000 a year",
        (60000, 75000, "GBP"),
        "Full-time",
        "4+ years of C or Rust on microcontrollers",
        ("Rust", "C", "CAN bus"),
        "Write the firmware that keeps a crawler robot attached to a wet wall.",
    ),
    (
        "Robotics Test Technician",
        "larkspur",
        "Port Ellery",
        3,
        None,
        None,
        "Full-time",
        "1+ year in a workshop or lab",
        ("Soldering", "Test rigs"),
        "Break our robots on purpose, then write down exactly how.",
    ),
    (
        "Data Engineer",
        "saltmarsh",
        "Remote, Europe",
        4,
        "€58,000 – €70,000",
        (58000, 70000, "EUR"),
        "Full-time",
        "3+ years moving data in production",
        ("Python", "dbt", "Airflow"),
        "Turn four million sensor readings a day into something a council can use.",
    ),
    (
        "Site Reliability Engineer",
        "osprey-grid",
        "Edinburgh (hybrid)",
        5,
        "£70k–£85k",
        (70000, 85000, "GBP"),
        "Full-time",
        "5+ years running Linux systems",
        ("Linux", "Kubernetes", "Go"),
        "Keep the control room online when the ferry cable goes down.",
    ),
    (
        "Junior Software Engineer",
        "quillfeather",
        "Port Ellery",
        6,
        "£34,000 a year",
        (34000, 34000, "GBP"),
        "Full-time",
        "No experience required, show us something you built",
        ("JavaScript", "Git"),
        "Pair with a senior engineer every day for your first six months.",
    ),
    (
        "Warehouse Shift Lead",
        "copperline",
        "Grimsay Dock",
        7,
        "£15.40 an hour",
        (15, 15, "GBP"),
        "Full-time, nights",
        "2+ years supervising a warehouse team",
        ("Forklift licence", "Rota planning"),
        "Run a team of nine through the 10 pm to 6 am chilled load.",
    ),
    (
        "Machine Learning Engineer",
        "larkspur",
        "Remote, UK",
        8,
        "£72,000 – £90,000 a year",
        (72000, 90000, "GBP"),
        "Full-time",
        "4+ years shipping vision models",
        ("PyTorch", "OpenCV", "C++"),
        "Teach a robot to tell a crack from a barnacle.",
    ),
    (
        "Product Designer",
        "bramble-byte",
        "Port Ellery (hybrid)",
        9,
        "£45,000 – £55,000 a year",
        (45000, 55000, "GBP"),
        "Full-time",
        "3+ years designing software",
        ("Figma", "User research"),
        "Work on six very different products in your first year.",
    ),
    (
        "Full Stack Engineer",
        "bramble-byte",
        "Port Ellery",
        10,
        None,
        None,
        "Contract, 6 months",
        "3+ years across Node and a modern frontend",
        ("Node.js", "Vue", "PostgreSQL"),
        "Build a membership site for a sailing charity, start to finish.",
    ),
    (
        "Marine Electrician",
        "larkspur",
        "Port Ellery",
        11,
        "£38,000 – £44,000 a year",
        (38000, 44000, "GBP"),
        "Full-time",
        "Qualified, with 2+ years on boats or offshore",
        ("BS 7671", "Diagnostics"),
        "Wire control boxes that will spend their lives in salt spray.",
    ),
    (
        "Security Engineer",
        "osprey-grid",
        "Remote, UK",
        12,
        "£75,000 – £92,000 a year",
        (75000, 92000, "GBP"),
        "Full-time",
        "5+ years in application or infrastructure security",
        ("Threat modelling", "Python", "SCADA"),
        "Protect the switches that keep three islands lit.",
    ),
    (
        "Customer Support Specialist",
        "quillfeather",
        "Port Ellery",
        14,
        "£27,500 a year",
        (27500, 27500, "GBP"),
        "Part-time",
        "1+ year helping customers by phone or email",
        ("Clear writing", "Patience"),
        "Be the calm voice when a clinic's printer stops at 8:55.",
    ),
    (
        "Platform Engineer",
        "saltmarsh",
        "Lisbon",
        15,
        "€62,000 – €78,000",
        (62000, 78000, "EUR"),
        "Full-time",
        "4+ years with cloud infrastructure",
        ("Terraform", "AWS", "Python"),
        "Give seven scientists a platform they never have to think about.",
    ),
    (
        "Route Planner",
        "copperline",
        "Grimsay Dock",
        16,
        None,
        None,
        "Full-time",
        "2+ years in transport planning",
        ("Excel", "Tachograph rules"),
        "Fit forty drops, two ferries and one low bridge into a day.",
    ),
    (
        "Mobile Engineer (Android)",
        "copperline",
        "Remote, UK",
        18,
        "£55,000 – £66,000 a year",
        (55000, 66000, "GBP"),
        "Full-time",
        "3+ years of Kotlin",
        ("Kotlin", "Offline sync"),
        "Build the driver app that has to work with no signal and wet gloves.",
    ),
    (
        "Field Sampling Assistant",
        "saltmarsh",
        "Port Ellery",
        19,
        "£12.80 an hour",
        (12, 12, "GBP"),
        "Seasonal",
        "No experience required, training given",
        ("Driving licence", "Good boots"),
        "Collect water samples from eleven beaches before breakfast.",
    ),
    (
        "QA Engineer",
        "quillfeather",
        "Port Ellery (hybrid)",
        20,
        "£42,000 – £50,000 a year",
        (42000, 50000, "GBP"),
        "Full-time",
        "2+ years testing web applications",
        ("Playwright", "Exploratory testing"),
        "Find the bug before the vet does.",
    ),
    (
        "Office Manager",
        "bramble-byte",
        "Port Ellery",
        22,
        "£31,000 a year",
        (31000, 31000, "GBP"),
        "Part-time",
        "2+ years running an office",
        ("Bookkeeping", "Organisation"),
        "Keep eleven designers fed, paid and on time.",
    ),
    (
        "Rust Software Engineer",
        "osprey-grid",
        "Remote, Europe",
        23,
        "€80,000 – €98,000",
        (80000, 98000, "EUR"),
        "Full-time",
        "5+ years of systems programming, 2+ in Rust",
        ("Rust", "Protocol design"),
        "Write the real-time dispatcher at the centre of our grid.",
    ),
    (
        "Hydrology Data Scientist",
        "saltmarsh",
        "Port Ellery (hybrid)",
        25,
        "£48,000 – £58,000 a year",
        (48000, 58000, "GBP"),
        "Full-time",
        "3+ years modelling environmental data",
        ("R", "Python", "Bayesian methods"),
        "Predict tomorrow's water quality from yesterday's rain.",
    ),
    (
        "Engineering Manager",
        "larkspur",
        "Port Ellery (hybrid)",
        26,
        "£85,000 – £98,000 a year",
        (85000, 98000, "GBP"),
        "Full-time",
        "3+ years leading engineers",
        ("Coaching", "Delivery"),
        "Lead eight people who build things that climb walls.",
    ),
    (
        "Refrigeration Engineer",
        "copperline",
        "Grimsay Dock",
        28,
        None,
        None,
        "Full-time",
        "F-Gas certified, 3+ years",
        ("F-Gas", "Fault finding"),
        "Keep sixty trailers at four degrees, whatever August does.",
    ),
    (
        "DevOps Engineer",
        "bramble-byte",
        "Remote, UK",
        30,
        "£50,000 – £60,000 a year",
        (50000, 60000, "GBP"),
        "Full-time",
        "3+ years automating deployments",
        ("Docker", "CI/CD", "Ansible"),
        "Look after thirty client sites and one very old mail server.",
    ),
)
JOBS: tuple[Job, ...] = tuple(_job(i, row) for i, row in enumerate(_JOB_ROWS, start=1))
JOBS_PER_PAGE = 10


# --------------------------------------------------------------------------- products


@dataclass(frozen=True)
class Review:
    author: str
    rating: int
    on: date
    title: str
    body: str


@dataclass(frozen=True)
class Product:
    id: int
    sku: str
    name: str
    category: str
    price: float
    was: float | None
    stock: int
    maker: str
    blurb: str
    details: tuple[tuple[str, str], ...]
    reviews: tuple[Review, ...] = ()

    @property
    def rating(self) -> float | None:
        return round(sum(r.rating for r in self.reviews) / len(self.reviews), 1) if self.reviews else None


_REVIEWERS = (
    "Imke V.",
    "Tobias R.",
    "Marisol P.",
    "Dev A.",
    "Hanneke",
    "J. Okafor-Lind",
    "Sunniva",
    "Callum T.",
)
_REVIEW_TEXTS = (
    (
        5,
        "Better than the photo",
        "Heavier than I expected, in a good way. It has been on the boat since spring and still looks new.",
    ),
    (
        4,
        "Lovely, slow delivery",
        "The thing itself is excellent. It took nine days to arrive, so order early if it is a present.",
    ),
    (
        5,
        "Bought a second one",
        "I bought one for the kitchen and went back the same week for another. The finish is very even.",
    ),
    (
        3,
        "Good but smaller than I thought",
        "Check the measurements before you order. It does the job, but I wanted the next size up.",
    ),
    (
        4,
        "Solid work",
        "You can see it was made by a person. One corner was a little rough and ten minutes of sanding fixed it.",
    ),
    (
        2,
        "Arrived scratched",
        "Mine had a long scratch on the base. They offered a refund straight away, so two stars rather than one.",
    ),
    (5, "Exactly right", "Does one job and does it well. My neighbour has already asked where it came from."),
)


def _reviews(product_id: int, count: int) -> tuple[Review, ...]:
    found = []
    for i in range(count):
        rating, title, body = _REVIEW_TEXTS[(product_id * 3 + i * 2) % len(_REVIEW_TEXTS)]
        author = _REVIEWERS[(product_id + i * 3) % len(_REVIEWERS)]
        found.append(
            Review(author, rating, date(2026, 11, 28) - timedelta(days=product_id * 2 + i * 9), title, body)
        )
    return tuple(found)


_PRODUCT_ROWS: tuple[tuple, ...] = (
    (
        "TC-LMP-01",
        "Anchor Desk Lamp",
        "Lighting",
        84.0,
        None,
        14,
        "Forge Loft",
        "A weighted steel lamp with a shade spun from old hull plate.",
        (("Height", "42 cm"), ("Weight", "1.9 kg"), ("Bulb", "E14, not included")),
        4,
    ),
    (
        "TC-LMP-02",
        "Net Float Lantern",
        "Lighting",
        46.5,
        58.0,
        6,
        "Forge Loft",
        "Hand-blown green glass around a candle or an LED puck.",
        (("Diameter", "16 cm"), ("Glass", "Recycled")),
        3,
    ),
    (
        "TC-BAG-01",
        "Sailcloth Tote",
        "Bags",
        38.0,
        None,
        52,
        "Second Sail",
        "Cut from retired mainsails, so no two are the same.",
        (("Size", "44 x 36 x 12 cm"), ("Strap", "Climbing rope")),
        5,
    ),
    (
        "TC-BAG-02",
        "Dry Roll Rucksack",
        "Bags",
        112.0,
        None,
        0,
        "Second Sail",
        "A 24 litre roll-top bag that has been swum with, twice.",
        (("Volume", "24 l"), ("Weight", "780 g")),
        2,
    ),
    (
        "TC-KIT-01",
        "Driftwood Chopping Board",
        "Kitchen",
        29.95,
        None,
        23,
        "Alder & Son",
        "End-grain oak and driftwood, oiled and ready to use.",
        (("Size", "35 x 24 cm"), ("Care", "Oil monthly, never soak")),
        3,
    ),
    (
        "TC-KIT-02",
        "Salt Pig",
        "Kitchen",
        24.0,
        30.0,
        11,
        "Kiln Six",
        "A stoneware salt cellar glazed with ash from our own kiln.",
        (("Height", "13 cm"), ("Dishwasher safe", "Yes")),
        0,
    ),
    (
        "TC-KIT-03",
        "Oyster Knife, Left-handed",
        "Kitchen",
        31.5,
        None,
        8,
        "Forge Loft",
        "The one everybody asks for and nobody else makes.",
        (("Blade", "Stainless, 7 cm"), ("Handle", "Ash")),
        1,
    ),
    (
        "TC-HOM-01",
        "Tide Clock",
        "Home",
        65.0,
        None,
        17,
        "Alder & Son",
        "One hand, one lunar day, no batteries to forget.",
        (("Diameter", "20 cm"), ("Movement", "Wind-up")),
        4,
    ),
    (
        "TC-HOM-02",
        "Rope Doormat",
        "Home",
        42.0,
        None,
        30,
        "Second Sail",
        "Woven from mooring line that has earned its rest.",
        (("Size", "70 x 45 cm"),),
        2,
    ),
    (
        "TC-HOM-03",
        "Barometer Print",
        "Home",
        18.0,
        None,
        120,
        "Press Gang",
        "Letterpress on 300 gsm cotton paper, signed and numbered.",
        (("Size", "A3"), ("Edition", "200")),
        0,
    ),
    (
        "TC-OUT-01",
        "Folding Quay Stool",
        "Outdoor",
        57.0,
        72.0,
        4,
        "Alder & Son",
        "Folds flat, holds 120 kg and fits behind a door.",
        (("Height", "45 cm"), ("Load", "120 kg")),
        3,
    ),
    (
        "TC-OUT-02",
        "Enamel Flask Mug",
        "Outdoor",
        14.5,
        None,
        88,
        "Kiln Six",
        "Chips a little, never breaks.",
        (("Volume", "350 ml"), ("Colours", "Slate, buoy red")),
        6,
    ),
)
PRODUCTS: tuple[Product, ...] = tuple(
    Product(i, *row[:-1], reviews=_reviews(i, row[-1])) for i, row in enumerate(_PRODUCT_ROWS, start=1)
)


# --------------------------------------------------------------------------- journal


@dataclass(frozen=True)
class Comment:
    id: int
    author: str
    on: date
    body: str
    reply_to: int | None = None


@dataclass(frozen=True)
class Article:
    slug: str
    title: str
    author: str
    on: date
    category: str
    lead: str
    body: tuple[str, ...]  # "## x" is a heading, "> x" a quote, "- x" a list item
    comments: tuple[Comment, ...] = ()
    canonical: str | None = None  # path of the page this one is a copy of
    listed: bool = True


_FESTIVAL_BODY = (
    "For one evening in January the cranes along the north quay are switched off and the boats are switched on. Forty-one skippers have signed up to string lights from bow to stern, and the lifeboat crew will judge them from the water.",
    "The first procession leaves the fuel dock at half past five and follows the inner wall as far as the old customs house. Anyone can watch from the promenade, which is closed to cars from four in the afternoon until ten at night.",
    "## Where to stand",
    "The best view is from the steps below the net loft, where the boats turn. The steps are steep and icy in places, so families with prams should use the ramp beside the ticket hut instead.",
    "Hot food comes from the Commons kitchen, which is making four hundred bowls of smoked haddock soup and a vegan version with leeks. Bring your own mug and it costs a pound less.",
    "> We started with six boats and a car battery. I still have the battery.",
    "If the wind is above force six the procession moves to the following evening. The harbour office decides by noon and posts the answer on the noticeboard and on the phone line.",
)

ARTICLES: tuple[Article, ...] = (
    Article(
        "harbour-lights-night",
        "Harbour Lights returns with forty-one boats",
        "Ingrid Vasquez-Holm",
        date(2026, 12, 11),
        "Events",
        "The lit-up boat procession is back on 16 January, with a new route and a lot of soup.",
        _FESTIVAL_BODY,
        (
            Comment(
                301,
                "Piet",
                date(2026, 12, 11),
                "Is the promenade closed to bikes as well? I come home that way.",
            ),
            Comment(
                302,
                "Ingrid Vasquez-Holm",
                date(2026, 12, 12),
                "Bikes are fine if you walk them past the crowd.",
                reply_to=301,
            ),
            Comment(
                303,
                "Agnes Thorne",
                date(2026, 12, 13),
                "The vegan soup ran out by six last year. Please make more this time!",
            ),
        ),
    ),
    Article(
        "harbour-lights-night-updated",
        "Harbour Lights returns with forty-three boats",
        "Ingrid Vasquez-Holm",
        date(2026, 12, 13),
        "Events",
        "The lit-up boat procession is back on 16 January, with a new route and a lot of soup.",
        (_FESTIVAL_BODY[0].replace("Forty-one", "Forty-three"), *_FESTIVAL_BODY[1:]),
    ),
    Article(
        "tool-library-opens",
        "The tool library is open, and the drill is already out",
        "Tomasz Bielak",
        date(2026, 12, 4),
        "Workshops",
        "Borrow a tile cutter for a weekend instead of buying one for a lifetime.",
        (
            "The tool library opened on Monday in what used to be the paint store. There are 212 items on the shelves, from hand planes to a cement mixer, and members can borrow three at a time for up to a week.",
            "Most of the stock came from people clearing garages. Two retired shipwrights spent October sharpening, rewiring and labelling everything, and they rejected about a third of what arrived.",
            "## How borrowing works",
            "You need a library card, which costs twelve pounds a year or nothing if money is tight. Power tools come with a ten minute lesson the first time you take one home, and there is no charge for wear.",
            "- Open Monday, Wednesday and Saturday, nine until one",
            "- Three items at a time, seven days each",
            "- Late returns cost a pound a day, paid into the biscuit fund",
            "The hammer drill has been on loan since eleven minutes past nine on the first morning. There are now nine names on the waiting list, so we have ordered a second one.",
        ),
        (
            Comment(
                311,
                "Rosalind K.",
                date(2026, 12, 4),
                "Borrowed the tile cutter on Wednesday. It saved me about ninety pounds.",
            ),
            Comment(
                312,
                "Yusuf",
                date(2026, 12, 5),
                "Do you take donations of old sockets and spanners? I have a drawer full.",
            ),
            Comment(
                313,
                "Tomasz Bielak",
                date(2026, 12, 5),
                "Yes please, any metric sizes. Saturday mornings are best.",
                reply_to=312,
            ),
        ),
    ),
    Article(
        "tool-library-opens-print",
        "The tool library is open, and the drill is already out",
        "Tomasz Bielak",
        date(2026, 12, 4),
        "Workshops",
        "Borrow a tile cutter for a weekend instead of buying one for a lifetime.",
        (),
        canonical="/blog/tool-library-opens",
        listed=False,
    ),
    Article(
        "what-we-learned-from-a-flood",
        "What we learned from eleven centimetres of water",
        "Marguerite Ashdown",
        date(2026, 11, 20),
        "Building",
        "The October flood cost us a floor and a kiln. It also changed how the ground level is wired.",
        (
            "On the night of 17 October the spring tide met a north-easterly and came over the slipway. By four in the morning there were eleven centimetres of seawater in the ground floor studios.",
            "Nobody was hurt. The bill came to a little under £38,000, most of it for the timber floor in the print room and the electric kiln, which had been standing directly on the concrete.",
            "## What changed",
            "Every socket on the ground floor now sits at least ninety centimetres above the floor, and the fuse boards have moved upstairs. Heavy machines stand on plinths. None of this is clever, and all of it was in a report we commissioned in 2019 and did not act on.",
            "The other change is a phone tree. The harbour office rang the wrong number three times that night because our contact sheet was from 2021. It is now checked on the first of every month, and the date is written on the front.",
            "We have published the repair costs line by line in the documents section, because three neighbouring yards asked for them and there is no reason to keep them private.",
        ),
        (
            Comment(
                321,
                "E. Brandvold",
                date(2026, 11, 21),
                "Thank you for printing the numbers. Our insurer has been much less forthcoming.",
            ),
            Comment(
                322, "Callum T.", date(2026, 11, 22), "The phone tree is a very good idea. We are copying it."
            ),
        ),
    ),
    Article(
        "apprentices-2026",
        "Meet this year's four apprentices",
        "Ingrid Vasquez-Holm",
        date(2026, 11, 6),
        "People",
        "A former baker, two school leavers and a retired bus driver start in the yard this month.",
        (
            "There were 63 applications for four places, which is the most we have had. The panel met everyone who applied for at least ten minutes, and that took most of September.",
            "Oona is nineteen and joins the boat repair team. She has already rebuilt an outboard motor on her parents' kitchen table. Kwame spent eight years as a baker and wants to work with metal at more sensible hours.",
            "Freya will split her time between the print room and the web studio. Desmond drove the number 9 bus for thirty-one years and is learning upholstery, because, he says, he has opinions about seats.",
            "> I have sat on eleven thousand hours of bad foam.",
            "Apprentices are paid the real living wage from the first day. The scheme is funded by rents from the upstairs offices and by a grant that runs until March 2028.",
        ),
    ),
    Article(
        "measuring-the-water",
        "Measuring the water, badly and then well",
        "Dr. Lindiwe Moreau",
        date(2026, 10, 23),
        "Science",
        "Saltmarsh Labs put forty cheap sensors in the bay. For six weeks, all of them were wrong.",
        (
            "A laboratory water test costs about sixty pounds and takes two days. Our sensors cost nineteen pounds each and report every five minutes. The catch is that a cheap sensor drifts, and in warm weather ours drifted by up to eleven percent a week.",
            "We noticed because two sensors tied to the same buoy disagreed. For a while we blamed the buoy. Then we put all forty in one bucket of water, wrote down the readings and found a spread that would have failed any inspection.",
            "## The bucket test",
            "The fix is dull and it works. Every fortnight each sensor spends an hour in a bucket with a known sample, and the software stores the difference. Readings between two bucket tests are corrected on a straight line.",
            "After the correction, the sensors agree with the laboratory to within two percent. The data is free to download, and the method fits on one page.",
            "The next problem is mussels, which like the housings very much.",
        ),
        (
            Comment(
                331,
                "Hanneke",
                date(2026, 10, 24),
                "Copper tape around the housing slowed the mussels down for us. It lasts about a season.",
            ),
        ),
    ),
    Article(
        "bread-oven-winter-hours",
        "Winter hours for the bread oven",
        "Kitchen team",
        date(2026, 10, 9),
        "Kitchen",
        "The shared oven is lit on Tuesdays and Fridays until the end of March.",
        (
            "From this week the wood oven in the courtyard is lit twice a week instead of four times. It takes three hours and most of a barrow of ash logs to get it to temperature, and in the winter only a dozen people book a slot.",
            "Slots are half an hour. The first ones, at seven in the morning, are hottest and suit pizza and flatbread. Loaves do best from nine. By noon the oven is right for stews, and anything left in overnight comes out as very good beans.",
            "Book on the sheet by the kitchen door. If your name is on the sheet and you do not turn up, you bring the biscuits next time.",
        ),
    ),
)
ARTICLES_BY_SLUG = {a.slug: a for a in ARTICLES}


# --------------------------------------------------------------------------- data behind the JSON APIs


@dataclass(frozen=True)
class Listing:
    id: int
    title: str
    kind: str
    district: str
    area_sqm: int
    monthly_rent: int
    available_from: date
    amenities: tuple[str, ...] = field(default_factory=tuple)

    def as_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "type": self.kind,
            "district": self.district,
            "area_sqm": self.area_sqm,
            "monthly_rent": {"amount": self.monthly_rent, "currency": "GBP"},
            "available_from": self.available_from.isoformat(),
            "amenities": list(self.amenities),
            "contact_email": "lettings@tidewater-commons.example",
        }


_KINDS = ("Studio", "Workshop", "Office", "Darkroom", "Storage unit", "Rehearsal room")
_DISTRICTS = ("North Quay", "Old Customs House", "Slipway Yard", "Net Loft")
_AMENITIES = (
    "three-phase power",
    "sink",
    "step-free access",
    "roller door",
    "24 hour entry",
    "north light",
    "shared kiln",
)


def _listing(i: int) -> Listing:
    kind = _KINDS[(i * 5) % len(_KINDS)]
    district = _DISTRICTS[(i * 3) % len(_DISTRICTS)]
    area = 14 + (i * 17) % 71
    return Listing(
        id=700 + i,
        title=f"{kind} {chr(65 + i % 4)}{i}, {district}",
        kind=kind,
        district=district,
        area_sqm=area,
        monthly_rent=round(area * (11 + i % 5) / 5) * 5,
        available_from=date(2027, 1, 4) + timedelta(days=(i * 11) % 90),
        amenities=tuple(sorted({_AMENITIES[(i + k * 3) % len(_AMENITIES)] for k in range(1 + i % 4)})),
    )


LISTINGS: tuple[Listing, ...] = tuple(_listing(i) for i in range(1, 25))
LISTINGS_PER_PAGE = 8

_NOTICE_KINDS = ("Lost and found", "Wanted", "For sale", "Lift share", "Thank you")
_NOTICE_TEXTS = (
    "Grey wool hat left on the bench by the slipway. It is hanging in the ticket hut.",
    "Looking for a pottery wheel, working or not. Can collect with a van.",
    "Dinghy trailer, two new tyres, some rust. £120 or a decent offer.",
    "Driving to the city on Friday at seven, two seats free, home by six.",
    "To whoever moved my bike out of the rain on Tuesday: thank you.",
    "Four boxes of floor tiles, sea green, enough for a small bathroom.",
    "Has anyone seen a black cat with one white foot? She answers to Bosun.",
)
NOTICES: tuple[dict, ...] = tuple(
    {
        "id": f"notice-{n:03d}",
        "category": _NOTICE_KINDS[(n * 2) % len(_NOTICE_KINDS)],
        "text": _NOTICE_TEXTS[(n * 3) % len(_NOTICE_TEXTS)],
        "author": _REVIEWERS[(n * 5) % len(_REVIEWERS)],
        "posted_at": f"2026-12-{14 - n // 5:02d}T{8 + n % 11:02d}:{(n * 7) % 60:02d}:00Z",
        "replies": (n * 4) % 9,
    }
    for n in range(1, 61)
)
NOTICES_PER_PAGE = 12

ORDERS: tuple[dict, ...] = tuple(
    {
        "order_id": f"ORD-{5200 + n}",
        "placed_at": f"2026-12-{n + 1:02d}T10:{n * 7:02d}:00Z",
        "status": ("shipped", "packed", "refunded")[n % 3],
        "items": [{"sku": PRODUCTS[(n * 5) % len(PRODUCTS)].sku, "quantity": 1 + n % 3}],
        "total": {
            "amount": round(PRODUCTS[(n * 5) % len(PRODUCTS)].price * (1 + n % 3), 2),
            "currency": "GBP",
        },
    }
    for n in range(1, 7)
)


# --------------------------------------------------------------------------- tables

BERTH_FEES = (
    ("Up to 6 m", "£9.50", "£52.00", "£610", "18"),
    ("6 to 9 m", "£14.00", "£78.00", "£940", "31"),
    ("9 to 12 m", "£21.50", "£120.00", "£1,480", "12"),
    ("Over 12 m", "£32.00", "£185.00", "on request", "3"),
)
FLOOD_COSTS = (
    ("Timber floor, print room", "Building", 14200),
    ("Electric kiln", "Equipment", 11850),
    ("Rewiring, ground floor", "Building", 6900),
    ("Paper stock", "Materials", 2140),
    ("Dehumidifier hire", "Equipment", 1360),
    ("Skip and disposal", "Building", 980),
)
VISITORS = (
    ("July", 4120, 1980, 233),
    ("August", 5344, 2215, 251),
    ("September", 2890, 1402, 198),
    ("October", 1377, 640, 91),
    ("November", 1105, 588, 84),
)
