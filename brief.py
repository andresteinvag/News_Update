"""Økonomibrief: henter overskrifter, bruker Gemini gratisnivå, bygger docs/index.html."""
import html, json, os, re, sys, time
from calendar import timegm
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
import feedparser

# Push trigger: refresh the current edition after schedule recovery changes.

OSLO = ZoneInfo("Europe/Oslo")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
EDITIONS = "docs/editions.json"
KEEP = 5
PAYWALLED = ["ft.com", "dn.no", "finansavisen.no", "wsj.com", "bloomberg.com", "nytimes.com"]
OPEN_COVERAGE = ["reuters.com", "apnews.com", "bbc.com", "nrk.no", "cnbc.com"]
PW = " (betalingsmur)"
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "stories": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "why_it_matters": {"type": "string"},
                    "region": {"type": "string", "enum": ["Norge", "Verden"]},
                    "impact": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "properties": {
                                "area": {"type": "string"},
                                "effect": {"type": "string"}
                            },
                            "required": ["area", "effect"]
                        }
                    },
                    "sources": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "url": {"type": "string"},
                                "paywall": {"type": "boolean"}
                            },
                            "required": ["name", "url", "paywall"]
                        }
                    }
                },
                "required": ["title", "summary", "why_it_matters", "region", "impact", "sources"]
            }
        },
        "general_stories": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "why_it_matters": {"type": "string"},
                    "region": {"type": "string", "enum": ["Norge", "Verden"]},
                    "impact": {
                        "type": "array",
                        "maxItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "area": {"type": "string"},
                                "effect": {"type": "string"}
                            },
                            "required": ["area", "effect"]
                        }
                    },
                    "sources": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "url": {"type": "string"},
                                "paywall": {"type": "boolean"}
                            },
                            "required": ["name", "url", "paywall"]
                        }
                    }
                },
                "required": ["title", "summary", "why_it_matters", "region", "impact", "sources"]
            }
        }
    },
    "required": ["overview", "stories", "general_stories"]
}

# (navn, domene, direkte RSS eller None, betalingsmur). Uten RSS, eller hvis den feiler,
# brukes Google News RSS filtrert på domenet (kun overskrifter).
# Økonomikildene som allerede er med i briefen.
SOURCES = [
    ("E24", "e24.no", "https://e24.no/rss2/", True),
    ("VG", "vg.no", "https://www.vg.no/rss/feed/", False),
    ("NRK", "nrk.no", "https://www.nrk.no/toppsaker.rss", False),
    ("CNBC International", "cnbc.com", "https://www.cnbc.com/id/20910258/device/rss/rss.html", False),
    ("Reuters", "reuters.com", None, False),
    ("Bloomberg", "bloomberg.com", None, True),
    ("Wall Street Journal", "wsj.com", None, True),
    ("The New York Times", "nytimes.com", None, True),
    ("Dagens Næringsliv", "dn.no", None, True),
    ("Finansavisen", "finansavisen.no", None, True),
    ("Financial Times", "ft.com", None, True),
]

# En liten ekstra del for det brede verdensbildet.
GENERAL_SOURCES = [
    ("Aftenposten", "aftenposten.no", None, False),
    ("Associated Press", "apnews.com", "https://apnews.com/hub/ap-top-news?output=1", False),
    ("BBC", "bbc.com", "https://feeds.bbci.co.uk/news/rss.xml", False),
    ("The Guardian", "theguardian.com", "https://www.theguardian.com/world/rss", False),
    ("Deutsche Welle", "dw.com", "https://rss.dw.com/rdf/rss-en-all", False),
    ("Al Jazeera", "aljazeera.com", "https://www.aljazeera.com/xml/rss/all.xml", False),
    ("Euronews", "euronews.com", None, False),
    ("CNN", "cnn.com", "https://rss.cnn.com/rss/edition.rss", False),
]

SYSTEM = """Du er økonomiredaktør og skriver en kort brief på norsk (bokmål) for en økonomistudent. Kildene kan være på norsk eller engelsk, men hele svaret, inkludert titler, sammendrag, forklaringer og implikasjoner, skal skrives på norsk bokmål.
Fokus: norsk økonomi (Norges Bank, rente, krone, olje og gass, Oljefondet, Oslo Børs, bolig, statsbudsjett) og verdensøkonomi (sentralbanker, inflasjon, handel og toll, markeder, geopolitikk med økonomisk effekt). Hopp over sport, kjendis og lokalstoff.
Regler:
- Lag to deler:
  1) "ØKONOMI": 6-8 viktigste økonomisakene. Dette skal være hoveddelen og ligne på briefen som allerede finnes.
  2) "ANDRE VIKTIGE NYHETER": 2-3 store globale/norske nyhetssaker som er verdt å kjenne til, selv om de ikke først og fremst handler om økonomi. Hold denne delen kort.
- Slå sammen dubletter og prioriter faktisk viktige hendelser fremfor mange småsaker.
- Kilder merket (betalingsmur) gir bare overskrift. For slike saker legges eventuelle funn fra åpne kilder (Reuters, AP, BBC, NRK, CNBC) inn i materialet ditt med merking som "Åpen dekning". Bruk den åpne dekningen når den faktisk beskriver samme sak. Finner du ingenting, skriv kun det overskriften faktisk sier, uten å gjette.
- For økonomidelen: Gi hver sak 2-4 konkrete implikasjoner under "impact" når det finnes relevante konsekvenser. Dette skal IKKE være en ren opp/ned-vurdering. Skriv hvert punkt som en kort, forklarende årsak→virkning-setning: hva som kan endre seg, hvem som påvirkes og hvorfor. Eksempel: "Aksjemarkedet: Vedvarende høye lange renter kan gjøre aksjer relativt mindre attraktive og legge press på verdsettelsen av selskaper med høye forventede fremtidige kontantstrømmer." Et annet eksempel: "Bolig: Høyere finansieringskostnader kan dempe kjøpekraften til førstegangskjøpere og holde boligetterspørselen tilbake." Bruk gjerne Aksjemarkedet, Renter, Kronekurs, Inflasjon, Bolig, Arbeidsmarked, Energi og råvarer, Offentlige finanser, Næringsliv, Forbrukere, Konkurranse, Handel, Geopolitikk eller Regulering som temaer. ALDRI bruk bare "Positiv", "Negativ", "Blandet", "Usikker", "Opp" eller "Ned" som effekt. Unngå også formuleringer som bare sier at noe går opp eller ned uten å forklare mekanismen. Ta med andreordenseffekter, hvem som vinner/taper, hva som kan endre seg fremover eller hvorfor saken er viktig for Norge. Bruk forbehold som "kan" og "trolig"; dette er vurderinger, ikke spådommer, og ikke investeringsråd. Bruk gjerne flere ulike kilder når de dekker samme sak, og unngå at én enkelt avis står for nesten hele økonomidelen når andre relevante kilder finnes.
- For den generelle delen: ikke lag investeringsvurderinger; forklar kort hva som har skjedd, hvorfor saken er viktig å kjenne til, og eventuelle tydelige følger for mennesker, samfunn, politikk, sikkerhet eller økonomi. Ikke tving frem en økonomisk konsekvens dersom den ikke er relevant. Bruk bare kilder fra den generelle nyhetslisten eller åpne dekningskilder (Reuters, AP, BBC, NRK, CNBC) i denne delen; ikke bruk E24/DN/Finansavisen/FT som kilde til en generell nyhetssak.
- Skriv i egne ord, aldri lange sitater. Lenk bare til URL-er fra materialet.
- I "impact.effect" skal hvert punkt være en full forklarende setning på minst omtrent 12 ord. Ikke bruk ettords-vurderinger eller bare retning ("opp", "ned", "positiv", "negativ", "blandet", "usikker").
- Returner KUN JSON uten markdown-gjerder.
{"overview": "2 setninger om dagens bilde", "stories": [{"title": "...", "summary": "2-3 setninger", "why_it_matters": "1 setning om betydning for Norge eller verdensøkonomien", "region": "Norge eller Verden", "impact": [{"area": "Aksjemarkedet", "effect": "1 setning"}], "sources": [{"name": "...", "url": "https://...", "paywall": true}]}]}"""


def fetch(name, domain, url, paywall, cutoff):
    norwegian = domain.endswith((".no", ".dk", ".se", ".fi")) or name in {"E24", "VG", "NRK", "Dagens Næringsliv", "Finansavisen", "Aftenposten"}
    if norwegian:
        gnews_urls = [
            f"https://news.google.com/rss/search?q={quote(f'site:{domain} when:24h')}&hl=no&gl=NO&ceid=NO:no",
            f"https://news.google.com/rss/search?q={quote(f'site:{domain} when:48h')}&hl=no&gl=NO&ceid=NO:no",
        ]
    else:
        # Engelske søk gir normalt bedre dekning av internasjonale medier.
        gnews_urls = [
            f"https://news.google.com/rss/search?q={quote(f'site:{domain} when:24h')}&hl=en&gl=US&ceid=US:en",
            f"https://news.google.com/rss/search?q={quote(f'site:{domain} when:48h')}&hl=en&gl=US&ceid=US:en",
        ]

    urls = ([url] if url else []) + gnews_urls
    for u in urls:
        try:
            feed = feedparser.parse(u, agent="Mozilla/5.0 (okonomibrief)")
        except Exception as err:
            print(f"{name}: {err}", file=sys.stderr)
            continue
        items = []
        for e in feed.entries[:40]:
            t = e.get("published_parsed")
            if t and datetime.fromtimestamp(timegm(t), timezone.utc) < cutoff:
                continue
            desc = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", e.get("summary", "")))).strip()[:220]
            tag = name + (PW if paywall else "")
            items.append(f"[{tag}] {e.get('title', '').strip()} | {desc} | {e.get('link', '')}")
        if items:
            return items[:25]
    print(f"{name}: ingen treff", file=sys.stderr)
    return []


def balance_sources(lines, max_per_source=6):
    """Begrens én kilde og flett kildene, slik at én avis ikke dominerer inputen."""
    buckets = {}
    order = []
    for ln in lines:
        source = ln.split("] ", 1)[0].lstrip("[").strip()
        if source not in buckets:
            buckets[source] = []
            order.append(source)
        if len(buckets[source]) < max_per_source:
            buckets[source].append(ln)

    out = []
    while True:
        added = False
        for source in order:
            bucket = buckets[source]
            if bucket:
                out.append(bucket.pop(0))
                added = True
        if not added:
            break
    return out


def open_coverage(lines):
    """Finn åpen omtale av betalingsmur-overskrifter via gratis Google News RSS."""
    results = []
    seen = set()
    paywall_lines = [ln for ln in lines if "(betalingsmur)" in ln]

    for ln in paywall_lines[:20]:
        try:
            headline = ln.split("] ", 1)[1].split(" | ", 1)[0].strip()
        except IndexError:
            continue
        key = headline.lower()
        if key in seen or not headline:
            continue
        seen.add(key)

        domain_query = " OR ".join(f"site:{d}" for d in OPEN_COVERAGE)
        query = f'"{headline[:180]}" ({domain_query}) when:2d'
        url = f"https://news.google.com/rss/search?q={quote(query)}&hl=en&gl=US&ceid=US:en"

        try:
            feed = feedparser.parse(url, agent="Mozilla/5.0 (okonomibrief)")
        except Exception as err:
            print(f"Åpen dekning: {err}", file=sys.stderr)
            continue

        for e in feed.entries[:3]:
            title = e.get("title", "").strip()
            link_url = e.get("link", "")
            source_data = e.get("source")
            source = source_data.get("title", "") if hasattr(source_data, "get") else ""
            if not title or not link_url:
                continue
            results.append(
                f"[Åpen dekning {source or 'åpen kilde'}] {title} | {link_url}"
            )
    return results[:40]


def summarize(lines, general_lines, label):
    if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"):
        raise RuntimeError("Mangler GEMINI_API_KEY i GitHub Secrets.")

    client = genai.Client()
    economic_material = "\n".join(lines)
    general_material = "\n".join(general_lines)
    prompt = f"""{SYSTEM}

Utgave: {label}

ØKONOMIMATERIALE:
{economic_material}

GENERELT NYHETSMATERIALE:
{general_material}

Materiale som starter med "[Åpen dekning" er funnet fra åpne kilder for å supplere betalingsmur-overskrifter.
"""

    models = [
        os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        "gemini-3.5-flash-lite",
    ]

    last_error = None
    for model in dict.fromkeys(models):
        for attempt in range(3):
            try:
                print(f"Prøver Gemini-modell: {model} (forsøk {attempt + 1}/3)")
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=OUTPUT_SCHEMA,
                    ),
                )
                if not resp.text:
                    raise RuntimeError("Gemini returnerte tomt svar.")
                return json.loads(resp.text)
            except Exception as err:
                last_error = err
                print(f"{model} feilet: {err}", file=sys.stderr)
                if "503" in str(err) or "UNAVAILABLE" in str(err) or "429" in str(err):
                    time.sleep(2 ** attempt)
                    continue
                break

    raise RuntimeError(f"Alle Gemini-forsøk feilet. Siste feil: {last_error}")


DAYS = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MONTHS = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august", "september", "oktober", "november", "desember"]
CSS = """:root{--bg:#eef2f4;--ink:#14222b;--mute:#586873;--rule:#c7d2d8;--acc:#0e5a6b}
@media(prefers-color-scheme:dark){:root{--bg:#10191e;--ink:#e6edf0;--mute:#93a4ad;--rule:#2a3a43;--acc:#6cc3d5}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 Georgia,'Times New Roman',serif}
main{max-width:42rem;margin:0 auto;padding:2rem 1.25rem 4rem}
.time{font:700 clamp(4.5rem,18vw,8rem)/.9 system-ui,sans-serif;letter-spacing:-.04em;color:var(--acc)}
.date{font:600 1.1rem system-ui,sans-serif;margin-top:.5rem}
h2{font:700 1.15rem/1.3 system-ui,sans-serif;margin:2rem 0 .25rem;color:var(--acc)}
.lead{font-size:1.15rem;border-top:1px solid var(--rule);padding-top:1rem;margin:1.5rem 0 0}
.markets{border-top:1px solid var(--rule);border-bottom:1px solid var(--rule);padding:.8rem 0 1rem;margin:1.25rem 0}
.markets h2{margin:.2rem 0 .6rem}
.market-grid{display:grid;grid-template-columns:1fr 1fr;gap:.25rem 1rem}
.market-row{display:flex;justify-content:space-between;gap:.5rem;padding:.3rem 0;border-bottom:1px solid var(--rule);font: .9rem/1.4 system-ui,sans-serif}
.market-name{font-weight:600}
.market-value{text-align:right;white-space:nowrap}
.market-change{display:block;font-size:.82rem;color:var(--mute)}
.market-meta{font:.75rem system-ui,sans-serif;color:var(--mute);margin-top:.6rem}
@media(max-width:380px){.market-grid{grid-template-columns:1fr}}
article{border-top:1px solid var(--rule);padding:1.25rem 0}
h3{font:700 1.25rem/1.3 system-ui,sans-serif;margin:0 0 .4rem}
p{margin:.4rem 0}
.why{color:var(--mute)}
.impact-title{font:700 .9rem/1.3 system-ui,sans-serif;margin:.8rem 0 .1rem;color:var(--acc);text-transform:uppercase;letter-spacing:.03em}
.impact{margin:.2rem 0 .7rem;padding:0 0 0 1.1rem;font:.95rem/1.5 system-ui,sans-serif}
.impact li{margin:.3rem 0}
.impact b{color:var(--acc)}
.src{font:.85rem system-ui,sans-serif}
.src a{color:var(--acc);margin-right:1rem}
details{border-top:1px solid var(--rule);padding:1rem 0}
summary{cursor:pointer;font:600 1rem system-ui,sans-serif}
a:focus-visible,summary:focus-visible{outline:2px solid var(--acc);outline-offset:3px}
footer{color:var(--mute);font:.8rem system-ui,sans-serif;margin-top:2rem}"""


def esc(s):
    return html.escape(str(s or ""))


def link(u):
    return u if str(u).startswith(("https://", "http://")) else "#"


def story(s):
    items = "".join(
        f'<li><b>{esc(i.get("area"))}:</b> {esc(i.get("effect"))}</li>'
        for i in s.get("impact", []) if isinstance(i, dict)
    )
    impact = f'<div class="impact-title">Implikasjoner</div><ul class="impact">{items}</ul>' if items else ""
    links = " ".join(
        f'<a href="{esc(link(x.get("url")))}" rel="noopener">{esc(x.get("name"))}{PW if x.get("paywall") else ""}</a>'
        for x in s.get("sources", [])
    )
    return (f'<article><h3>{esc(s.get("title"))}</h3><p>{esc(s.get("summary"))}</p>'
            f'<p class="why"><b>{esc(s.get("region"))}:</b> {esc(s.get("why_it_matters"))}</p>'
            f'{impact}<p class="src">{links}</p></article>')


def market_section(e):
    markets = e.get("markets", [])
    if not markets:
        return ""
    rows = []
    for m in markets:
        value = m.get("value")
        value_text = f'{value:,.2f}'.replace(",", " ") if isinstance(value, (int, float)) else "Ikke tilgjengelig"
        change = m.get("change_pct")
        if isinstance(change, (int, float)):
            change_text = f'{change:+.2f}% siden forrige brief'
        elif m.get("previous_missing"):
            change_text = "Ingen tidligere måling"
        else:
            change_text = "Endring ikke tilgjengelig"
        unit = f' {esc(m.get("unit"))}' if m.get("unit") else ""
        status = m.get("status", "")
        quote_time = f'<span class="market-change">{esc(m.get("timestamp") or "Tidspunkt ukjent")} · {esc(status)}</span>'
        rows.append(
            f'<div class="market-row"><span class="market-name">{esc(m.get("name"))}</span>'
            f'<span class="market-value">{value_text}{unit}<span class="market-change">{change_text}</span>{quote_time}</span></div>'
        )
    stamp = esc(e.get("market_checked", ""))
    return ('<section class="markets"><h2>Markedsoversikt</h2><div class="market-grid">'
            + "".join(rows) + '</div><div class="market-meta">Siste tilgjengelige notering. Tidspunkt for innhenting: '
            + stamp + '. Prosentendring sammenlignet med forrige publiserte brief. Kilde: Yahoo Finance.</div></section>')


def body(e):
    html_body = f'<p class="lead">{esc(e.get("overview"))}</p>' + market_section(e)
    economic = e.get("stories", [])
    if economic:
        html_body += '<h2>Økonomi</h2>' + "".join(story(x) for x in economic)
    general = e.get("general_stories", [])
    if general:
        html_body += '<h2>Andre viktige nyheter</h2>' + "".join(story(x) for x in general)
    return html_body


def label(e):
    d = datetime.strptime(e["date"], "%Y-%m-%d")
    return f"{DAYS[d.weekday()]} {d.day}. {MONTHS[d.month - 1]}"


def render(editions):
    new, old = editions[0], editions[1:]
    older = "".join(
        f'<details><summary>{label(e)} kl. {e["hour"]:02d}:00</summary>{body(e)}</details>' for e in old
    )
    return f"""<!doctype html><html lang="no"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Økonomibrief</title><style>{CSS}</style></head><body><main><header><div class="time">{new["hour"]:02d}:00</div><div class="date">{label(new)}</div></header>{body(new)}{older}<footer>Generert automatisk av Gemini fra overskrifter og åpne kilder ({esc(new["generated"])}). Les originalsakene før du bruker innholdet i beslutninger.</footer></main></body></html>"""


MARKET_ASSETS = [
    ("Brent-olje", "BZ=F", "USD/fat"),
    ("Oslo Børs (OSEBX)", "^OSEBX", "indekspoeng"),
    ("S&P 500", "^GSPC", "indekspoeng"),
    ("Nasdaq Composite", "^IXIC", "indekspoeng"),
    ("Dow Jones", "^DJI", "indekspoeng"),
    ("STOXX Europe 600", "^STOXX", "indekspoeng"),
    ("Nikkei 225", "^N225", "indekspoeng"),
    ("Hang Seng", "^HSI", "indekspoeng"),
]


def fetch_market_snapshot(previous_editions, now):
    previous = {}
    for edition in previous_editions:
        for item in edition.get("markets", []):
            if item.get("symbol") and isinstance(item.get("value"), (int, float)):
                previous.setdefault(item["symbol"], item["value"])
        if previous:
            break

    results = []
    for name, symbol, unit in MARKET_ASSETS:
        item = {"name": name, "symbol": symbol, "unit": unit, "value": None,
                "change_pct": None, "timestamp": None, "previous_missing": symbol not in previous}
        try:
            if symbol == "^OSEBX":
                # Yahoo Finance returnerer ikke OSEBX pålitelig. Bruk Euronexts offisielle indeksoversikt.
                euronext_url = "https://live.euronext.com/nb/markets/oslo/indices/list"
                req = Request(euronext_url, headers={"User-Agent": "Mozilla/5.0 (compatible; Okonomibrief/1.0)"})
                with urlopen(req, timeout=15) as response:
                    page = response.read().decode("utf-8", errors="replace")
                matching_rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, flags=re.I | re.S)
                found = None
                for row in matching_rows:
                    cells = [html.unescape(re.sub(r"<[^>]+>", " ", cell)).strip() for cell in
                             re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, flags=re.I | re.S)]
                    cells = [re.sub(r"\s+", " ", cell) for cell in cells]
                    if len(cells) >= 6 and cells[2] == "OSEBX" and "Benchmark" in cells[0]:
                        found = cells
                        break
                if not found:
                    raise RuntimeError("Fant ikke OSEBX i Euronexts indeksoversikt")
                raw_price = re.sub(r"[^0-9,.-]", "", found[3]).replace(".", "").replace(",", ".")
                item["value"] = float(raw_price)
                raw_time = found[5]
                quote_dt = None
                for fmt in ("%d %b %Y", "%d %B %Y"):
                    try:
                        quote_dt = datetime.strptime(raw_time, fmt).replace(tzinfo=OSLO)
                        break
                    except ValueError:
                        pass
                if quote_dt:
                    item["timestamp"] = quote_dt.strftime("%d.%m kl. %H:%M")
                else:
                    item["timestamp"] = raw_time
                item["status"] = "Stengt – siste handel" if quote_dt and (now - quote_dt).total_seconds() > 2700 else "Siste handel"
                if symbol in previous and previous[symbol]:
                    item["change_pct"] = (item["value"] / previous[symbol] - 1) * 100
                results.append(item)
                continue

            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?range=5d&interval=1d"
            req = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Okonomibrief/1.0)"})
            with urlopen(req, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
            chart = payload.get("chart", {})
            if chart.get("error") or not chart.get("result"):
                raise RuntimeError(str(chart.get("error") or "Mangler markedsdata"))
            meta = chart["result"][0].get("meta", {})
            price = meta.get("regularMarketPrice")
            timestamp = meta.get("regularMarketTime")
            if price is None:
                closes = chart["result"][0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
                price = next((x for x in reversed(closes) if x is not None), None)
                times = chart["result"][0].get("timestamp", [])
                timestamp = next((x for x in reversed(times) if x is not None), timestamp)
            if price is None:
                raise RuntimeError("Ingen gyldig kurs")
            item["value"] = float(price)
            quote_dt = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(OSLO) if timestamp else None
            item["timestamp"] = quote_dt.strftime("%d.%m kl. %H:%M") if quote_dt else None
            item["status"] = "Stengt – siste handel" if quote_dt and (now - quote_dt).total_seconds() > 2700 else "Siste handel"
            if symbol in previous and previous[symbol]:
                item["change_pct"] = (item["value"] / previous[symbol] - 1) * 100
        except Exception as err:
            print(f"Markedsdata {name} ({symbol}) feilet: {err}", file=sys.stderr)
            item["error"] = str(err)
            item["previous_missing"] = False
        results.append(item)
    return results


def main():
    now = datetime.now(OSLO)
    force = os.environ.get("FORCE") == "1"
    # Planlagte kjøringer identifiseres fra cron-uttrykket, slik at forsinkelser
    # hos GitHub ikke gjør at en utgave hoppes over; ID-sjekken hindrer dubletter.
    schedule = os.environ.get("SCHEDULE", "").strip()
    if not force and schedule:
        # Bruk cron-tidspunktet, ikke runnerens faktiske starttid: GitHub kan
        # starte scheduled workflows flere timer forsinket.
        try:
            utc_hour = int(schedule.split()[1])
            utc_offset = int(now.utcoffset().total_seconds() // 3600)
            scheduled_local_hour = (utc_hour + utc_offset) % 24
        except (IndexError, ValueError, AttributeError):
            sys.exit(f"Ugyldig schedule-verdi: {schedule!r}")

        # Godta kun cron-tidspunktet som tilsvarer nøyaktig 08:00 eller 20:00
        # i Europe/Oslo. De alternative UTC-tidene håndterer sommertid/vintertid,
        # men skal ikke opprette en ekstra utgave.
        if utc_hour == (8 - utc_offset) % 24:
            hour = 8
        elif utc_hour == (20 - utc_offset) % 24:
            hour = 20
        else:
            print(
                f"Cron {utc_hour:02d}:xx UTC er ikke riktig for norsk "
                f"08:00/20:00 med UTC-offset {utc_offset:+d}; hopper over."
            )
            return
    elif not force:
        # Ved push utenfor utgivelsesvinduet skal vi ikke lage en utgave.
        if 8 <= now.hour < 13:
            hour = 8
        elif 20 <= now.hour < 24:
            hour = 20
        else:
            print("Utenfor morgen- og kveldsøkten, hopper over.")
            return
    else:
        hour = 8 if now.hour < 14 else 20

    ed_id = f"{now:%Y-%m-%d}-{hour:02d}"
    editions = json.load(open(EDITIONS, encoding="utf-8")) if os.path.exists(EDITIONS) else []
    if any(e["id"] == ed_id for e in editions) and not force:
        print("Utgaven finnes allerede.")
        return
    if hour == 8:
        window_start = (now.replace(hour=20, minute=0, second=0, microsecond=0) - timedelta(days=1)).astimezone(timezone.utc)
    else:
        window_start = now.replace(hour=8, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

    lines = [ln for s in SOURCES for ln in fetch(*s, window_start)]
    general_lines = [ln for s in GENERAL_SOURCES for ln in fetch(*s, window_start)[:12]]
    general_lines += open_coverage(general_lines)
    lines += open_coverage(lines)
    lines = balance_sources(lines, max_per_source=7)
    general_lines = balance_sources(general_lines, max_per_source=5)
    if len(lines) < 10:
        sys.exit("For få overskrifter hentet, avbryter.")
    data = summarize(lines, general_lines, f"{now:%d.%m.%Y} kl. {hour:02d}:00")

    # Forhindre at den generelle seksjonen blir fylt med økonomikilder.
    allowed_general_sources = {
        name for name, _, _, _ in GENERAL_SOURCES
    } | {"Reuters", "Associated Press", "AP", "BBC", "NRK", "CNBC International"}
    # Økonomidelen skal være bred: maks 2 saker der E24 er eneste kilde.
    e24_only = 0
    balanced_stories = []
    for st in data.get("stories", []):
        source_names = {
            src.get("name") for src in st.get("sources", [])
            if isinstance(src, dict)
        }
        if source_names == {"E24"}:
            if e24_only >= 2:
                continue
            e24_only += 1
        balanced_stories.append(st)
    data["stories"] = balanced_stories[:8]

    data["general_stories"] = [
        story for story in data.get("general_stories", [])
        if any(
            src.get("name") in allowed_general_sources
            for src in story.get("sources", [])
            if isinstance(src, dict)
        )
    ][:3]

    markets = fetch_market_snapshot(editions, now)
    ed = {"id": ed_id, "hour": hour, "date": f"{now:%Y-%m-%d}", "generated": now.strftime("%d.%m.%Y %H:%M"),
          "market_checked": now.strftime("%d.%m.%Y %H:%M"), "markets": markets, **data}
    editions = sorted([e for e in editions if e["id"] != ed_id] + [ed], key=lambda e: e["id"], reverse=True)[:KEEP]
    os.makedirs("docs", exist_ok=True)
    json.dump(editions, open(EDITIONS, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    open("docs/index.html", "w", encoding="utf-8").write(render(editions))
    if out := os.environ.get("GITHUB_OUTPUT"):
        open(out, "a").write("new=true\n")


if __name__ == "__main__":
    main()