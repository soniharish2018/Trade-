from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.analysis.bars import Bars
from app.brain.hf import Call, ModelError
from app.domain import IndexCode
from app.news.classify import classify, classify_rules
from app.news.dedupe import Cluster, Deduper, similarity, tokens
from app.news.feeds import canonical, clean, parse_feed
from app.news.scoring import priced_in, score_news, trust

NOW = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)


def rss(items: str) -> bytes:
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'.encode()


def item(title, date, link="https://x.com/a?utm_source=rss", desc="<p>Hello&nbsp;<b>world</b></p>"):
    return f"<item><title>{title}</title><link>{link.replace('&', '&amp;')}</link><description><![CDATA[{desc}]]></description><pubDate>{date}</pubDate></item>"


@pytest.mark.parametrize(
    "raw,naive",
    [
        ("Wed, 23 Dec 2026 11:00:00 +0530", "UTC"),
        ("Wed, 23 Dec 2026 05:30:00 GMT", "Asia/Kolkata"),
        ("Wed, 23 Dec 2026 11:00:00", "Asia/Kolkata"),  # no offset, Indian feed
        ("Wed, 23 Dec 2026 11:00:00 IST", "UTC"),
        ("2026-12-23 11:00:00", "Asia/Kolkata"),
        ("2026-12-23T05:30:00Z", "Asia/Kolkata"),
    ],
)
def test_feed_times_all_land_on_the_same_instant(raw, naive):
    it = parse_feed("s", rss(item("Repo rate cut by 25 bps", raw)), naive, NOW)
    assert it[0].published_at == datetime(2026, 12, 23, 5, 30, tzinfo=UTC)
    assert it[0].url == "https://x.com/a" and it[0].summary == "Hello world"


def test_feed_drops_future_old_and_unsafe_items():
    body = rss(
        item("Future", "Wed, 23 Dec 2026 23:00:00 GMT") + item("Old", "Wed, 16 Dec 2026 05:00:00 GMT")
        + item("Bad link", "Wed, 23 Dec 2026 05:30:00 GMT", link="javascript:alert(1)") + item("Good", "Wed, 23 Dec 2026 05:30:00 GMT")
    )
    assert [i.title for i in parse_feed("s", body, "UTC", NOW)] == ["Good"]
    with pytest.raises(ValueError):
        parse_feed("s", b"<html>blocked</html", "UTC", NOW)


def test_canonical_and_clean():
    assert canonical("HTTPS://Site.com/a/?id=5&utm_medium=x&fbclid=1#top") == "https://site.com/a?id=5"
    assert clean("a &amp;amp; b <script>x</script>") == "a & b x"


SAME = [
    ("RBI hikes repo rate by 25 basis points to 5.50%", "Reserve Bank raises repo rate 25 bps to 5.50%, changes stance"),
    ("FIIs sell shares worth Rs 4,200 crore on Tuesday", "Foreign investors offload Rs 4,200 crore of Indian equities Tuesday, FIIs sell"),
    ("Crude oil jumps 4% as Middle East tensions escalate", "Oil prices surge 4% on escalating Middle East tensions"),
    ("RBI MPC raises repo rate by 50 bps to 6%", "MPC decision: Repo rate hiked 50 basis points to 6%, EMIs to go up"),
    ("Retail inflation eases to 3.1% in November", "CPI inflation cools to 3.1% in November, lowest in 6 months"),
]
DIFFERENT = [
    ("RBI hikes repo rate by 25 basis points to 5.50%", "US Fed cuts rates by 25 basis points"),
    ("HDFC Bank Q3 net profit rises 12%", "ICICI Bank Q3 net profit rises 15%"),
    ("Sensex falls 400 points", "Nifty IT index gains 2% led by Infosys"),
    ("Zomato Q3 net profit rises 12%", "Paytm Q3 net profit rises 15%"),
    ("FIIs buy shares worth Rs 4,200 crore", "FIIs sell shares worth Rs 4,200 crore"),
    ("RBI keeps repo rate unchanged at 6%", "RBI raises repo rate to 6%"),
    ("Brent crude rises 2% to $92", "Gold rises 2% to record high"),
]


@pytest.mark.parametrize("a,b", SAME)
def test_same_story_clusters(a, b):
    d = Deduper()
    d.add(Cluster(1, a, NOW, NOW, {"x"}, [tokens(a)]))
    assert d.match(b, NOW) is not None, similarity(tokens(a), tokens(b))


@pytest.mark.parametrize("a,b", DIFFERENT)
def test_different_stories_stay_apart(a, b):
    d = Deduper()
    d.add(Cluster(1, a, NOW, NOW, {"x"}, [tokens(a)]))
    assert d.match(b, NOW) is None, similarity(tokens(a), tokens(b))


@pytest.mark.parametrize(
    "title,lo,hi",
    [
        ("RBI cuts repo rate by 25 bps in surprise move", 40, 80),
        ("RBI hikes repo rate by 50 bps", -80, -40),
        ("FIIs offload Rs 9,000 crore in Indian equities", -45, -20),
        ("Retail inflation eases to 3.1% in November", 20, 40),
        ("Brent crude surges past $95 on supply fears", -45, -15),
        ("RBI unlikely to cut repo rate in February", -30, 5),
        ("Sensex tumbles 900 points, Nifty below 25,000", -9, 0),
        ("Ten recipes for the holiday season", 0, 0),
    ],
)
def test_rules_direction(title, lo, hi):
    a = classify_rules(title)
    assert lo <= a.impact <= hi, a
    assert a.method == "rules"


def test_bank_news_hits_bank_nifty_harder():
    a = classify_rules("HDFC Bank Q3 net profit falls 20%")
    assert a.by_index["BANKNIFTY"] < a.by_index["NIFTY"] < 0


class FakeHF:
    def __init__(self, reply):
        self.reply = reply

    async def ask(self, **k):
        if isinstance(self.reply, Exception):
            raise self.reply
        return Call(model=k["model"], purpose="news", parsed=self.reply)


async def test_model_output_is_clipped_and_gaps_fall_back_to_rules():
    hf = FakeHF({"items": [{"id": 1, "relevant": True, "nifty": 900, "sensex": 50, "banknifty": -3, "horizon": "WEEKS",
                            "category": "??", "sectors": ["Banks"], "key_points": ["a"], "rationale": "r"}, {"id": 99}]})
    out = await classify(hf, "m", [{"id": 1, "title": "x"}, {"id": 2, "title": "RBI cuts repo rate"}])
    assert out[1].by_index["NIFTY"] == 100 and out[1].horizon == "INTRADAY" and out[1].category == "OTHER" and out[1].method == "m"
    assert out[2].method == "rules" and out[2].impact > 0


async def test_model_failure_falls_back_to_rules():
    out = await classify(FakeHF(ModelError("credits", "used up")), "m", [{"id": 1, "title": "RBI cuts repo rate"}])
    assert out[1].method == "rules"


def test_unconfirmed_big_claims_are_discounted():
    assert trust(1, False, 0.8, 80) < trust(1, False, 0.8, 30) < trust(3, False, 0.8, 80) < trust(1, True, 1.0, 80)


def make_bars(prices, start=NOW - timedelta(minutes=60)):
    t0 = int(start.timestamp())
    p = np.array(prices, float)
    return Bars(np.arange(len(p)) * 60 + t0, p, p + 1, p - 1, p, np.zeros(len(p)), 1)


def test_priced_in():
    flat, up = [26000.0] * 60, [26000.0] * 30 + list(np.linspace(26000, 26200, 30))
    pub = NOW - timedelta(minutes=30)
    assert priced_in(pub, 60, make_bars(flat), 300, NOW)[0] == "NEW"
    assert priced_in(pub, 60, make_bars(up), 300, NOW)[0] == "LIKELY_PRICED_IN"
    assert priced_in(pub, -60, make_bars(up), 300, NOW)[0] == "NEW"
    assert priced_in(NOW, 60, make_bars(up), 300, NOW)[0] == "NEW"


def story(**k):
    return dict(impact_by_index={"NIFTY": 60, "BANKNIFTY": 80}, horizon="SHORT_TERM", category="MONETARY_POLICY", published_at=NOW,
                source_count=3, official=False, reliability=0.8, priced_in="NEW", headline="RBI cuts") | k


def test_news_score_decays_caps_and_reports_missing_feeds():
    fresh = score_news(IndexCode.NIFTY, [story()], NOW, True).score
    old = score_news(IndexCode.NIFTY, [story(published_at=NOW - timedelta(hours=28))], NOW, True).score
    many = score_news(IndexCode.NIFTY, [story() for _ in range(30)], NOW, True).score
    assert fresh > old > 0 and many < 70
    assert score_news(IndexCode.NIFTY, [], NOW, True).score == 0
    assert score_news(IndexCode.NIFTY, [story()], NOW, False).score is None
    assert score_news(IndexCode.BANKNIFTY, [story()], NOW, True).score > fresh
