-- News sources. Publishers' public RSS feeds carry headline, summary and link; the app links back to the
-- article and never copies its body. Reuters and Bloomberg have no public feed: they need a licence, so
-- they are listed switched off. Feed health shows in the admin panel; edit any URL there.

INSERT INTO news_sources (id, name, url, region, reliability, official, naive_tz, enabled, note) VALUES
 ('rbi_press',  'RBI press releases',   'https://rbi.org.in/pressreleases_rss.xml',            'IN', 1.00, true,  'Asia/Kolkata', true,  'Official'),
 ('rbi_notif',  'RBI notifications',    'https://rbi.org.in/notifications_rss.xml',            'IN', 1.00, true,  'Asia/Kolkata', true,  'Official'),
 ('sebi',       'SEBI',                 'https://www.sebi.gov.in/sebirss.xml',                 'IN', 1.00, true,  'Asia/Kolkata', true,  'Official'),
 ('fed',        'US Federal Reserve',   'https://www.federalreserve.gov/feeds/press_all.xml',  'US', 1.00, true,  'UTC',          true,  'Official'),
 ('pib',        'PIB (Govt. of India)', 'https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3', 'IN', 1.00, true, 'Asia/Kolkata', true, 'Official. Confirm the feed URL on first run'),
 ('nse_ann',    'NSE announcements',    'https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml', 'IN', 1.00, true, 'Asia/Kolkata', true, 'Official. Confirm the feed URL on first run'),
 ('et_markets', 'Economic Times Markets', 'https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms', 'IN', 0.80, false, 'Asia/Kolkata', true, ''),
 ('et_stocks',  'Economic Times Stocks', 'https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms', 'IN', 0.75, false, 'Asia/Kolkata', true, ''),
 ('bs_markets', 'Business Standard Markets', 'https://www.business-standard.com/rss/markets-106.rss', 'IN', 0.80, false, 'Asia/Kolkata', true, ''),
 ('mint',       'Mint Markets',         'https://www.livemint.com/rss/markets',                'IN', 0.80, false, 'Asia/Kolkata', true,  ''),
 ('mc_latest',  'Moneycontrol',         'https://www.moneycontrol.com/rss/latestnews.xml',     'IN', 0.75, false, 'Asia/Kolkata', true,  'Confirm the feed URL on first run'),
 ('cnbctv18',   'CNBC-TV18 Markets',    'https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml', 'IN', 0.80, false, 'Asia/Kolkata', true, 'Confirm the feed URL on first run'),
 ('cnbc',       'CNBC',                 'https://www.cnbc.com/id/100003114/device/rss/rss.html', 'US', 0.80, false, 'UTC',        true,  ''),
 ('marketwatch','MarketWatch',          'https://feeds.marketwatch.com/marketwatch/topstories', 'US', 0.70, false, 'UTC',         true,  ''),
 ('reuters',    'Reuters',              'https://licensed.invalid/reuters',                    'US', 0.95, false, 'UTC',          false, 'Needs a Reuters Connect / LSEG licence'),
 ('bloomberg',  'Bloomberg',            'https://licensed.invalid/bloomberg',                  'US', 0.95, false, 'UTC',          false, 'Needs a Bloomberg licence')
ON CONFLICT (id) DO NOTHING;

-- Scheduled events from the issuers' own calendars. Times are the usual release times.
INSERT INTO economic_events (starts_at, country, title, importance, source_url, source) VALUES
 ('2027-02-05 10:00+05:30', 'IN', 'RBI monetary policy decision',  3, 'https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=62422', 'RBI'),
 ('2027-01-28 00:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-03-17 23:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-04-28 23:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-06-09 23:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-07-28 23:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-09-15 23:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve'),
 ('2027-11-18 00:30+05:30', 'US', 'US Federal Reserve rate decision', 3, 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm', 'Federal Reserve')
ON CONFLICT DO NOTHING;
