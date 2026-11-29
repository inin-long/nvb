"""本机买手追问与证据链。复核结论、引用和原文快照按会话保存。"""

import argparse
import json
import secrets
import sqlite3
import sys
import webbrowser
from contextlib import closing
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from assistant_core import Catalog, attributes, is_clarification, propose_action, question_topic
from buyer_ai import BuyerAI, explanation_context
from market_evidence import lookup_market
from merge_logs import CITABLE, DECISIONS, export_sessions, now


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def field(body, key, length):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > length:
        raise RequestError(f"{key} 需填写 1 至 {length} 个字符")
    return value.strip()


class Store:
    def __init__(self, catalog, database, run_kind):
        self.catalog = catalog
        self.database = database
        self.run_kind = run_kind
        self.ai = BuyerAI(ROOT / "本地模型")
        self.ids = {r["item_id"] for r in catalog.cases()}
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reviews(
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL, market TEXT NOT NULL,
                    created_at TEXT NOT NULL, kind TEXT NOT NULL, card TEXT NOT NULL,
                    decision TEXT, history TEXT
                );
                CREATE TABLE IF NOT EXISTS followups(
                    session_id TEXT NOT NULL REFERENCES reviews(id), seq INTEGER NOT NULL,
                    entry TEXT NOT NULL, PRIMARY KEY(session_id, seq)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.database, timeout=45)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def get(self, db, key):
        row = db.execute("SELECT * FROM reviews WHERE id=? AND kind=?", (key, self.run_kind)).fetchone()
        if row is None:
            raise RequestError("找不到这次复核", 404)
        turns = db.execute("SELECT entry FROM followups WHERE session_id=? ORDER BY seq", (key,))
        result = dict(id=key, market=row["market"], created_at=row["created_at"], run_kind=row["kind"],
                      card=json.loads(row["card"]), turns=[json.loads(t[0]) for t in turns],
                      decision=json.loads(row["decision"]) if row["decision"] else None)
        if result["decision"] is None:
            result["proposal"] = propose_action(result["card"], result["turns"])
            if not result["proposal"]["request"] and not result["proposal"].get("review_turn"):
                price = self.catalog.answer(row["item_id"], "", row["market"], None, topic="price")
                result["reference_prices"] = price["distribution"]
            result["deferred"] = bool(result["proposal"]["request"] and any(
                t["answer"]["topic"] == "deferred" for t in result["turns"]))
            comparison = next((t for t in reversed(result["turns"]) if t["answer"]["topic"] == "quality_comparison"), None)
            if comparison and result["card"]["market_category"] == "apparel":
                peer = comparison["answer"]["comparison"]
                answered = any(t["answer"].get("recheck", {}).get("comparison_seq") == comparison["seq"]
                               for t in result["turns"])
                if peer and peer["matched_count"] == 1 and not answered:
                    result["quality_input"] = dict(seq=comparison["seq"], price=peer["min_price"])
        if row["history"] is not None:
            result["history_comparison"] = json.loads(row["history"])
        return result

    def create(self, db, body, *, reopen=False):
        item_id, market = field(body, "item_id", 60), field(body, "market", 40)
        if item_id not in self.ids:
            raise RequestError("不在本次可选案例中", 404)
        if reopen:
            previous = db.execute("""
                SELECT id FROM reviews WHERE item_id=? AND market=? AND kind=? ORDER BY rowid DESC LIMIT 1
            """, (item_id, market, self.run_kind)).fetchone()
            if previous:
                return self.get(db, previous["id"])
        key = secrets.token_hex(12)
        db.execute("INSERT INTO reviews(id,item_id,market,created_at,kind,card) VALUES(?,?,?,?,?,?)",
                   (key, item_id, market, now(), self.run_kind, encode(self.catalog.card(item_id))))
        return self.get(db, key)

    def market_queue(self, db, market):
        latest = db.execute("""
            SELECT id, item_id, decision FROM reviews WHERE rowid IN (
                SELECT MAX(rowid) FROM reviews WHERE kind=? AND market=? GROUP BY item_id
            )
        """, (self.run_kind, market))
        states = {}
        for row in latest:
            if row["decision"] is not None:
                states[row["item_id"]] = ("已处理", json.loads(row["decision"])["decision"])
            else:
                session = self.get(db, row["id"])
                states[row["item_id"]] = ("待补件" if session["deferred"] else "待处理", session["proposal"]["action"])
        queue = []
        for item in self.catalog.cases():
            item_id = item["item_id"]
            status, suggestion = states.get(item_id, ("待处理", item["decision"]))
            model = self.catalog.cards[item_id]["model"]
            queue.append(dict(item, status=status, suggestion=suggestion,
                              price=self.catalog.items[item_id]["price"],
                              sa_probability=sum(model["tier_probabilities"][t] for t in "SA")))
        return queue

    def resume(self, db):
        latest = db.execute("""
            SELECT r.id FROM reviews r
            JOIN (SELECT session_id, MAX(rowid) AS last_event FROM followups GROUP BY session_id) f
              ON r.id=f.session_id
            WHERE r.kind=? AND r.decision IS NULL ORDER BY f.last_event DESC
        """, (self.run_kind,))
        for row in latest:
            session = self.get(db, row["id"])
            if not session["deferred"]:
                return session
        return None

    def next_item(self, db, market):
        return next((item["item_id"] for item in self.market_queue(db, market)
                     if item["status"] == "待处理"), None)

    def quality_recheck(self, session, body):
        turns, card = session["turns"], session["card"]
        comparison = next((t for t in reversed(turns) if t["answer"]["topic"] == "quality_comparison"), None)
        comparison_seq = body.get("comparison_seq")
        if not comparison or type(comparison_seq) is not int or comparison_seq != comparison["seq"]:
            raise RequestError("请选择当前的质量对照轮", 409)
        peer = comparison["answer"].get("comparison")
        if card["market_category"] != "apparel" or not peer or peer["matched_count"] != 1:
            raise RequestError("此流程需要唯一的服装对照款")
        if body.get("same_spec_and_method") is not True or body.get("accept_strict_quality_condition") is not True:
            raise RequestError("请确认报告为同规格、同方法，并明确只有本款尺寸变化更小才可放行")
        method = field(body, "method", 120)
        own_report = field(body, "own_report", 120)
        peer_report = field(body, "peer_report", 120)
        values = [body.get(key) for key in ("own_change_pct", "peer_change_pct")]
        if any(type(value) not in (int, float) for value in values):
            raise RequestError("请填入有效的洗后尺寸变化率百分数")
        own_change, peer_change = (Decimal(str(value)) for value in values)
        if any(not value.is_finite() or value < -100 for value in (own_change, peer_change)):
            raise RequestError("洗后尺寸变化率必须有限且不得低于 -100%")
        passed = own_change.copy_abs() < peer_change.copy_abs()
        action = card["decision"] if passed else "驳回"
        reason = (f"同规格同条件下，本款洗后尺寸变化率 {own_change:g}%，对照款 {peer_change:g}%。"
                  + (f"本款的变化幅度更小，满足本次要求，恢复模型的{action}建议。"
                     if passed else "本款的变化幅度未小于对照款，按设定条件建议驳回。"))
        return dict(topic="quality_recheck", recommendation=action, answer=reason, limits=[], facts=[
            dict(label="洗涤及测量方法", value=method, source="买手录入"),
            dict(label="本款检测结果", value=f"{own_change:g}%", source=own_report),
            dict(label="对照款检测结果", value=f"{peer_change:g}%", source=peer_report),
        ], recheck=dict(comparison_seq=comparison["seq"], reference_item=peer["example_id"],
                        own_change_pct=values[0], peer_change_pct=values[1], passed=passed))

    def interact(self, db, key, operation, body):
        if operation != "ask":
            db.execute("BEGIN IMMEDIATE")
        session = self.get(db, key)
        if session["decision"] is not None:
            raise RequestError("本轮判断已锁定，可导出或开始新案例", 409)
        card, turns = session["card"], session["turns"]
        item_id, market = card["item_id"], session["market"]
        if operation == "ask":
            question = field(body, "question", 500)
            refresh = body.get("refresh", True)
            if type(refresh) is not bool:
                raise RequestError("refresh 应为布尔值")
            previous = next((turn for turn in reversed(turns) if turn["answer"]["topic"] != "deferred"), None)
            context_turn = previous
            if previous and "origin_turn" in previous["answer"]:
                context_turn = turns[previous["answer"]["origin_turn"] - 1]
            context_topic = context_turn["answer"]["topic"] if context_turn else None
            topic = question_topic(question, price_context=context_topic in ("price", "quality_comparison"))
            selected = body.get("price_attributes", [])
            if "price_attributes" in body:
                available = attributes(self.catalog.items[item_id])
                if (topic not in ("price", "quality_comparison") or not isinstance(selected, list)
                        or (topic == "price" and not selected)
                        or any(not isinstance(v, str) or v not in available for v in selected)
                        or len(set(selected)) != len(selected)):
                    raise RequestError("比价请选择本款实际填写的不同属性")
            elif topic == "quality_comparison" and turns:
                previous = next((t["answer"] for t in reversed(turns)
                                 if t["answer"]["topic"] in ("price", "quality_comparison")), None)
                if previous:
                    selected = previous.get("selected_attributes", [])
            asks_source = any(w in question for w in ("哪来的", "哪里来", "出处", "来源", "抓取时间", "什么时候抓", "原文在哪"))
            asks_without = any(w in question for w in ("去掉证据", "去掉这条", "没有这条证据", "不看这条", "拿掉这条"))
            source_topic = None
            if asks_source or asks_without:
                if any(w in question for w in ("法规", "规则", "认证标准")):
                    source_topic = "rule"
                elif any(w in question for w in ("月报", "趋势", "热度", "行业销售额")):
                    source_topic = "trend"
            prior = next((t for t in reversed(turns) if t["evidence"] and t["evidence"]["status"] in CITABLE
                          and (source_topic is None or t["answer"]["topic"] == source_topic)), None)
            if prior and prior["cites_turn"] is not None:
                prior = turns[prior["cites_turn"] - 1]
            evidence, cited_seq = None, None
            local_turn = None
            recognized_locally = False
            if asks_source and not asks_without and turns and source_topic is None and not any(
                    term in question for term in ("站外", "外部", "抓取")):
                local_topics = ("price", "quality_comparison", "quality_documents")
                if context_topic in local_topics:
                    local_turn = context_turn
                elif any(w in question for w in ("比价", "价格", "参考价", "更贵款")):
                    local_turn = next((t for t in reversed(turns)
                                       if t["answer"]["topic"] in ("price", "quality_comparison")), None)
            if local_turn:
                origin = local_turn["answer"]
                if origin["topic"] == "quality_documents":
                    explanation = "依据是题包数据字典列出的商品字段。实际质检结果需向供应商核对。"
                else:
                    explanation = "本款参考价取自 train.csv 的 price。历史对照只取上架批次严格更早的同叶类商品，属性依据是商家填写的 attr_vals。"
                    if origin.get("comparison"):
                        explanation += f"本轮展示的对照商品为 {origin['comparison']['example_id']}。"
                answer = dict(topic="local_source", answer=f"第 {local_turn['seq']} 轮用的是站内资料。{explanation}",
                              origin_turn=local_turn["seq"], recommendation=origin["recommendation"],
                              facts=origin["facts"], limits=[])
            elif (asks_source or asks_without) and prior is None:
                source_name = {"rule": "市场规则", "trend": "市场趋势"}.get(source_topic, "外部")
                answer = dict(topic="source", answer=f"本轮还没有可引用的{source_name}来源。可先追问市场规则或行业趋势。",
                              recommendation=card["decision"], facts=[], limits=[])
            elif prior and (asks_source or asks_without):
                evidence = prior["evidence"]
                cited_seq = prior["seq"]
                if asks_without:
                    answer = self.catalog.answer(item_id, question, market, None)
                    answer.update(topic="without_source", recommendation=card["decision"],
                                  answer=f"去掉第 {cited_seq} 条来源，单看上架时点模型，建议{card['decision']}。是否改变最终判断由复核人记录。")
                else:
                    answer = dict(topic="source", recommendation=prior["answer"]["recommendation"],
                                  answer=f"第 {cited_seq} 条引用来自{evidence['source']}。原文写道：{evidence['quote']}",
                                  facts=[dict(label="信息时间", value=evidence["published_at"], source=evidence["url"]),
                                         dict(label="抓取时间", value=evidence["retrieved_at"], source=evidence["url"])],
                                  limits=[evidence["time_basis"]])
            elif is_clarification(question):
                answer = self.catalog.clarify(item_id, context_turn, session["proposal"])
            else:
                if topic in ("trend", "rule"):
                    evidence = lookup_market(card["market_category"], market, topic, refresh=refresh)
                answer = self.catalog.answer(item_id, question, market, evidence, selected, topic=topic)
                if topic == "other" and not answer["facts"] and body.get("use_ai") is True:
                    inferred = self.ai.local.classify(question, context_topic)
                    if inferred == "clarification":
                        answer = self.catalog.clarify(item_id, context_turn, session["proposal"])
                        recognized_locally = True
                    elif inferred and inferred != "other":
                        answer = self.catalog.answer(item_id, question, market, None, topic=inferred)
                        recognized_locally = True
            entry = dict(seq=len(turns) + 1, time=now(), question=question, answer=answer,
                         evidence=evidence, cites_turn=cited_seq)
            if recognized_locally:
                entry["local_intent_model"] = "Qwen3.5-2B"
            if body.get("use_ai") is True and self.ai.connection:
                proposal = propose_action(card, [*turns, entry])
                ai_reply = self.ai.explain(question, explanation_context(card, proposal, answer, context_turn))
                if ai_reply:
                    entry["ai"] = ai_reply
            # 网络请求结束后复检会话，再原子写入这一轮。
            db.execute("BEGIN IMMEDIATE")
            fresh = self.get(db, key)
            if fresh["decision"] is not None or len(fresh["turns"]) != len(turns):
                raise RequestError("复核已在其他窗口更新，请刷新后再追问", 409)
            db.execute("INSERT INTO followups VALUES(?,?,?)", (key, entry["seq"], encode(entry)))
        elif operation == "defer":
            proposal = session["proposal"]
            if not proposal["request"] or body.get("turn_count") != len(turns):
                raise RequestError("当前补件清单已变化，请重新打开商品", 409)
            if not session["deferred"]:
                answer = dict(topic="deferred", recommendation="待核", answer=proposal["request"], facts=[], limits=[])
                entry = dict(seq=len(turns) + 1, time=now(), question="存入待补件", answer=answer, evidence=None, cites_turn=None)
                db.execute("INSERT INTO followups VALUES(?,?,?)", (key, entry["seq"], encode(entry)))
        elif operation == "recheck":
            answer = self.quality_recheck(session, body)
            entry = dict(seq=len(turns) + 1, time=now(), question="录入洗后尺寸复核", answer=answer,
                         evidence=None, cites_turn=None)
            db.execute("INSERT INTO followups VALUES(?,?,?)", (key, entry["seq"], encode(entry)))
        else:
            if operation == "adopt":
                proposal = session["proposal"]
                turn_count = body.get("turn_count")
                if type(turn_count) is not int or turn_count != len(turns) or proposal["action"] not in DECISIONS:
                    raise RequestError("建议已变化，请刷新当前案例再处理", 409)
                choice, reason = proposal["action"], proposal["reason"]
                seq, without = None, None
            else:
                choice, reason = field(body, "decision", 2), field(body, "reason", 600)
                seq = body.get("evidence_seq")
                without = body.get("without_evidence_decision")
            if choice not in DECISIONS:
                raise RequestError("最终动作应为放行或驳回")
            if seq is not None or without is not None:
                if type(seq) is not int or not 1 <= seq <= len(turns) or without not in (*DECISIONS, "待核"):
                    raise RequestError("请选择引用的追问并填写移除证据时的动作")
                evidence = turns[seq - 1]["evidence"]
                if not evidence or evidence["status"] not in CITABLE:
                    raise RequestError("所选追问没有可核查的外部证据")
            decision = dict(decision=choice, reason=reason, time=now(), initial_decision=card["decision"],
                            overridden=choice != card["decision"], evidence_seq=seq,
                            without_evidence_decision=without)
            if operation == "adopt":
                decision["adopted"] = True
                if proposal.get("review_turn"):
                    decision["review_turn"] = proposal["review_turn"]
            history = self.catalog.reveal(item_id)
            db.execute("UPDATE reviews SET decision=?,history=? WHERE id=?", (encode(decision), encode(history), key))
        return self.get(db, key)

    def export(self, db):
        db.execute("BEGIN")
        ids = db.execute("SELECT id FROM reviews WHERE kind=? AND decision IS NOT NULL ORDER BY created_at,id",
                         (self.run_kind,))
        sessions = [self.get(db, row["id"]) for row in ids]
        return export_sessions(sessions)


def handler(store):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, payload, *, mime="application/json; charset=utf-8", filename=None):
            data = payload if isinstance(payload, bytes) else encode(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path in ("/", "/index.html", "/style.css", "/ranks.json", "/glass.js",
                        "/glass-engine.js", "/glass-budget.js", "/glass-occlusion.js", "/buyer-wallpaper.jpg"):
                file = HERE / (path[1:] or "index.html")
                if file.exists():
                    mime = {".html":"text/html; charset=utf-8", ".js":"text/javascript; charset=utf-8",
                            ".css":"text/css; charset=utf-8", ".json":"application/json; charset=utf-8",
                            ".jpg":"image/jpeg"}[file.suffix]
                    return self.reply(200, file.read_bytes(), mime=mime)
            if path == "/api/ai":
                return self.reply(200, store.ai.status())
            parts = path.strip("/").split("/")
            try:
                with closing(store.connect()) as db:
                    if path in ("/api/cases", "/api/next-item"):
                        query = parse_qs(url.query)
                        market = field({"market": query.get("market", ["美国"])[0]}, "market", 40)
                        db.execute("BEGIN")
                        if path == "/api/cases":
                            return self.reply(200, {"cases": store.market_queue(db, market)})
                        return self.reply(200, store.next_item(db, market))
                    if path == "/api/export":
                        return self.reply(200, store.export(db), filename="buyer-evidence-log.json")
                    if path == "/api/resume":
                        db.execute("BEGIN")
                        return self.reply(200, store.resume(db))
                    if parts[:2] == ["api", "sessions"] and (len(parts) == 3 or (len(parts) == 4 and parts[3] == "export")):
                        db.execute("BEGIN")
                        session = store.get(db, parts[2])
                        name = f"evidence-{session['id']}.json" if len(parts) == 4 else None
                        return self.reply(200, session, filename=name)
                raise RequestError("路径不存在", 404)
            except RequestError as err:
                self.reply(err.status, {"error": str(err)})

        def do_POST(self):
            try:
                if self.headers.get_content_type() != "application/json":
                    raise RequestError("请使用 JSON 请求", 415)
                size = self.headers.get("Content-Length", "")
                if not size.isdecimal() or not 0 < int(size) <= 16384:
                    raise RequestError("请求大小无效", 413)
                try:
                    body = json.loads(self.rfile.read(int(size)).decode("utf-8"))
                except (ValueError, UnicodeError):
                    raise RequestError("请求须为有效 UTF-8 JSON")
                if not isinstance(body, dict):
                    raise RequestError("请求应为 JSON 对象")
                parts = urlsplit(self.path).path.strip("/").split("/")
                if parts == ["api", "ai"]:
                    origin = self.headers.get("Origin")
                    if origin and origin not in {
                        f"http://127.0.0.1:{self.server.server_port}",
                        f"http://localhost:{self.server.server_port}",
                    }:
                        raise RequestError("请从本机工作台配置接口", 403)
                    if body.get("enabled") is False:
                        store.ai.connection = None
                    else:
                        try:
                            store.ai.configure(field(body, "base_url", 500), field(body, "model", 120),
                                               body.get("api_key", ""))
                        except ValueError as error:
                            raise RequestError(str(error)) from error
                    return self.reply(200, store.ai.status())
                with closing(store.connect()) as db, db:
                    if parts == ["api", "sessions"]:
                        result = store.create(db, body)
                    elif parts == ["api", "sessions", "select"]:
                        db.execute("BEGIN IMMEDIATE")
                        result = store.create(db, body, reopen=True)
                    elif parts == ["api", "sessions", "next"]:
                        market = field(body, "market", 40)
                        db.execute("BEGIN IMMEDIATE")
                        item_id = store.next_item(db, market)
                        result = store.create(db, {"item_id": item_id, "market": market}, reopen=True) if item_id else None
                    elif len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] in ("ask", "decide", "adopt", "recheck", "defer"):
                        result = store.interact(db, parts[2], parts[3], body)
                    else:
                        raise RequestError("路径不存在", 404)
                self.reply(200, result)
            except RequestError as err:
                self.reply(err.status, {"error": str(err)})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "O1_爆品早知道_资料包")
    parser.add_argument("--cards", type=Path, default=ROOT / "复核实验" / "items.json")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--run-kind", choices=("interactive", "technical"), default="interactive")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    database = args.db or (ROOT / "复核实验" / ("买手追问.sqlite3" if args.run_kind == "interactive" else "追问技术验收.sqlite3"))
    if not args.cards.is_file():
        parser.exit(2, "请先在 O1 目录执行 python -B -X utf8 research/prepare_review.py 生成历史商品卡。\n")
    store = Store(Catalog(args.data_dir, args.cards), database, args.run_kind)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(store)) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
        finally:
            store.ai.local.stop()


if __name__ == "__main__":
    main()
