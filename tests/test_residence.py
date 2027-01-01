import pytest
from support.rules import residence

from wwft.extraction import extract

EU_US = residence(["eu", "us"])


def _listing(location, country=None, region=None):
    return {"location": location, "country": country, "hiring_region": region}


def _verdict(*listings, ad=""):
    return EU_US.of_job(listings, extract({"title": "x", "description": ad}).residence).verdict


@pytest.mark.parametrize(
    ("location", "country", "verdict"),
    [
        ("Madrid, Spain", None, "elsewhere"),
        ("Madrid", "ES", "elsewhere"),
        ("Remote, Madrid, Spain", None, "elsewhere"),
        ("Remote - California", None, "elsewhere"),
        ("New York, United States", "US", "elsewhere"),
        ("Portland, OR, United States", "US", "elsewhere"),
        ("London, United Kingdom", "GB", "elsewhere"),
        ("Remote - UK", None, "elsewhere"),
        ("Naples, Florida", None, "elsewhere"),
        ("Cologne, Germany", None, "elsewhere"),
        ("Madrid, Spain · Paris, France", "ES", "elsewhere"),
        ("Madrid / Barcelona", "ES", "elsewhere"),
        ("Madrid · Remote", "ES", "elsewhere"),
        ("Remote, Spain", None, "country"),
        ("Spain", "ES", "country"),
        ("Remote", "ES", "country"),
        ("Remote, ES", "ES", "country"),
        ("Home office", "DE", "country"),
        ("Full-time remote, Spain", None, "country"),
        ("Remote - United States", "US", "country"),
        ("Remote, Spain - Freelance", None, "country"),
        ("Remote, Germany (m/w/d)", "DE", "country"),
        ("Distributed", "US", "country"),
        ("Republic of Poland", None, "country"),
        ("Rome, Georgia", None, "unclear"),
        ("Quartu Sant'Elena", None, "open"),
        ("Perosa Argentina", "IT", "open"),
        ("Palau", None, "open"),
        ("Milan, MI", None, "open"),
        ("London or Remote (Italy)", "GB", "open"),
        ("London or Remote (EU)", "GB", "open"),
        ("Madrid · Remote - Spain", "ES", "country"),
        ("Remote or Madrid", "ES", "country"),
        ("Madrid", None, "unclear"),
        ("Milan", "ES", "unclear"),
        ("Madrid, Spain", "PT", "unclear"),
        ("USA, Milan", None, "unclear"),
        ("Europe, no Spain", None, "unclear"),
        ("Milan, Italy", "IT", "open"),
        ("Milan", None, "open"),
        ("Lombardy", None, "open"),
        ("Cernusco sul Naviglio", None, "open"),
        ("Gessate Village", "IT", "open"),
        ("Italy or Spain", None, "open"),
        ("Milan / Madrid, Spain", None, "open"),
        ("Madrid, Spain · Milan, Italy", "ES", "open"),
        ("Berlin, Europe", "DE", "open"),
        ("Worldwide", "US", "open"),
        ("Remote", None, "silent"),
        ("Remote or London", None, "silent"),
        ("Smart working", None, "silent"),
        ("Remote, CET", None, "silent"),
        (None, None, "silent"),
    ],
)
def test_what_a_listing_says_about_where_you_live(location, country, verdict):
    assert _verdict(_listing(location, country)) == verdict


@pytest.mark.parametrize(
    ("ad", "verdict"),
    [
        ("You must be based in Italy with travel to Germany.", "open"),
        ("You must reside in Italy, and travel to Germany twice a year.", "open"),
        ("You must be based in the EU to apply.", "open"),
        ("Candidates must be located in Milan.", "open"),
        ("You must be based in Spain or Italy.", "open"),
        ("You must be based in Milan or Madrid.", "open"),
        ("As a data engineer you must be based in Spain.", "elsewhere"),
        ("Customer success managers must be physically located in Spain.", "elsewhere"),
        ("You must live and work in Spain.", "elsewhere"),
        ("You must be based in Barcelona (Spain).", "elsewhere"),
        ("Only for candidates based in the US & LATAM.", "unclear"),
        ("You must be based in Spain.", "elsewhere"),
        ("You must currently reside in Berlin, Germany.", "elsewhere"),
        ("You must be a resident of the United States.", "elsewhere"),
        ("You must be based in the U.S. to apply.", "elsewhere"),
        ("You must be based in Spain or Germany.", "elsewhere"),
        ("This position is open only for candidates based in the US & Canada.", "unclear"),
        ("We only consider applicants currently residing in Spain.", "elsewhere"),
        ("You must be based in Spain and Germany.", "unclear"),
        ("You must be based in Italy and Germany.", "unclear"),
        ("You do not need to be based in Spain.", "unclear"),
        ("You must be based outside the US.", "unclear"),
        ("You must be based in Italy. US staff must be based in Texas.", "unclear"),
    ],
)
@pytest.mark.parametrize("location", ["Madrid, Spain", "Milan, Italy", "Remote"])
def test_an_ad_that_says_where_you_must_live_wins_over_its_listings(ad, verdict, location):
    assert _verdict(_listing(location), ad=ad) == verdict


@pytest.mark.parametrize(
    "ad",
    [
        "Our servers must be located in Germany.",
        "You will work with clients in Germany and travel to Spain.",
        "We have offices in Madrid, Spain.",
        "Our warehouse must be located in Spain.",
        "The company must be based in Spain.",
        "You must be based in US business hours.",
        "You must be based in CET.",
        "You must be based in European time zones.",
    ],
)
def test_travel_clients_offices_and_time_zones_require_no_residence(ad):
    assert _verdict(_listing("Milan, Italy"), ad=ad) == "open"
    assert _verdict(_listing("Madrid, Spain"), ad=ad) == "elsewhere"


def test_a_required_place_wwft_does_not_know_adds_a_note_but_never_opens_a_job():
    ad = "You must be based in Narnia."
    assert _verdict(_listing("Remote"), ad=ad) == "unclear"
    assert _verdict(_listing("Milan, Italy"), ad=ad) == "unclear"
    assert _verdict(_listing("Madrid, Spain"), ad=ad) == "elsewhere"


def test_a_plain_remote_listing_never_outvotes_one_that_states_a_place():
    assert _verdict(_listing("Remote"), _listing("Madrid, Spain")) == "elsewhere"
    assert _verdict(_listing("Madrid, Spain"), _listing("Remote", region="Europe")) == "open"


@pytest.mark.parametrize(
    ("listing", "quote", "countries"),
    [
        (_listing("Madrid · London", "ES"), "Madrid; London (source: Spain)", set()),
        (_listing("Madrid, Spain", "PT"), "Madrid, Spain (source: Portugal)", set()),
        (_listing("Remote (Spain or Portugal)"), "Remote (Spain or Portugal)", {"es", "pt"}),
        (_listing(None, "ES"), "Spain", {"es"}),
    ],
)
def test_the_reason_quotes_what_was_stated(listing, quote, countries):
    found = EU_US.of_listing(listing)
    assert (found.quote, found.countries) == (quote, countries)
