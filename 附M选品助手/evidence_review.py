"""将已核对、去重的买手会话呈现为可离线阅读的证据链索引。"""

from html import escape
from urllib.parse import urlsplit


STYLE = """
:root{color-scheme:light;--ink:#141515;--muted:#585b61;--line:#d8d9dc;--paper:#f5f5f3;--blue:#2031e6;--tint:#eff1ff;font:16px/1.58 Arial,"Microsoft YaHei UI","Microsoft YaHei",sans-serif;color:var(--ink)}
*{box-sizing:border-box}body,h1,h2,h3,h4,p,ul,dl,dd,blockquote{margin:0}body{background:#fff;overflow-wrap:anywhere}
a{color:var(--blue);text-underline-offset:.19em}a:hover{text-decoration-thickness:2px}
a:focus-visible,summary:focus-visible{outline:3px solid var(--blue);outline-offset:3px}
.wrap{width:min(100% - 48px,1024px);margin-inline:auto}.mast{border-bottom:1px solid var(--line)}
.bar{display:flex;align-items:center;gap:15px;min-height:67px;font-size:1.2rem;font-weight:700}
.logo{font:italic 37px/.8 Georgia,serif;letter-spacing:-.13em;padding-right:16px;border-right:1px solid var(--ink)}
main{padding-block:32px 64px}h1{font-size:clamp(1.8rem,4.2vw,3rem);line-height:1.18;letter-spacing:-.045em}
h2{font-size:1.4rem;margin:32px 0 10px}h3{font-size:1.17rem}h4{font-size:1rem}
.muted,.stamp,.source,dt{color:var(--muted)}.stamp,.source{font-size:.85rem}.topline{margin:10px 0 22px}
.index{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:var(--line);border:1px solid var(--line)}
.index section{padding:16px 20px;background:var(--paper);min-width:0}.index h2{font-size:1.05rem;margin:0 0 8px}.index ul{list-style:none;padding:0}
.index li+li{margin-top:5px}.count{font-variant-numeric:tabular-nums;margin-left:6px}
.record{padding:18px 0 21px;border-top:1px solid var(--line)}.record-head{display:flex;gap:8px 24px;justify-content:space-between;flex-wrap:wrap}
.verdict{color:#17249f;font-weight:bold}.reason{margin:8px 0;white-space:pre-wrap}
.attribution{padding:8px 12px;background:var(--tint);margin:8px 0}.stamp{font-variant-numeric:tabular-nums}
details{margin:7px 0}summary{cursor:pointer;min-height:32px;padding-block:4px}summary:hover{color:var(--blue)}
.turn{padding:9px 0 12px 16px;border-left:2px solid var(--line);margin:3px 0 12px 5px}.turn>p+p{margin-top:6px}
.answer,dd,blockquote{white-space:pre-wrap}.evidence{background:var(--tint);padding:12px 15px;margin-top:9px}
blockquote{border-left:2px solid var(--blue);padding-left:12px;margin:8px 0}
.facts{margin:6px 0}.pair{border-bottom:1px solid var(--line);padding:5px 0;display:grid;grid-template-columns:minmax(72px,24%) minmax(0,1fr);gap:10px}
.pair:last-child{border-bottom:0}.source{display:block}.empty{padding:8px 0;color:var(--muted)}
[id]{scroll-margin-top:14px}:target{outline:2px solid var(--blue);outline-offset:3px}
@media(max-width:640px){.wrap{width:calc(100% - 28px)}main{padding-top:23px}.index{grid-template-columns:1fr}.index section{padding:13px}.turn{padding-left:9px}}
"""


def text(value):
    return escape(str(value), quote=True)


def source_link(value):
    if not value:
        return ""
    shown = text(value)
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        return shown
    try:
        parts = urlsplit(value)
        valid = parts.scheme in ("https", "http") and bool(parts.hostname)
        if valid:
            _ = parts.port  # 无效端口不交给浏览器解析。
    except ValueError:
        return shown
    return f'<a href="{shown}" rel="noreferrer">{shown}</a>' if valid else shown


def facts_html(facts):
    rows = []
    for entry in facts:
        source = entry.get("source")
        cited = f'<span class="source">{source_link(source)}</span>' if source else ""
        rows.append(f'<div class="pair"><dt>{text(entry["label"])}</dt><dd>{text(entry["value"])}{cited}</dd></div>')
    return '<dl class="facts">' + "".join(rows) + "</dl>"


def evidence_html(evidence):
    status = {"live": "实时检索", "snapshot": "归档快照", "snapshot_fallback": "刷新失败，使用归档快照",
              "unavailable": "未取得外部来源"}[evidence["status"]]
    lines = [f'<aside class="evidence"><h4>{status}</h4>']
    if evidence.get("quote"):
        lines.append(f'<blockquote>{text(evidence["quote"])}</blockquote>')
    metadata = (
        ("query", "检索词"), ("source", "来源"), ("title", "文献"), ("url", "原文链接"),
        ("locator", "原文位置"), ("period", "统计期"), ("published_at", "信息发布日期"),
        ("retrieved_at", "抓取时间"), ("conclusion", "支撑的结论"), ("time_basis", "时间适用范围"),
        ("checked_at", "查询时间"), ("error", "检索反馈"), ("archive_url", "历史发布目录"),
        ("source_sha256", "原文校验值"),
    )
    lines.append('<dl class="facts">')
    for key, label in metadata:
        value = evidence.get(key)
        if value:
            rendered = source_link(value) if key in ("url", "archive_url") else text(value)
            lines.append(f'<div class="pair"><dt>{label}</dt><dd>{rendered}</dd></div>')
    return "".join(lines) + "</dl></aside>"


def turn_link(case, seq, label):
    return f'<a href="#case-{case}-turn-{seq}">{text(label)}</a>'


def record_html(case, session):
    card, decision, turns = session["card"], session["decision"], session["turns"]
    actor = "买手" if session["run_kind"] == "interactive" else "验收"
    reason_label = "一键采纳 · 系统依据" if decision.get("adopted") else f"{actor}理由"
    item = text(card["item_id"])
    title = f' · {text(card["title"])}' if card.get("title") else ""
    lines = [f'<article class="record" id="case-{case}"><div class="record-head"><h3>{item}{title}</h3>',
             f'<strong class="verdict">初判 {text(decision["initial_decision"])} → 锁定 {text(decision["decision"])}</strong></div>',
             f'<p class="stamp">{text(session["market"])}市场 · 会话 {text(session["id"])} · {text(decision["time"])} 锁定</p>',
             f'<p class="reason"><b>{reason_label}</b>　{text(decision["reason"])}</p>']
    seq = decision["evidence_seq"]
    if seq is not None:
        original = seq
        while turns[original - 1]["cites_turn"] is not None:
            original = turns[original - 1]["cites_turn"]
        cited = turn_link(case, seq, f'第 {seq} 轮 · {turns[seq - 1]["question"]}')
        root = " · " + turn_link(case, original, f"原始检索第 {original} 轮") if original != seq else ""
        lines.append(f'<p class="attribution">{actor}关联 {cited}{root}。移除该证据时填写「{text(decision["without_evidence_decision"])}」。</p>')
    elif decision["overridden"] and turns:
        lines.append('<p class="muted">本次未指定影响判断的外部证据。</p>')
    if card.get("facts"):
        lines.append('<details><summary>上架字段与来源</summary>' + facts_html(card["facts"]) + '</details>')
    if not turns:
        lines.append('<p class="muted">本次未记录追问。</p>')
    for turn in turns:
        number, answer = turn["seq"], turn["answer"]
        lines.append(f'<details><summary>第 {number} 轮　{text(turn["question"])}</summary>'
                     f'<div class="turn" id="case-{case}-turn-{number}"><p class="stamp">第 {number} 轮 · {text(turn["time"])}</p>'
                     f'<p class="answer">{text(answer["answer"])}</p>')
        if answer.get("recommendation"):
            lines.append(f'<p class="verdict">本轮建议　{text(answer["recommendation"])}</p>')
        if answer.get("topic") == "local_source":
            origin = answer["origin_turn"]
            lines.append("<p>" + turn_link(case, origin, f"站内依据见第 {origin} 轮") + "</p>")
        if turn["cites_turn"] is not None:
            origin = turn["cites_turn"]
            lines.append("<p>" + turn_link(case, origin, f"外部引用来自第 {origin} 轮") + "</p>")
            original_rec = turns[origin - 1]["answer"].get("recommendation")
            if answer.get("topic") == "source" and original_rec and original_rec != answer.get("recommendation"):
                lines.append(f'<p class="muted">原始引用轮记录的建议为「{text(original_rec)}」，与本轮回问中保存的建议不同。</p>')
        if turn["evidence"] is not None:
            lines.append(evidence_html(turn["evidence"]))
        if answer.get("facts"):
            lines.append('<details><summary>依据字段与来源</summary>' + facts_html(answer["facts"]) + '</details>')
        for limit in answer.get("limits", ()):
            lines.append(f'<p class="muted">{text(limit)}</p>')
        lines.append("</div></details>")
    return "".join(lines) + "</article>"


def render_review(sessions):
    cases = list(enumerate(sessions, 1))
    interactive = [(i, s) for i, s in cases if s["run_kind"] == "interactive"]
    technical = [(i, s) for i, s in cases if s["run_kind"] == "technical"]
    overrides = [(i, s) for i, s in interactive if s["turns"] and s["decision"]["overridden"]]
    external = [(i, s) for i, s in interactive if s["decision"]["evidence_seq"] is not None
                and s["decision"]["without_evidence_decision"] != s["decision"]["decision"]]
    lines = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
             '<meta name="referrer" content="no-referrer"><title>买手复核记录 · 爆品早知道</title>',
             f'<style>{STYLE}</style></head><body><header class="mast"><div class="wrap bar"><span class="logo" aria-hidden="true">O1</span>选品助手</div></header>',
             '<main class="wrap"><h1>买手复核记录</h1>',
             f'<p class="topline">交互模式锁定 <a href="#interactive">{len(interactive)} 次</a>，共 {sum(len(s["turns"]) for _, s in interactive)} 条追问。'
             f'　<a href="#technical">技术验收 {len(technical)} 次</a></p>',
             '<div class="index">']
    for title, selected, counterfactual in (("追问后改判", overrides, False), ("买手注明移除外证会改变动作", external, True)):
        lines.append(f'<section><h2>{title}<span class="count">{len(selected)}</span></h2>')
        if selected:
            lines.append("<ul>")
            for i, session in selected:
                decision = session["decision"]
                item = text(session["card"]["item_id"])
                before = "移除时 " + text(decision["without_evidence_decision"]) if counterfactual else "初判 " + text(decision["initial_decision"])
                lines.append(f'<li><a href="#case-{i}">{item} · {before} → 锁定 {text(decision["decision"])}</a></li>')
            lines.append("</ul>")
        else:
            lines.append('<p class="muted">暂无符合条件的会话。</p>')
        lines.append("</section>")
    lines.append('</div>')
    for heading, slug, group in (("交互记录", "interactive", interactive), ("技术验收", "technical", technical)):
        lines.append(f'<section id="{slug}"><h2>{heading} <span class="count">{len(group)}</span></h2>')
        if slug == "interactive":
            lines.append('<p class="muted">实际参与者身份由队伍核实。</p>')
        for i, session in group:
            lines.append(record_html(i, session))
        if not group:
            lines.append('<p class="empty">暂无已锁定记录。</p>')
        lines.append("</section>")
    return "".join(lines) + "</main></body></html>"
