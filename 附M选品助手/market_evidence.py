"""美国行业月报与消费品规则。出网参数全部取自本模块的公开目录。"""

import io
import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


SNAPSHOTS = Path(__file__).with_name("market_snapshots.json")
AGENT = "BuyerEvidenceResearch/1.0"
CENSUS = "https://www.census.gov/retail/marts/www/marts_current.xlsx"
CENSUS_ARCHIVE = "https://www.census.gov/retail/marts/historic_releases.html"
REGISTER = "https://www.federalregister.gov/api/v1/documents.json"
TREND = {
    "apparel": ("MRTSSM448USN", "Retail Sales: Clothing and Clothing Accessories Stores",
                "服装及配饰零售店"),
    "home_furnishings": ("MRTSSM442USN", "Retail Sales: Furniture and Home Furnishings Stores",
                         "家具及家居陈设零售店"),
}
# 趋势证据固定截止在 2026-07：赛题要求外部信息不得晚于 B01 起始日（2026-08-24），
# 因此不随联网更新，避免取到上限之后的观测值。
TREND_CUTOFF = "2026-07-01"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s"
RULE = {
    "toys": ("2024-00741", "Safety Standard Mandating ASTM F963 for Toys",
             "In accordance with those procedures, the Consumer Product Safety Commission (CPSC or Commission) has allowed the revised standard, ASTM F963-23, to become the mandatory toy standard.",
             "CPSC 在该公告中将 ASTM F963-23 列为强制玩具标准。复核时先确认产品适用范围、年龄标示和对应测试资料。"),
    "apparel": ("2023-23388", "Standard for the Flammability of Clothing Textiles",
                "The revisions clarify existing provisions, expand permissible equipment and materials for testing, and update equipment requirements that are outdated.",
                "CPSC 修订了服装纺织品燃烧性能标准中的测试规定。复核时先查面料、用途和豁免条件，再索取适用的检测依据。"),
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _download(url):
    def get(path):
        with urlopen(Request(path, headers={"User-Agent": AGENT}), timeout=6) as response:
            return response.read()

    host = urlsplit(url)
    robots_url = f"{host.scheme}://{host.netloc}/robots.txt"
    parser = RobotFileParser()
    parser.parse(get(robots_url).decode("utf-8-sig").splitlines())
    if not parser.can_fetch(AGENT, url):
        raise ValueError("来源的 robots.txt 未许可读取此地址")
    return get(url)


def _census_result(category, data):
    code, english, chinese = TREND[category]
    with ZipFile(io.BytesIO(data)) as book:
        strings = ["".join(t.text or "" for t in row.findall(".//{*}t"))
                   for row in ElementTree.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet2.xml"))
    rows = {}
    for row in sheet.findall(".//{*}sheetData/{*}row"):
        values = {}
        for cell in row.findall("{*}c"):
            raw = cell.findtext("{*}v")
            if raw is not None:
                column = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                values[column] = strings[int(raw)] if cell.get("t") == "s" else raw
        rows[int(row.attrib["r"])] = values
    if "Estimated Change in Monthly Sales" not in rows[1]["A"] or "Advance" not in rows[8]["C"]:
        raise ValueError("月报表头已变化，无法确认数据口径")
    source = next((r["A"] for r in rows.values() if "Source:" in r.get("A", "")), "")
    date_match = re.search(r"Survey,\s+([A-Za-z]+ \d{1,2}, \d{4})\.", source)
    if not date_match:
        raise ValueError("月报缺少可核对的发布日期")
    release = datetime.strptime(date_match[1], "%B %d, %Y").date().isoformat()
    row_no = next((i for i, r in rows.items() if r.get("A") == code and english in r.get("B", "")), None)
    if row_no is None:
        raise ValueError("月报缺少对应行业行")
    label = rows[row_no]["B"].strip()
    if not rows[row_no].get("C", "").strip():
        row_no += 1
        if rows[row_no].get("A") or "stores" not in rows[row_no].get("B", ""):
            raise ValueError("月报行业跨行标题已变化")
    month = rows[8]["C"].replace(" Advance", "").strip()
    mom, yoy = float(rows[row_no]["C"]), float(rows[row_no]["D"])
    return dict(source="U.S. Census Bureau", title=rows[1]["A"].strip(), url=CENSUS, published_at=release,
                period=month, quote=f'{label} | {rows[8]["C"]} | C{row_no}: {mom:g}% | D{row_no}: {yoy:g}%',
                conclusion=f"在 {month} 的预估中，美国{chinese}销售额经季节调整后环比 {mom:+.1f}%，同比 {yoy:+.1f}%。行业销售额用于决定是否补查市场背景，无法据此确认某款热销。",
                time_basis="美国全国行业月报，含节假日与交易日调整，未扣除价格变化。仅作为报告发布日期后可查的背景；脱敏赛题批次没有日历映射。",
                locator=f"Table 2. NAICS {code}，C{row_no} 对比 {rows[11]['C']}，D{row_no} 对比 {rows[11]['D']}。当前表随月更新，旧期表待官方归档后按统计月份查找。",
                archive_url=CENSUS_ARCHIVE,
                source_sha256=sha256(data).hexdigest())


def _fred_result(category, data):
    series, name, chinese = TREND[category]
    rows = []
    for line in data.decode("utf-8", "replace").splitlines()[1:]:
        parts = line.split(",")
        if len(parts) != 2 or not parts[1].strip() or parts[1].strip() == ".":
            continue
        try:
            rows.append((parts[0].strip(), float(parts[1])))
        except ValueError:
            continue
    upto = [r for r in rows if r[0] <= TREND_CUTOFF]
    if len(upto) < 13:
        raise ValueError("序列长度不足，无法计算同比")
    day, last = upto[-1]
    _, prev = upto[-2]
    match = [v for d, v in upto if d == str(int(day[:4]) - 1) + day[4:]]
    if not match:
        raise ValueError("缺少去年同月观测，无法计算同比")
    yoy_base = match[-1]
    mom = (last / prev - 1.0) * 100.0
    yoy = (last / yoy_base - 1.0) * 100.0
    month = day[:7]
    label = "%s年%d月" % (month[:4], int(month[5:]))
    return dict(source="U.S. Census Bureau · Advance Monthly Retail Trade（FRED 发布）",
                title=name, url=FRED % series, published_at="2026-08（统计期次月）",
                period=label,
                quote="%s | %s | %.0f 百万美元 | 环比 %+.1f%% | 同比 %+.1f%%"
                      % (series, month, last, mom, yoy),
                conclusion="%s在%s的零售额经季节调整后环比 %+.1f%%、同比 %+.1f%%。"
                           "行业总额只说明类目景气，无法据此确认某款热销。" % (chinese, label, mom, yoy),
                time_basis="观测值截至 %s，官方初估通常在次月中旬发布，早于 B01（2026-08-24）。"
                           "该快照不使用任何晚于 2026-07 的观测，因此不随联网更新。" % month,
                locator="FRED 系列 %s，月度、季节调整、百万美元；取 2026-07 及其前 12 个月计算同比。"
                        % series,
                series=series, source_sha256=sha256(data).hexdigest())


def _register_result(category, data):
    number, title, excerpt, guidance = RULE[category]
    candidates = json.loads(data)["results"]
    row = next((r for r in candidates if r["document_number"] == number and r["title"] == title), None)
    if row is None or excerpt not in (row["abstract"] or ""):
        raise ValueError("检索结果未提供所引用公告及其原句")
    return dict(source="Federal Register · U.S. Consumer Product Safety Commission",
                title=title, url=row["pdf_url"], published_at=row["publication_date"], period="",
                quote=excerpt, conclusion=guidance,
                time_basis="公开规则自发布日期可查，查询只使用法规名称。该文书说明发布时的要求，商品适用性及后续修订需另行核实。",
                locator=f"Federal Register {number}, Summary",
                source_api=f"https://www.federalregister.gov/api/v1/documents/{number}.json",
                source_sha256=sha256(row["abstract"].encode("utf-8")).hexdigest())


def lookup_market(category, market, topic, *, refresh=False):
    """refresh=False 重放随包快照；主动刷新时保留本次状态与原快照抓取时间。"""
    checked = _now()
    result = dict(status="unavailable", query="", source="", title="", url="", published_at="",
                  period="", retrieved_at="", quote="", conclusion="", time_basis="", checked_at=checked,
                  error="", query_url="")
    if market != "美国":
        return {**result, "error": "当前公开来源只覆盖美国市场。"}
    if topic == "trend" and category in TREND:
        series, english, _ = TREND[category]
        result.update(query=f"U.S. Census Advance Monthly Retail Trade | FRED {series} | {english}",
                      query_url=FRED % series)
        parse = _fred_result
        refresh = False  # 固定快照，避免取到 2026-08-24 之后的观测
    elif topic == "rule" and category in RULE:
        term = RULE[category][1]
        params = [("conditions[term]", term), ("conditions[agencies][]", "consumer-product-safety-commission"),
                  ("conditions[type][]", "RULE"), ("per_page", "20")]
        result.update(query=f"Federal Register | CPSC | Rule | {term}", query_url=REGISTER + "?" + urlencode(params))
        parse = _register_result
    else:
        return {**result, "error": "商品类目或本次追问没有适配的公开资料。"}
    if refresh:
        try:
            facts = parse(category, _download(result["query_url"]))
        except (URLError, TimeoutError, OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError) as exc:
            result["error"] = f"在线资料暂未验证：{exc}"
        else:
            return {**result, **facts, "status": "live", "retrieved_at": _now()}
    snapshots = json.loads(SNAPSHOTS.read_text(encoding="utf-8"))
    facts = snapshots.get(f"{category}.{topic}")
    if facts is None:
        return {**result, "error": result["error"] or "没有可重放的对应快照。"}
    return {**result, **facts, "checked_at": checked, "error": result["error"],
            "status": "snapshot_fallback" if refresh else "snapshot"}
