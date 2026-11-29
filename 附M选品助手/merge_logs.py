"""将多台电脑的选品助手 JSON 导出合并为一份已锁定会话证据链。"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parent))


DECISIONS = ("放行", "驳回")
CITABLE = ("live", "snapshot", "snapshot_fallback")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def export_sessions(sessions):
    interactive = [s for s in sessions if s["run_kind"] == "interactive"]
    inquiries = {s["id"]: [t for t in s["turns"] if t["answer"]["topic"] not in ("deferred", "quality_recheck")]
                 for s in interactive}
    lookups = [t["evidence"] for turns in inquiries.values() for t in turns if t["evidence"] and not t["cites_turn"]]
    tally = dict(locked_sessions=len(interactive), followups=sum(map(len, inquiries.values())),
                 distinct_items=len({s["card"]["item_id"] for s in interactive}),
                 online_sources=sum(e["status"] == "live" for e in lookups),
                 replayed_sources=sum(e["status"] in ("snapshot", "snapshot_fallback") for e in lookups),
                 adopted_recommendations=sum(s["decision"].get("adopted", False) for s in interactive),
                 overrides_after_followup=sum(bool(inquiries[s["id"]]) and s["decision"]["overridden"]
                                             and not s["decision"].get("adopted") for s in interactive),
                 explicit_external_change=sum(s["decision"]["evidence_seq"] is not None and
                     s["decision"]["without_evidence_decision"] != s["decision"]["decision"] for s in interactive))
    return dict(exported_at=now(), interactive=tally,
                counting_note="按交互模式记录；是否由真实队员或买手操作由队伍核实。技术验收单列。",
                technical_sessions=len(sessions)-len(interactive), sessions=sessions)


def check_locked(session):
    if not isinstance(session, dict) or not isinstance(session.get("id"), str) or not session["id"].strip():
        raise ValueError("缺少会话 ID")
    if session["run_kind"] not in ("interactive", "technical"):
        raise ValueError("记录模式无效")
    if not all(value.strip() for value in (session["created_at"], session["market"], session["card"]["item_id"])):
        raise ValueError("缺少创建时间、市场或商品编号")
    decision = session.get("decision")
    if not isinstance(decision, dict):
        raise ValueError("会话尚未锁定")
    final, initial = decision["decision"], session["card"]["decision"]
    if (final not in DECISIONS or initial not in DECISIONS or decision["initial_decision"] != initial
            or decision["overridden"] is not (final != initial)
            or not decision["reason"].strip() or not decision["time"].strip()):
        raise ValueError("最终判断、初判或改判理由不一致")
    turns = session["turns"]
    if not isinstance(turns, list):
        raise ValueError("追问应为逐轮列表")
    if "adopted" in decision:
        from assistant_core import propose_action
        proposal = propose_action(session["card"], turns)
        if (decision["adopted"] is not True or final != proposal["action"] or decision["reason"] != proposal["reason"]
                or decision.get("review_turn") != proposal.get("review_turn")):
            raise ValueError("一键采纳记录与当时的系统建议不一致")
    for seq, turn in enumerate(turns, 1):
        if (type(turn["seq"]) is not int or turn["seq"] != seq or not turn["time"].strip()
                or not turn["question"].strip() or not turn["answer"]["answer"].strip()):
            raise ValueError(f"第 {seq} 轮缺少按序保存的问答")
        evidence, cited = turn["evidence"], turn["cites_turn"]
        if evidence is not None and evidence["status"] not in (*CITABLE, "unavailable"):
            raise ValueError(f"第 {seq} 轮来源状态无效")
        if evidence and evidence["status"] in CITABLE:
            required = ("query", "source", "url", "published_at", "retrieved_at", "quote", "conclusion", "time_basis")
            if not all(isinstance(evidence.get(k), str) and evidence[k].strip() for k in required):
                raise ValueError(f"第 {seq} 轮缺少外部证据的出处、时间、原文、结论或时间适用说明")
        if cited is not None and (type(cited) is not int or not 1 <= cited < seq
                or not evidence or evidence != turns[cited-1]["evidence"]):
            raise ValueError(f"第 {seq} 轮引用与前序证据不符")
        answer = turn["answer"]
        if answer.get("topic") == "local_source":
            origin = answer.get("origin_turn")
            if type(origin) is not int or not 1 <= origin < seq or evidence is not None or cited is not None:
                raise ValueError(f"第 {seq} 轮站内出处须指向更早的站内回答")
            original = turns[origin - 1]["answer"]
            if (original["topic"] not in ("price", "quality_comparison", "quality_documents")
                    or answer["recommendation"] != original["recommendation"] or answer["facts"] != original["facts"]):
                raise ValueError(f"第 {seq} 轮站内出处与第 {origin} 轮的依据或建议不符")
    seq, without = decision["evidence_seq"], decision["without_evidence_decision"]
    if seq is not None or without is not None:
        if (type(seq) is not int or not 1 <= seq <= len(turns) or without not in (*DECISIONS, "待核")
                or not turns[seq-1]["evidence"] or turns[seq-1]["evidence"]["status"] not in CITABLE):
            raise ValueError("最终判断的证据引用或移除证据后的动作无效")


def merge(inputs, output, review_page=False):
    sessions, origins = {}, {}
    for path in inputs:
        if path.resolve() == output.resolve() or (output.exists() and path.samefile(output)):
            raise ValueError(f"输出文件与输入相同：{path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{path} 不是有效的 UTF-8 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path} 不是选品助手的会话或累计导出")
        records = data.get("sessions", [data])
        if not isinstance(records, list):
            raise ValueError(f"{path} 中的 sessions 应为列表")
        for index, session in enumerate(records, 1):
            origin = f"{path}（第 {index} 条）"
            try:
                check_locked(session)
                content = json.dumps(session, ensure_ascii=False, sort_keys=True, allow_nan=False)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ValueError(f"{origin} 记录无效：{exc}") from exc
            key = session["id"]
            if key in origins:
                previous_origin, previous_content = origins[key]
                if previous_content != content:
                    raise ValueError(f"会话 {key} 内容冲突：{previous_origin} 和 {origin}")
            else:
                sessions[key] = session
                origins[key] = (origin, content)

    result = export_sessions(sorted(sessions.values(), key=lambda s: (s["created_at"], s["id"])))
    temp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False)
    temp_path = Path(temp.name)
    try:
        with temp:
            if review_page:
                from evidence_review import render_review
                temp.write(render_review(result["sessions"]))
            else:
                json.dump(result, temp, ensure_ascii=False, allow_nan=False, indent=2)
            temp.write("\n")
        temp_path.replace(output)
    finally:
        temp_path.unlink(missing_ok=True)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path, nargs="+", help="单次证据链或累计导出 JSON")
    cli.add_argument("--out", type=Path, required=True, help="汇总 JSON 或离线评阅页的保存路径")
    cli.add_argument("--review-page", action="store_true", help="将核验后的记录保存为可离线阅读的 HTML")
    args = cli.parse_args()
    if args.review_page and args.out.suffix.lower() not in {".html", ".htm"}:
        cli.error("离线评阅页的输出路径应以 .html 或 .htm 结尾")
    try:
        result = merge(args.inputs, args.out, review_page=args.review_page)
    except (OSError, ValueError) as exc:
        cli.exit(2, f"{exc}\n")
    stats = result["interactive"]
    print(f"{args.out}：交互模式 {stats['locked_sessions']} 次锁定、{stats['followups']} 条追问、"
          f"{stats['overrides_after_followup']} 次追问后改判；技术模式 {result['technical_sessions']} 次锁定。")


if __name__ == "__main__":
    main()
