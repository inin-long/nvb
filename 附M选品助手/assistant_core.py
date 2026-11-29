"""用上架时可见的站内证据回答买手追问，锁定后另取历史审核记录。"""

import csv
import json
import re
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from statistics import median


# 这三个粗类目用于选择宏观来源。只匹配商家填写的明确商品名。
MARKET_TYPES = {
    "toys": ("解压玩具", "毛绒玩具", "益智玩具", "玩具车", "拼装玩具"),
    "apparel": ("卫衣", "毛衣", "连衣裙", "衬衫", "T恤", "上衣", "套头衫", "半身裙", "连裤袜", "长裤", "夹克"),
    "home_furnishings": ("花瓶", "节日装饰摆件", "人造花", "窗帘", "沙发", "地毯", "装饰摆件"),
}
OTHER_TYPES = ("手机壳", "发夹", "头巾", "束发带", "项链", "耳饰", "手链", "手表",
               "围巾", "靴子", "拖鞋", "包装纸", "缎带", "装饰贴纸", "收纳桶", "裱花器套装",
               "托特包", "指甲锉", "镊子", "暖热贴", "帽子", "DIY绘画套装")
TOPICS = {
    "duplicate": ("重复", "同款", "相似", "铺货", "r05"),
    "shop": ("店铺评分", "店评分", "店的评分", "评分", "店铺", "新店", "冷店", "店史"),
    "price": ("价格", "价位", "比价", "算不算贵", "贵不贵", "贵吗", "偏贵", "算贵", "太贵", "定价", "这价", "r06"),
    "rule": ("规则", "法规", "认证", "标准", "检测", "证书", "合规", "资质", "r07", "r11"),
    "trend": ("风格", "热度", "有多热", "热销", "趋势", "市场需求", "市场行情", "流行", "最近"),
    "overview": ("为什么", "为何", "依据", "模型建议", "解释", "怎么看", "再判断", "能上吗", "可以上吗", "要不要上", "能不能上"),
}
QUESTIONS = ["为什么建议这个动作？", "按重复铺货再看一遍", "这家店的评分可信吗？", "这个价格偏高吗？"]


def question_topic(question, price_context=False):
    text = question.casefold()
    quality = any(word in text for word in ("质量", "品质", "做工", "耐用"))
    dearer = any(word in text for word in ("更贵", "高价款", "贵的那款"))
    if quality and dearer:
        return "quality_comparison"
    if not any(word in text for word in ("法规", "规则", "标准", "合规", "认证要求")):
        if any(word in text for word in ("质检报告", "质量报告", "品检报告")):
            return "quality_documents"
        if price_context and (quality or (dearer and "比" in text)):
            return "quality_comparison"
    return next((topic for topic, terms in TOPICS.items() if any(term in text for term in terms)), "other")


def is_clarification(question):
    return any(term in question for term in (
        "什么意思", "啥意思", "怎么理解", "说简单", "讲简单", "说白了",
        "没看懂", "听不懂", "通俗点", "那怎么办", "接下来呢", "下一步",
    ))


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def fact(label, value, source):
    return {"label": label, "value": str(value), "source": source}


def attributes(row):
    return list(dict.fromkeys(t.strip() for t in row["attr_vals"].split("；") if t.strip()))


def product_type(text):
    words = set(text.split("；"))
    for category, names in MARKET_TYPES.items():
        for name in names:
            if name in words:
                return name, category
    for name in OTHER_TYPES:
        if name in words:
            return name, ""
    return ("上新商品" if text else "商品资料待补"), ""


def propose_action(card, turns):
    requests = {}
    quality_seen = False
    quality_result = None
    reports = {t["answer"]["recheck"]["comparison_seq"]: t
               for t in turns if t["answer"]["topic"] == "quality_recheck"}
    for turn in reversed(turns):
        answer = turn["answer"]
        if answer["recommendation"] != "待核":
            continue
        topic = answer["topic"]
        if topic == "rule":
            if card["market_category"] == "toys":
                request = "提供本款适用年龄、包装年龄标示照片及型号。若按儿童玩具销售，请附与该型号对应的检测资料，并标明适用的 ASTM F963 测试项目。"
            else:
                request = "提供本款型号、面料成分和用途。请附适用的服装纺织品燃烧性能检测依据，或说明适用的豁免条款。"
            requests.setdefault("市场规则", request)
        elif topic == "quality_comparison" and not quality_seen:
            quality_seen = True
            quality_result = reports.get(turn["seq"])
            if quality_result:
                continue
            comparison = answer.get("comparison")
            if comparison:
                if comparison["matched_count"] == 1:
                    peer = f"参考价 {comparison['min_price']:g} 的历史对照款"
                else:
                    peer = "已筛出的属性最相近的历史对照款"
                request = f"提供本款同规格样品或质检报告，并按相同项目与条件对照{peer}。列出检测结果及差异。"
            else:
                request = "提供本款同规格样品或质检报告。进行质量比较前，补充同规格对照样品及同条件检测结果。"
            requests.setdefault("质量对照", request)
        elif topic == "quality_documents":
            requests.setdefault("本款质检", "提供标有本款型号与规格的质检报告，注明测试条件、结果及报告日期。")
        elif topic == "duplicate":
            requests.setdefault("款式对照", "提供实物正反面图片及规格，标出与历史相似款的尺寸或设计差异。")
    if requests:
        checklist = "\n".join(f"• {label}　{request}" for label, request in requests.items())
        return dict(action="先补资料", reason="补齐以下资料后复核。", request=checklist)
    if quality_result:
        answer = quality_result["answer"]
        return dict(action=answer["recommendation"], reason=answer["answer"], request="",
                    review_turn=quality_result["seq"])
    return dict(action=card["decision"], reason=card["summary"], request="")


class Catalog:
    def __init__(self, data_dir, review_cards):
        data_dir = Path(data_dir)
        train = read_rows(data_dir / "train.csv")
        self.reviews = {r["item_id"]: r for r in read_rows(data_dir / "human_review_sample.csv")}
        self.baselines = {r["item_id"]: r for r in read_rows(data_dir / "baseline_scores.csv")}
        self.reasons = {r["code"]: r for r in read_rows(data_dir / "audit_reason_dict.csv")}
        self.by_leaf = defaultdict(list)
        self.items = {}
        for row in train:
            self.by_leaf[row["cate_code"]].append(row)
            if row["item_id"] in self.reviews:
                self.items[row["item_id"]] = row
        with Path(review_cards).open(encoding="utf-8-sig") as file:
            cards = json.load(file)["items"]
        self.cards = {c["item_id"]: c for c in cards
                      if c["batch"] in {"B04", "B05"} and c["item_id"] in self.reviews}
        rows = []
        for key, card in self.cards.items():
            item = self.items[key]
            title, category = product_type(item["attr_vals"])
            rows.append({"item_id": key, "title": title, "market_category": category, "batch": card["batch"],
                         "category": item["shop_main_cate"] or "未填写", "decision": card["model"]["decision"]})
        self.headers = {r["item_id"]: r for r in rows}
        # 轮流展示三种可检索大类与其余案例。各组按上架时模型的复核优先级排序。
        buckets = defaultdict(list)
        for entry in sorted(rows, key=lambda r: (-self.cards[r["item_id"]]["review"]["expected_avoidable_cost"],
                                                  r["item_id"])):
            buckets[entry["market_category"]].append(entry)
        self.queue = []
        for i in range(max(map(len, buckets.values()), default=0)):
            for name in ("toys", "apparel", "home_furnishings", ""):
                if i < len(buckets[name]):
                    self.queue.append(buckets[name][i])

    def cases(self):
        return list(self.queue)

    def card(self, item_id):
        header = self.headers[item_id]
        row = self.items[item_id]
        model = self.cards[item_id]["model"]
        weighted = model["allow_probability"]
        summary = (f"代价加权动作分 {weighted:.3f}，{'高于' if weighted > 0.5 else '未超过'} 0.5 的放行阈值。"
                   f"五档模型估计 S/A 合计概率为 {sum(model['tier_probabilities'][t] for t in 'SA'):.1%}。")
        card_source = f"复核实验/items.json · {row['listing_batch']} 时间外预测"
        fields = [fact("主营类目", header["category"], "train.csv · shop_main_cate（店铺主营）"),
                  fact("商家填写属性", row["attr_vals"] or "缺失", "train.csv · attr_vals"),
                  fact("站内参考价", row["price"] or "缺失", "train.csv · price"),
                  fact("代价加权动作分", f"{weighted:.4f}", card_source + " · model.allow_probability")]
        comparable = [r for r in self.by_leaf[row["cate_code"]] if r["listing_batch"] < row["listing_batch"]
                      and r["fulfillment_mode"] == row["fulfillment_mode"]]
        high = sum(r["tier"] in {"S", "A"} for r in comparable)
        reference = f"共 {len(comparable)} 件，其中 {high} 件 S/A" if comparable else "没有更早的可比商品"
        fields.append(fact("早批同叶类、同模式样本", reference,
                           "train.csv · cate_code、fulfillment_mode、listing_batch、tier（仅更早批次的已结算样本）"))
        questions = list(QUESTIONS)
        if header["market_category"] == "toys":
            questions.insert(1, "目标市场的玩具规则会改变建议吗？")
        elif header["market_category"] == "apparel":
            questions[1:1] = ["这个风格在目标市场最近有多热？", "服装面料要核对哪些市场规则？"]
        elif header["market_category"] == "home_furnishings":
            questions.insert(1, "这个风格在目标市场最近有多热？")
        return {**header, "summary": summary, "topic_suggestions": questions, "facts": fields, "action_score": weighted}

    def clarify(self, item_id, previous, proposal):
        original = previous["answer"] if previous else None
        action = proposal["action"]
        if proposal["request"]:
            text = "当前需要先补资料。先核对这份清单：" + proposal["request"]
        elif original and original["topic"] == "price" and original["distribution"]:
            distribution = original["distribution"]
            lower, higher = distribution["lower"], distribution["higher"]
            total = lower + distribution["equal"] + higher
            text = (f"前批同类的 {total} 件商品里，{lower} 件比它便宜，{higher} 件比它贵。"
                    f"结合目前已有的资料，建议{action}。")
        elif original and original["topic"] not in ("overview", "other", "source"):
            text = f"目前建议{action}。上轮查到的是：{original['answer']}"
        else:
            probabilities = self.cards[item_id]["model"]["tier_probabilities"]
            chance = sum(probabilities[tier] for tier in "SA")
            text = (f"目前建议{action}。{chance:.1%} 是这款商品预计进入 S/A 档的机会。"
                    "审核动作另按错放商品和错过好款的代价来算。")
        answer = dict(topic="clarification", answer=text, recommendation=self.headers[item_id]["decision"],
                      facts=original["facts"] if original else [], limits=[])
        if previous:
            answer["origin_turn"] = previous["seq"]
        return answer

    def answer(self, item_id, question, market, market_evidence, price_attributes=(), topic=None):
        c = self.card(item_id)
        row = self.items[item_id]
        f = self.cards[item_id]["features"]
        if topic is None:
            topic = question_topic(question)
        action = c["decision"]
        fields, limits = [], []
        if topic == "overview":
            text = c["summary"] + " 下方列出更早批次同叶类、同经营模式的真实 S/A 件数，可与模型估计对照。"
            fields = c["facts"]
            limits.append("历史样本按赛事统一结算口径计数。实际经营时尚未满观察期的商品不能作为已知档位。")
        elif topic == "duplicate":
            words = set(row["attr_vals"].split("；")) - {""}
            previous = [r for r in self.by_leaf[row["cate_code"]]
                        if r["listing_batch"] < row["listing_batch"] and r["attr_vals"].strip()]
            fields = [fact("重复铺货定义", self.reasons["R05"]["desc"], "audit_reason_dict.csv · R05"),
                      fact("可比历史商品", f"{len(previous)} 件有属性", "train.csv · 同 cate_code、listing_batch 严格更早"),
                      fact("同款标记", row["is_similar"], "train.csv · is_similar；数据字典说明该字段恒为 0")]
            if previous and words:
                candidates = []
                for r in previous:
                    tokens = set(r["attr_vals"].split("；")) - {""}
                    shared = words & tokens
                    candidates.append((len(shared) / len(words | tokens), r["item_id"], shared, r))
                ratio, other, common, match = min(candidates, key=lambda x: (-x[0], x[1]))
                fields.append(fact("属性最相近的历史款",
                                   f"{other}（{match['listing_batch']}），属性词交并比 {ratio:.0%}，共用 {len(common)} 词",
                                   "train.csv · 两款 attr_vals 按去重词集合比较"))
                if common:
                    fields.append(fact("两款共有词", "、".join(sorted(common)), "train.csv · 两款 attr_vals 交集"))
                text = ("本款与早期同叶类有完全相同的属性词集合，建议先比对两款图片、规格或设计差异。"
                        if ratio == 1 else "已检索早期同叶类的属性词。可对照最相近款的图片、规格和实物，确认有无设计差异。")
                if ratio == 1:
                    action = "待核"
            else:
                text = "目前缺少可比属性。请补本款图和规格，并提供疑似重复款后再核。"
            limits.append("词集合相同也可能属于同类不同款；题包没有图片，恒为零的同款标记不能排除重复。")
        elif topic == "shop":
            fields = [fact("上架日店铺评分带", f["score_band"] if f["score_band"] != "miss" else "缺失",
                           "train.csv · score_band，上架日快照"),
                      fact("该批之前店铺样本", f"{f['cum_sku']} 件", "shop_hist_monthly.csv · cum_sku"),
                      fact("历史 S/A 比例带", f["hit_rate_band"], "shop_hist_monthly.csv · hit_rate_band")]
            text = (f"这家店在该批之前有 {f['cum_sku']} 件历史样本。"
                    if f["cum_sku"] else "这家店没有可用的前批商品样本。")
            text += "评分带反映店铺整体，单凭它调整本款放行动作依据不足。"
            limits.append("题包没有评分条数、评分者分布或本款上架后的评价。")
        elif topic == "quality_documents":
            text = "题包未提供本款的质检报告，实际检测结果待核。可向供应商索取与本款型号、规格相符的报告；若要比较两款，需对照相同测试项目和条件。"
            fields = [fact("本款可查材料", "商家填写的属性、站内参考价和店铺画像", "data_dictionary.md · 商品与店铺字段")]
            action = "待核"
        elif topic in ("price", "quality_comparison"):
            selected = set(price_attributes)
            peers = [r for r in self.by_leaf[row["cate_code"]] if r["listing_batch"] < row["listing_batch"]
                     and (not selected or selected.issubset(attributes(r)))]
            quoted = [r for r in peers if r["price"]]
            previous = [float(r["price"]) for r in quoted]
            distribution = None
            fields = [fact("本款参考价", row["price"] or "缺失", "train.csv · price"),
                      fact("同叶类历史有效价", f"{len(previous)} 件", "train.csv · 同叶类、严格前批、按所选属性筛选后有参考价的商品"),
                      fact("价格异常定义", self.reasons["R06"]["desc"], "audit_reason_dict.csv · R06")]
            if selected:
                fields.append(fact("同时满足的属性", "、".join(price_attributes), "train.csv · attr_vals 完整属性词同时命中"))
                fields.append(fact("符合条件 / 有参考价", f"{len(peers)} / {len(quoted)} 件", "train.csv · 本批以前同叶类"))
                if quoted:
                    fields.append(fact("历史参考价范围", f"{min(previous):g} 至 {max(previous):g}", "train.csv · 筛选后有效 price 的最小值、最大值"))
            words = set(attributes(row))
            dearer = [r for r in quoted if row["price"] and float(r["price"]) > float(row["price"])]
            if topic == "quality_comparison":
                comparison = None
                best = 0
                matched = []
                for other in dearer:
                    other_words = set(attributes(other))
                    common = words & other_words
                    if not common:
                        continue
                    similarity = Fraction(len(common), len(words | other_words))
                    if similarity > best:
                        best, matched = similarity, [other]
                    elif similarity == best:
                        matched.append(other)
                if matched:
                    peer = min(matched, key=lambda r: (float(r["price"]), r["item_id"]))
                    low = float(peer["price"])
                    high = max(float(r["price"]) for r in matched)
                    peer_words = set(attributes(peer))
                    shared = [word for word in attributes(row) if word in peer_words]
                    comparison = dict(matched_count=len(matched), min_price=low, max_price=high,
                                      example_id=peer["item_id"], shared_count=len(shared))
                    source = f"train.csv · {peer['item_id']} · {peer['listing_batch']} · attr_vals、price"
                    fields.append(fact("筛选口径", f"{len(dearer)} 件历史商品参考价更高。按已填属性的交集占并集比例比较，最高为 {float(best):.1%}。",
                                       "train.csv · 更早批次、同叶类、符合所选属性 · attr_vals、price"))
                    fields.append(fact("属性对照示例", f"{peer['item_id']}，参考价 {peer['price']}" +
                                       ("（并列款中取最低参考价，同价按编号展示）" if len(matched) > 1 else ""), source))
                    fields.append(fact("与示例共有", "、".join(shared), source))
                    fields.append(fact("仅本款填写", "、".join(w for w in attributes(row) if w not in peer_words) or "无", "train.csv · 本款 attr_vals"))
                    fields.append(fact("仅示例填写", "、".join(w for w in attributes(peer) if w not in words) or "无", source))
                    if len(matched) == 1:
                        gap = 1 - float(row["price"]) / low
                        text = (f"本款参考价 {row['price']}，属性最相近的更贵款参考价 {peer['price']}。"
                                f"本款低 {gap:.1%}，两款有 {len(shared)} 个相同的已填属性。")
                    else:
                        span = f"均为 {low:g}" if low == high else f"从 {low:g} 到 {high:g}"
                        text = f"本款参考价 {row['price']}。有 {len(matched)} 件更贵款的已填属性并列最相近，参考价{span}。"
                elif not row["price"]:
                    text = "本款缺少站内参考价，无法判断哪些历史商品更贵。"
                elif not quoted:
                    text = "在当前筛选范围内，没有更早的同叶类参考价可供比较。"
                elif not dearer:
                    text = "在当前筛选范围内，有参考价的更早同叶类商品均未高于本款。"
                else:
                    text = f"有 {len(dearer)} 件历史同叶类商品参考价更高，现有记录里找不到与本款共有的已填属性。"
                text += " 题包缺少两款在相同条件下的检测结果。"
                if matched and c["market_category"] == "apparel":
                    text += "可索取两款同规格样品，在相同洗涤条件下比较起球和尺寸变化，再决定是否放行。"
                else:
                    text += "若放行取决于质量更好，需先核样。"
                action = "待核"
                return dict(topic=topic, answer=text, recommendation=action, facts=fields,
                            limits=limits, selected_attributes=list(price_attributes), comparison=comparison)
            elif previous and row["price"]:
                value = float(row["price"])
                lower = sum(p < value for p in previous)
                equal = previous.count(value)
                quantile = (lower + .5 * equal) / len(previous)
                distribution = dict(lower=lower, equal=equal, higher=len(previous)-lower-equal)
                scope = "所选属性全部吻合的更早同叶类商品" if selected else "更早的同叶类商品"
                text = (f"{scope}有 {len(previous)} 件记录了参考价，中位数为 {median(previous):g}。"
                        f"其中 {lower} 件比本款低，{equal} 件同价，{len(previous)-lower-equal} 件更高。"
                        f"本款位于 {quantile:.1%} 分位。")
                if selected:
                    text += f" 历史参考价范围 {min(previous):g} 至 {max(previous):g}。"
            elif selected and not quoted:
                text = f"更早的同叶类中有 {len(peers)} 件同时满足所选属性，其中没有可用报价。"
            else:
                text = "本款参考价或更早的同叶类报价缺失，暂时无法判断其价格位置。"
            if topic == "price":
                limits.append("同一叶类可包含不同属性、数量和规格；相对价位不足以认定标错。")
                return dict(topic=topic, answer=text, recommendation=action, facts=fields, limits=limits,
                            available_attributes=attributes(row), selected_attributes=list(price_attributes),
                            distribution=distribution,
                            can_compare_quality=any(words.intersection(attributes(r)) for r in dearer))
        elif topic in ("rule", "trend"):
            evidence = market_evidence or {}
            usable = (evidence.get("status") in {"live", "snapshot", "snapshot_fallback"}
                      and evidence.get("conclusion") and evidence.get("quote"))
            fields = [fact("本品类型依据", c["title"], "train.csv · attr_vals 本地匹配"),
                      fact("目标市场", market, "买手选择；供应商注册地不用于推断目的地")]
            if not usable:
                text = "本次没有取得适用于该商品、市场和问题的外部依据，沿用站内模型动作。"
                limits.append("可更换目标市场或核实实际商品类型；缺少来源时不估算热度或规则要求。")
            else:
                if topic == "rule":
                    text = evidence["conclusion"] + " 已生成本款的补件清单。"
                    action = "待核"
                    fields.append(fact("资质复核事项", self.reasons["R07"]["desc"], "audit_reason_dict.csv · R07"))
                    fields.append(fact("公开规则原文", evidence["quote"], evidence["url"]))
                    limits.append("目前材料未证实本品落入该规则、也未显示必需文件缺失。待核表示补材料。")
                else:
                    text = evidence["conclusion"] + " 维持站内动作。"
                    fields.append(fact("行业月报摘录", evidence["quote"], evidence["url"]))
                    limits.append("该统计覆盖类目或零售行业，无法还原某个款式在上架时的需求。")
                limits.append("来源的统计或生效时间见证据卡。脱敏上架批次没有公开日历映射。")
        else:
            code = re.search(r"\br(0[1-9]|1[0-2])\b", question, re.IGNORECASE)
            match = self.reasons.get(code.group(0).upper()) if code else next(
                (r for r in self.reasons.values() if r["name"] in question), None)
            if match:
                text = f"官方事项「{match['name']}」要求核对“{match['desc']}”。本品记录未给出足够材料判断该项，请补对应原件。"
                fields = [fact("审核事项", match["desc"], "audit_reason_dict.csv · " + match["code"])]
            else:
                text = "请指出要复核的证据，例如重复铺货、店铺评分、类内价格、市场趋势或市场规则。"
        return {"topic": topic, "answer": text, "recommendation": action, "facts": fields, "limits": limits}

    def reveal(self, item_id):
        self.headers[item_id]
        baseline = self.baselines[item_id]
        history = self.reviews[item_id]
        return {"baseline_score": baseline["score"], "baseline_verdict": baseline["verdict"],
                "baseline_reasons": baseline["top3_reasons"], "human_verdict": history["human_verdict"],
                "human_note": history["human_note"], "tier": self.items[item_id]["tier"],
                "source": "baseline_scores.csv · score/verdict/top3_reasons；human_review_sample.csv · human_verdict/human_note；train.csv · tier",
                "notes": "官方练习基线拟合了全训练集。这里展示收录的历史人审与真实档位；这名历史审核员当时没有使用本助手。"}
