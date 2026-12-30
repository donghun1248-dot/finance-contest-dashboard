"""Refresh the public contest feed. Python 3.10+ and the standard library."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
KST = timezone(timedelta(hours=9))
AGENT = "FinanceContestDashboard"
COMPETITION = re.compile(r"공모전|공모\s*대회|경시대회|경진대회|현상\s*공모|논문\s*대회|모의\s*투자|투자\s*대회|해커톤|챌린지|콘테스트|\bchallenge\b", re.I)
FINANCE = re.compile(r"금융|경제|자산운용|모의\s*투자|증권|트레이딩|투자\s*대회|파생상품|핀테크|보험|통화정책|기준금리|자본시장|재무\s*설계|재무\s*상담|회계|세법|신용평가|\bfinance\b|CFA Institute Research Challenge", re.I)
NOISE = re.compile(r"채용공고|채용연계형|인턴\s*모집|청년인턴|서포터[즈스]|기자단|동아리|부원\s*모집|수상작|수상자|결과|입상자|시상식|결선\s*진출|본선\s*진출|설명회|자료\s*제출\s*방법|미술\s*공모전|뮤직비디오|지방정부.*공모전|사업\s*공모전|입찰|용역\s*업체")
STUDENT = re.compile(r"대학(?:\(원\))?생|학부생|대학(?:교)?\s*(?:재학|휴학|\(학부\))|만\s*19세\s*이상|누구나|일반인|제한\s*없음")
DATE = r"(?:20)?\d{2}\s*(?:[./-]|년)\s*\d{1,2}\s*(?:[./-]|월)\s*\d{1,2}"
MONTH_DAY = r"\d{1,2}\s*(?:[./-]|월)\s*\d{1,2}"
PERIOD = re.compile(rf"(?<!\d)({DATE})\s*[.일]?(?:\s*\([월화수목금토일]\))?(?:\s+\d{{1,2}}:\d{{2}})?\s*[~～∼–—]\s*({DATE}|{MONTH_DAY})(?![\d./-]\d)")
PERIOD_LABEL = re.compile(r"신청\s*및\s*출품\s*기간|(?:참가\s*)?(?:신청|접수|응모|모집|공모)\s*(?:서\s*)?(?:기간|접수)|참가\s*신청")
PUBLIC_BOARDS = {
    "cfa": (r"/notice/[^/]+/?", None),
    "cfe": (r"/bbs/bbsDetail\.php", "idx"),
    "fss": (r"/edu/bbs/B0000269/view\.do", "nttId"),
    "kofia": (r"/brd/m_17/view\.do", "seq"),
    "gcontest": (r"/front/m/comp/view/\d+", None),
    "kfif": (r"/news/notice/_/\d+/view", None),
}
CONTEST_PAGES = {
    "kiwoom": re.compile(r"대회명\s+(.{3,100}?)\s+참가\s*대상"),
    "db-gaps": re.compile(r"(20\d{2}\s+제\s*\d+\s*회\s+DB\s+GAPS\s+투자대회)", re.I),
}


def clean(value):
    return " ".join(value.split())


class Page(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.anchors = []
        self.anchor = None
        self.script = None
        self.structured = []
        self.metadata = {}
        self.public_contest_title = ""
        self.feed(content)
        self.close()
        self.text = clean(" ".join(self.parts))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            self.anchor = (values, [])
        if tag == "img" and self.anchor and values.get("alt"):
            self.anchor[0].setdefault("image-alt", values["alt"])
        if tag == "meta" and values.get("property") and values.get("content"):
            self.metadata[values["property"]] = values["content"]
        if tag == "input" and values.get("name") == "program_nm" and values.get("value"):
            self.public_contest_title = clean(values["value"])
        if tag in {"script", "style"}:
            self.script = values.get("type", "") if tag == "script" else ""

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            attrs, parts = self.anchor
            self.anchors.append((attrs, clean(" ".join(parts))))
            self.anchor = None
        if tag in {"script", "style"}:
            self.script = None

    def handle_data(self, text):
        if self.script == "application/ld+json":
            try:
                self.structured.append(json.loads(text))
            except json.JSONDecodeError:
                pass
        if self.script is None:
            self.parts.append(text)
            if self.anchor:
                self.anchor[1].append(text)


def request(url, limit=4_000_000):
    req = Request(url, headers={"User-Agent": AGENT + "/1.0", "Accept": "text/html,application/rss+xml,text/plain,*/*;q=0.5"})
    with urlopen(req, timeout=14) as response:
        encoding = response.headers.get_content_charset() or "utf-8"
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response too large")
        return data.decode(encoding, errors="replace")


class PublicSource:
    def __init__(self, url):
        self.host = urlsplit(url).netloc
        self.last_request = 0
        self.robots = RobotFileParser()
        try:
            content = request(f"https://{self.host}/robots.txt", limit=256_000)
        except HTTPError as error:
            if error.code in (401, 403):
                self.robots.disallow_all = True
                return
            if error.code not in (404, 410):
                raise
            content = ""
        self.robots.parse(content.splitlines())
        groups = [*self.robots.entries, self.robots.default_entry]
        for group in groups:
            if group is not None:
                group.rulelines.sort(key=lambda rule: (-len(rule.path), not rule.allowance))

    def read_raw(self, url):
        if urlsplit(url).netloc != self.host or not self.robots.can_fetch(AGENT, url):
            raise ValueError("URL outside the public collection scope")
        delay = self.robots.crawl_delay(AGENT) or 0.5
        time.sleep(max(0, self.last_request + delay - time.monotonic()))
        self.last_request = time.monotonic()
        return request(url)

    def read(self, url):
        return Page(self.read_raw(url))


def date_from_text(text):
    items = [int(value) for value in re.findall(r"\d+", text)]
    if items[0] < 100:
        items[0] += 2000
    try:
        return date(*items).isoformat()
    except ValueError:
        return None


def parsed_period(match):
    opens = date_from_text(match[1])
    end = match[2]
    if opens and re.fullmatch(MONTH_DAY, end):
        year = int(opens[:4])
        closes = date_from_text(f"{year}-{end}")
        if closes and closes < opens and opens[5:7] == "12" and closes[5:7] == "01":
            closes = date_from_text(f"{year + 1}-{end}")
    else:
        closes = date_from_text(end)
    return (opens, closes) if opens and closes and opens <= closes else (None, None)


def find_period(text, title=""):
    for label in PERIOD_LABEL.finditer(text):
        following = text[label.end():label.end() + 120].lstrip(" :：")
        match = PERIOD.match(following)
        if not match:
            # More distant dates in the same notice may be results or award dates.
            continue
        opens, closes = parsed_period(match)
        if closes:
            return opens, closes
    match = PERIOD.search(title)
    if match and PERIOD_LABEL.search(title[:match.start()]):
        opens, closes = parsed_period(match)
        if closes:
            return opens, closes
    return None, None


def relevant(title):
    theme = re.sub(r"\[매일경제\]|매일경제|매경|하나금융그룹", "", title)
    return bool(COMPETITION.search(theme) and FINANCE.search(theme) and not NOISE.search(theme))


def fields(text, label, width):
    match = re.search(label, text)
    return text[match.end():match.end() + width] if match else ""


def contest_categories(title):
    mapping = {
        "경제·정책": r"경제|통화정책|기준금리|정책",
        "보험·은행": r"금융|보험|은행|신용",
        "투자·자산운용": r"증권|투자|트레이딩|자산운용|파생상품|자본시장|CFA Institute Research Challenge",
        "핀테크·데이터": r"핀테크|데이터|디지털|AI|해커톤",
        "금융교육": r"금융교육|금융\s*콘테스트",
        "회계·세무": r"회계|세법|세무",
        "재무설계": r"재무\s*설계|재무\s*상담|AFPK",
    }
    return [name for name, pattern in mapping.items() if re.search(pattern, title, re.I)] or ["금융 일반"]


def normalize(text):
    return re.sub(r"[^가-힣a-z0-9]", "", text.lower())


def identity(title):
    match = re.search(r"제?\s*(\d+)\s*회", title)
    edition = match[1] if match else ""
    simple = normalize(title)
    if "db보험금융공모전" in simple and edition:
        return "db-" + edition
    if "통화정책경시대회" in simple and edition:
        return "bok-" + edition
    if "키움증권" in simple and "트레이딩에이전트해커톤" in simple and edition:
        return "kiwoom-trading-" + edition
    if "dbgaps" in simple and "투자대회" in simple and edition:
        return "db-gaps-" + edition
    year = re.search(r"20\d{2}", title)
    if "cfainstituteresearchchallenge" in simple and year:
        return "cfa-research-" + year[0]
    for family in ("증권파생상품경시대회", "금융감독원금융공모전"):
        if family in simple and (edition or year):
            return family + "-" + (edition or year[0])
    simple = re.sub(r"\s*(?:공모요강|개최\s*안내|참가자\s*모집)\s*$", "", title)
    return "contest-" + sha256(normalize(simple).encode("utf-8")).hexdigest()[:18]


def item(title, url, source, today, *, detail="", published=None, known=False, organizer=None):
    opens, deadline = find_period(detail, title)
    audience = fields(detail, r"응모\s*대상|참여\s*대상|공모\s*대상|참가\s*대상|응모\s*자격|참가\s*자격", 90)
    audience = re.split(r"접수\s*기간|모집\s*기간|주최|공모\s*주제|홈페이지|활동\s*혜택", audience)[0]
    eligible = known or bool(STUDENT.search(audience) or STUDENT.search(title))
    if deadline and deadline < (today - timedelta(days=31)).isoformat():
        return None
    if not deadline and (not eligible or not published or published < (today - timedelta(days=21)).isoformat()):
        return None
    label = re.split(r"\s*\(\s*\*?\s*(?:신청|접수|출품)", title, maxsplit=1)[0].strip()
    return {
        "id": identity(label), "title": label, "url": url, "source": source["name"],
        "sourceId": source["id"], "organizer": organizer,
        "categories": contest_categories(label), "opens": opens, "deadline": deadline,
        "official": source.get("official", False), "published": published, "firstSeen": today.isoformat(),
        "eligibility": "대학생 참가 가능 여부를 원문에서 확인하세요." if not eligible else None,
        "needsReview": not eligible,
    }


def db_candidates(page, base, today):
    for attrs, title in page.anchors:
        notice = attrs.get("data-id", "")
        if not re.fullmatch(r"AN\d{16}", notice):
            continue
        published = date_from_text(f"{notice[2:6]}-{notice[6:8]}-{notice[8:10]}")
        if relevant(title) and "공모요강" in title and published >= (today - timedelta(days=370)).isoformat():
            url = urljoin(base, "fecNoticeDetail?" + urlencode({"id": notice, "page": 1}))
            yield title, url, published


def bok_candidates(content, today):
    try:
        rss = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise ValueError("invalid BOK RSS") from error
    if rss.find("channel") is None:
        raise ValueError("BOK RSS channel not found")
    for entry in rss.findall("./channel/item"):
        title = clean(entry.findtext("title", ""))
        if not relevant(title) or not re.search(r"개최|현상\s*공모|참가.*모집", title):
            continue
        url = entry.findtext("link", "").strip()
        if urlsplit(url).hostname != "www.bok.or.kr":
            continue
        year = re.search(r"\b(20\d{2})\s*년?", title)
        if year and int(year[1]) < today.year:
            continue
        try:
            published = parsedate_to_datetime(entry.findtext("pubDate", "")).date().isoformat()
        except (TypeError, ValueError):
            published = None
        yield title, url, published


def structured_items(value):
    if isinstance(value, list):
        for element in value:
            yield from structured_items(element)
    elif isinstance(value, dict):
        if value.get("@type") == "ListItem":
            yield value.get("item", value)
        for key in ("@graph", "itemListElement"):
            if key in value:
                yield from structured_items(value[key])


def catalog_candidates(page, base, source_id):
    base_host = urlsplit(base).netloc
    options = [(data.get("name", ""), data.get("url", ""))
               for payload in page.structured for data in structured_items(payload)]
    options.extend((title, attrs.get("href") or "") for attrs, title in page.anchors)
    for title, href in options:
        if not title or not href:
            continue
        url = urljoin(base, href)
        address = urlsplit(url)
        if address.netloc != base_host:
            continue
        if source_id == "linkareer" and re.fullmatch(r"/activity/\d+", address.path):
            yield title, f"https://{base_host}{address.path}"
        if source_id == "wevity":
            params = parse_qs(address.query)
            if params.get("c") == ["find"] and params.get("gbn") in (["view"], ["viewok"]) and re.fullmatch(r"\d+", params.get("ix", [""])[0]):
                query = urlencode({"c": "find", "s": "1", "gbn": params["gbn"][0], "ix": params["ix"][0]})
                yield title, f"https://{base_host}/?{query}"


def thinkgood_candidates(page, base):
    host = urlsplit(base).netloc
    choices = [(entry.get("name", ""), entry.get("url", ""))
               for payload in page.structured for entry in structured_items(payload)]
    choices.extend((title or attrs.get("image-alt", ""), attrs.get("data-inner_link") or attrs.get("href") or "")
                   for attrs, title in page.anchors)
    for title, href in choices:
        if not href:
            continue
        address = urlsplit(urljoin(base, href))
        notice = parse_qs(address.query).get("contest_pk", [""])[0]
        if address.netloc in {"thinkcontest.com", "www.thinkcontest.com"} and address.path == "/thinkgood/user/contest/view.do" and notice.isdigit():
            yield title, f"https://{host}{address.path}?contest_pk={notice}"


def young_candidates(content, base):
    # The public listing embeds its contest card data as JSON in the HTML.
    decoder = json.JSONDecoder()
    for script in re.finditer(r"self\.__next_f\.push\(\s*(?=\[1,)", content):
        try:
            payload, _ = decoder.raw_decode(content[script.end():])
        except json.JSONDecodeError:
            continue
        if len(payload) < 2 or not isinstance(payload[1], str):
            continue
        chunk = payload[1]
        for card in re.finditer(r'\{"type":"(?:post|ad)","data":\{', chunk):
            try:
                entry, _ = decoder.raw_decode(chunk[card.start():])
            except json.JSONDecodeError:
                continue
            data = entry["data"]
            if data.get("category") == "공모전" and data.get("is_approved") and not data.get("is_expired"):
                if isinstance(data.get("id"), int) and isinstance(data.get("title"), str):
                    yield data["title"], urljoin(base, f"/posts/{data['id']}")


def board_candidates(page, source):
    base = source["url"]
    source_id = source["id"]
    host = urlsplit(base).netloc
    for attrs, title in page.anchors:
        if not title:
            continue
        if source_id == "ifpk":
            notice = re.fullmatch(r"fnViewDetail\((\d+)\);return false;", attrs.get("onclick", ""))
            if notice:
                url = urljoin(base, "/?" + urlencode({"data_usn": notice[1], "mnu_usn": 67, "mode": "view", "page_no": 1}))
                yield title, url
            continue
        if source_id == "dbfoundation":
            notice = attrs.get("data-id", "")
            if re.fullmatch(r"AN\d{16}", notice):
                url = urljoin(base, "noticeDetail?" + urlencode({"id": notice, "page": 1}))
                yield re.sub(r"^(?:일반|진행중|마감)\s+|\s+20\d{2}-\d{2}-\d{2}$", "", title), url
            continue

        pattern, required_query = PUBLIC_BOARDS[source_id]
        url = urljoin(base, attrs.get("href") or "")
        address = urlsplit(url)
        if address.netloc != host or not re.fullmatch(pattern, address.path):
            continue
        if not required_query or required_query in parse_qs(address.query):
            yield title, url


def collect(source, today):
    source_id = source["id"]
    base = source["url"]
    client = PublicSource(base)
    if source_id in CONTEST_PAGES:
        page = client.read(base)
        match = CONTEST_PAGES[source_id].search(page.text)
        if not match or not relevant(match[1]):
            raise ValueError("official contest page not found")
        if not find_period(page.text)[1]:
            raise ValueError("registration period not found")
        record = item(match[1], base, source, today, detail=page.text, known=True,
                      organizer=source.get("organizer", source["name"]))
        return [record] if record else []
    if source_id == "db":
        page = client.read(base)
        if not any(attrs.get("data-id", "").startswith("AN") for attrs, _ in page.anchors):
            raise ValueError("official notice list not found")
        return [record for title, url, published in db_candidates(page, base, today)
                if (record := item(title, url, source, today, published=published, known=True,
                                   organizer="DB김준기문화재단"))]
    if source_id == "bok":
        candidates = list(bok_candidates(client.read_raw(source["feed"]), today))
    elif source_id == "thinkgood":
        listing = list(thinkgood_candidates(client.read(base), base))
        if not listing:
            raise ValueError("featured contest list not found")
        candidates = [(title, url, None) for title, url in listing if not title or relevant(title)]
    elif source_id == "young":
        listing = [pair for page in (1, 2, 3)
                   for pair in young_candidates(client.read_raw(f"{base}?page={page}"), base)]
        if not listing:
            raise ValueError("public contest cards not found")
        candidates = [(title, url, None) for title, url in listing if relevant(title)]
    elif source_id in PUBLIC_BOARDS or source_id in ("ifpk", "dbfoundation"):
        listing = list(board_candidates(client.read(base), source))
        if not listing:
            raise ValueError("public notice list not found")
        candidates = [(title, url, None) for title, url in listing if relevant(title)]
    else:
        pages = [base]
        if source_id == "wevity":
            pages = [f"{base}&" + urlencode({"sp": "contents", "sw": term})
                     for term in ("금융", "모의투자", "경제")]
        catalog = [pair for url in pages for pair in catalog_candidates(client.read(url), url, source_id)]
        if not catalog:
            raise ValueError("contest list not found")
        candidates = [(title, url, None) for title, url in catalog if relevant(title)]
    results = []
    unique = {}
    for title, url, published in candidates:
        unique.setdefault(url, (title, published))
    errors = []
    for url, (title, published) in list(unique.items())[:10]:
        try:
            detail = client.read(url)
        except (OSError, ValueError) as error:
            errors.append(error)
            continue
        published = published or detail.metadata.get("article:published_time", "")[:10] or None
        if source_id == "gcontest":
            title = detail.metadata.get("og:title", "")
            if not relevant(title):
                continue
        if source_id == "thinkgood":
            title = detail.public_contest_title or title
            if not relevant(title):
                continue
        official = source.get("official", False)
        known = source_id in ("bok", "cfa") or (
            source_id == "fss" and re.search(r"제\s*\d+\s*회\s*금융공모전", title)
        )
        record = item(title, url, source, today, detail=detail.text, published=published,
                      known=known, organizer=source["name"] if official else None)
        if record:
            results.append(record)
    if errors:
        raise ValueError(f"{len(errors)} contest detail page(s) unavailable: {errors[0]}")
    return results


def refresh(seed, previous, now, offline):
    history = {source["id"]: source for source in previous.get("sources", [])}
    sources = [dict(source) for source in seed["sources"]]
    records = {record["id"]: dict(record) for record in seed["contests"]}
    curated = set(records)
    for past in previous.get("contests", []):
        if not past.get("sourceId") or not relevant(past["title"]):
            continue
        if past["id"] in records:
            if not records[past["id"]].get("official") or not past.get("official"):
                continue
            for key in ("opens", "deadline", "firstSeen", "sourceId"):
                if past.get(key):
                    records[past["id"]][key] = past[key]
        elif past.get("deadline", None) or past.get("firstSeen", "") >= (now.date() - timedelta(days=21)).isoformat():
            records[past["id"]] = past
    stamp = now.isoformat(timespec="seconds")
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {
            source["id"]: executor.submit(collect, source, now.date())
            for source in sources if not offline and source["state"] == "pending"
        }
        for source in sources:
            old = history.get(source["id"], {})
            for field in ("state", "lastSuccess"):
                if field in old and source["state"] != "manual":
                    source[field] = old[field]
            job = jobs.get(source["id"])
            if not job:
                continue
            try:
                current = job.result()
            except (OSError, ValueError) as error:
                source["state"] = "failed"
                print(f"{source['id']}: {error}", file=sys.stderr)
                continue
            source.update(state="ready", lastSuccess=stamp)
            print(f"{source['id']}: {len(current)} matching notice(s)")
            for record in current:
                existing = records.get(record["id"])
                if existing is None:
                    records[record["id"]] = record
                    continue
                if record["id"] in curated and not record["official"]:
                    continue
                if existing.get("sourceId") not in (None, source["id"]) and not record["official"]:
                    continue
                if record["id"] in curated:
                    for key in ("opens", "deadline", "sourceId"):
                        if record.get(key):
                            existing[key] = record[key]
                    continue
                records[record["id"]] = {
                    **existing, **{key: value for key, value in record.items() if value is not None},
                    "firstSeen": existing.get("firstSeen") or record["firstSeen"],
                }

    active = [normalize((record.get("organizer") or "") + record["title"]) for record in records.values()
              if not record.get("watch") and record.get("deadline", "") and record["deadline"] >= now.date().isoformat()]
    shown = [record for record in records.values()
             if not record.get("watch") or not any(
                 record["watch"] in title and normalize(record.get("watchOrganizer", "")) in title
                 for title in active
             )]
    return {"reviewedOn": seed["reviewedOn"], "checkedAt": previous.get("checkedAt") if offline else stamp,
            "sources": sources, "contests": shown}


def write(path, content):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="rebuild from existing feed and curated notices")
    options = parser.parse_args()
    seed = json.loads((ROOT / "seed.json").read_text(encoding="utf-8"))
    output = SITE / "contests.json"
    previous = json.loads(output.read_text(encoding="utf-8")) if output.is_file() else {}
    feed = refresh(seed, previous, datetime.now(KST), options.offline)
    data = json.dumps(feed, ensure_ascii=False, indent=2)
    write(output, data + "\n")
    write(SITE / "data.js", "window.contestFeed = " + data + ";\n")


if __name__ == "__main__":
    main()
