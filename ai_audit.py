# -*- coding: utf-8 -*-
"""千川乘方助手 · AI 智能诊断模块

给「赔付体检」报告补上一颗会读懂数据的大脑：
  1. 总体诊断   —— 今天到底怎么回事、该不该继续投、怎么才能赔到
  2. 逐计划诊断 —— 每条计划 留 / 关 / 观察 / 加量，各有各的理由
  3. 日志解读   —— 中途改 ROI、频繁启停到底有没有踩红线
  4. 自由追问   —— 老板随口问，AI 基于真实数据回答
  5. 调整方案   —— 结构化输出，交给「预览 → 确认 → 执行 → 回读」链路

铁律：所有数字由程序先算好再喂给 AI，AI 只负责判断和解释——
      不许自己算数、不许编造数据里没有的数字、不确定就直说。
      方案里的数值只允许来自平台真实存在的档位，程序会二次校验。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
AI_BASE_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
AI_MODEL_DEFAULT = "glm-4-flash-250414"
AI_TIMEOUT = 90
MAX_PROPOSALS = 2   # 最多给几条可执行调整方案（多了是噪音，不是帮助）


def log(msg: str) -> None:
    print(msg, flush=True)


# ------------------------------------------------------------------ 配置

def conf() -> dict:
    try:
        c = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
    except Exception:
        c = {}
    return {
        "on": bool(c.get("ai_audit", True)),
        "key": str(c.get("ai_key") or "").strip(),
        "model": str(c.get("ai_model") or AI_MODEL_DEFAULT).strip(),
    }


def available() -> bool:
    c = conf()
    return bool(c["on"] and c["key"])


# ------------------------------------------------------------------ 调用

def chat(messages: list, max_tokens: int = 2600, timeout: int = AI_TIMEOUT) -> str | None:
    """调用智谱 GLM；任何异常都返回 None（上层自动回退规则版）。"""
    c = conf()
    if not c["on"] or not c["key"]:
        return None
    payload = json.dumps({
        "model": c["model"],
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        AI_BASE_URL,
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + c["key"],
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        txt = (d["choices"][0]["message"]["content"] or "").strip()
        return txt or None
    except Exception as e:
        log(f"  [AI] 调用失败：{type(e).__name__}: {e}")
        return None


def parse_json(txt: str | None):
    """从模型输出里稳健地抠出 JSON。"""
    if not txt:
        return None
    t = txt.strip()
    if "```" in t:
        for seg in t.split("```"):
            s = seg.strip()
            if s.lower().startswith("json"):
                s = s[4:].strip()
            if s[:1] in ("{", "["):
                t = s
                break
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        return None
    i = min(starts)
    for end in (t.rfind("}"), t.rfind("]")):
        if end > i:
            try:
                return json.loads(t[i:end + 1])
            except Exception:
                continue
    return None


# ------------------------------------------------------------------ 提示词

RULES_TEXT = """平台规则（抖音电商学习中心《巨量千川「乘方」成本保障规则》）：
1. 保障周期是单个自然日 00:00–23:59，只看当天。
2. 赔付要同时满足 4 个条件，缺一不可：
   ① 计划带「保」且在保障期内；
   ② 当日转化订单 ≥ 10 单；
   ③ 实际 ROI < 全天目标 ROI × 80%（这就是「门槛 ROI」）；
   ④ 没有违规操作。
3. 违规操作包括：相邻两次改 ROI 的间隔不足 1 小时；「乘方」与「全域投放」互切、增删营销服务成本项的间隔不足 1 小时；
   投放初期一有波动就急停、频繁启停也可能被判违规。
4. 全天目标 ROI = 总成交 ÷ 总出价金额。赔付金额 = 总实际消耗 − 总出价金额（小于 0 按 0，不满 0.01 元不发）。
5. 赔付以赠款形式发放，不能提现、不能转让；数据回传约 8 个自然日，最终以平台核算为准。
6. 一键起量等工具带来的订单不计入。"""

SYS_TEXT = f"""你是抖音电商「巨量千川 · 乘方 / 全域推广」的资深投放诊断专家。
你的服务对象是一个不懂技术、只看结论的电商老板，请用大白话给结论。

必须遵守的铁律：
1. 【不许自己算数】所有金额、订单数、ROI、门槛、赔付额、临界消耗，程序都已经算好写在数据里了。
   你只能直接引用这些数字，绝不允许自己计算、推算或换算，更不许写出数据里没有的数字。
2. 【不许编造】数据里没有的信息就不要提。确实需要更多信息才能判断的，直接写「数据不足，无法判断」。
3. 【不许张冠李戴】引用数字时必须和它对应的字段对上：
   「消耗」是花掉的钱，「成交/净成交」是收到的钱，「订单」是单数。
   花了钱但 0 成交 ≠ 0 消耗。写之前先确认这个数是哪个字段的。
4. 【不许说空话】不要写「建议优化投放结构」「提升素材质量」这类正确的废话。
   每条结论都要落到具体数字和具体动作上。
5. 【不许改变结论】如果数据里给了「今日赔付判定」，你的结论必须和它完全一致，不许说反、不许改口。
6. 【不许绝对化】除非数据里明确写了「违规操作：是」，否则遇到暂停、频繁启停、改 ROI 间隔不够，
   只能说「有失格风险」，绝不能断言「已经失去赔付资格」「肯定赔不了」。
7. 【区分事实和建议】事实只能来自给定数据；属于你的判断或建议，要让老板看得出这是建议。
8. 【要讲取舍】降低 ROI 目标更容易把实际 ROI 压到门槛以下（更容易触发赔付），但花的钱会明显变多、
   真实利润可能被压薄；提高 ROI 目标跑得慢、花费少。这个取舍必须讲清楚，不要一边倒。
9. 【不许张冠李戴到计划上】提到某条计划时，必须一字不差地用它在你面前出现的完整名称，
   不许简称、不许改写、不许把别的计划的名字安到这条计划上；
   引用数字时必须确认这个数来自这条计划的数据行，不许把 A 计划的数字套到 B 计划头上。
   如果你分不清某个数字属于哪条计划，就只写账户级的数字、不要指名计划。
10. 【老板的计划名约定】计划名是老板按固定格式起的：日期 - 产品代号 - 预估退货率% - 保本ROI - 成本 - 售价 - 该产品第几条计划
   （A=第1条，B=第2条），例如 `2026-12-22秋裤儿-25%-2.32-27.5-79.9-A`（日期后有没有「-」都可能）。
   每张计划卡里程序已经按这个约定解析成「计划名含义」并带上「实际ROI 高于/低于保本ROI」的结论，直接引用即可，不要再自己拆名字或算数。
   「保本ROI」是老板自己按成本/售价/退货率算的保本线：实际ROI 高于它 = 这单生意本身不亏，低于它 = 卖一单亏一单；
   它和乘方赔付的「门槛ROI」是两回事，绝对不要混为一谈，也不要把保本ROI说成赔付门槛。

{RULES_TEXT}

判断的优先级：先回答老板最关心的三件事——① 今天为什么赔/不赔；② 我该继续投还是该收手；
③ 怎么操作才可能拿到赔付。其次才是哪个计划该关、哪个该加预算。"""


# ------------------------------------------------------------------ 数据摘要

def meta_brief(meta: dict, actual_roi=None) -> str:
    """把计划名解析结果（老板的命名约定）压成一句给 AI 看的话；全部数字均为程序给定。"""
    if not meta:
        return ""
    bits = []
    if meta.get("code"):
        bits.append(f"产品代号 {meta['code']}")
    if meta.get("return_rate") is not None:
        bits.append(f"预估退货率 {float(meta['return_rate']):g}%")
    if meta.get("breakeven_roi") is not None:
        bits.append(f"老板算的保本ROI {float(meta['breakeven_roi']):g}")
    elif meta.get("cost") is not None:
        bits.append("（计划名里没写保本ROI）")
    if meta.get("cost") is not None:
        bits.append(f"成本 {float(meta['cost']):g}")
    if meta.get("price") is not None:
        bits.append(f"售价 {float(meta['price']):g}")
    if meta.get("seq"):
        bits.append(f"该产品第{meta['seq']}条计划（A=第1条，B=第2条）")
    be = meta.get("breakeven_roi")
    if be is not None and actual_roi is not None:
        try:
            a = float(actual_roi)
            b = float(be)
            if a <= 0:
                bits.append(f"实际ROI 0（今天有消耗但还没有净成交），低于保本ROI {b:g}")
            elif a >= b:
                bits.append(f"实际ROI {a:.2f} 高于保本ROI {b:g}（高 {a - b:.2f}，这单生意本身不亏）")
            else:
                bits.append(f"实际ROI {a:.2f} 低于保本ROI {b:g}（低 {b - a:.2f}，这单生意本身在亏）")
        except Exception:
            pass
    return "｜".join(bits)


def plan_card(c: dict, today: str = "") -> str:
    """把一条计划压成一行事实（数字全部来自程序已算好的结果）。"""
    sim = c.get("sim") or {}
    name = c.get("name") or ""
    bits = [
        f"计划ID {c.get('id')}",
        f"名称「{c.get('name') or c.get('short') or ''}」",
    ]
    mt = meta_brief(
        c.get("plan_meta") or {},
        c.get("actual_roi") if float(c.get("spend") or 0) > 0 else None,
    )
    if mt:
        bits.append("【计划名含义（老板命名约定，程序已解析）】" + mt)
    if today and name.startswith(today):
        bits.append("【今天新建】(冷启动期，0 消耗很正常)")
    bits += [
        f"状态 {c.get('status') or '未知'}" + ("（当前暂停）" if c.get("paused") else ""),
        f"带保 {'是' if c.get('insured') else '否'}",
        f"日预算 {c.get('budget')}",
        f"目标ROI {c.get('target_roi')}",
        f"今日消耗 {c.get('spend')}",
        f"净成交 {c.get('gmv')}",
        f"净成交订单 {c.get('orders')}",
        f"实际ROI {c.get('actual_roi')}",
        f"门槛ROI {c.get('threshold')}",
        f"是否可赔 {'是' if c.get('eligible') else '否'}",
        f"预计赔付 {c.get('est')}",
    ]
    if c.get("paused_today"):
        bits.append("今天被暂停过")
    if c.get("missing"):
        bits.append("卡在哪：" + "；".join(c["missing"][:3]))
    if sim.get("spend_trigger") is not None:
        bits.append(f"满10单后今日消耗超 {sim['spend_trigger']} 才开始赔")
    if c.get("roi_changes_detail"):
        ch = c["roi_changes_detail"]
        bits.append(f"今天改过 {len(ch)} 次 ROI：" + "、".join(
            f"{x.get('time','')[-8:]} {x.get('old')}→{x.get('new')}" for x in ch[:4]))
    return "- " + " | ".join(str(b) for b in bits)


def overview_block(data: dict, ana: dict) -> str:
    s = data.get("summary") or {}
    comps = ana.get("comps") or []
    ins = sum(1 for c in comps if c.get("insured"))
    elig = sum(1 for c in comps if c.get("eligible"))
    act = sum(1 for c in comps if not c.get("paused"))
    if elig > 0:
        verdict = f"【今日赔付判定（程序已定，你不得改变这个结论）】今天可赔：{elig} 条计划满足赔付条件，预估赔付 {ana.get('total_est')}"
    else:
        verdict = "【今日赔付判定（程序已定，你不得改变这个结论）】今天不赔：可赔计划 0 条"
    lines = [
        verdict,
        "【账户总览（程序算好的事实）】",
        f"今日消耗 {s.get('spend')} | 实际ROI {s.get('roi')} | 净成交 {s.get('net_gmv')} | "
        f"净成交订单 {s.get('orders')} | 综合订单成本 {s.get('order_cost')}",
        f"1小时退款额 {s.get('refund_1h')} | 净成交结算率 {s.get('settle_rate')} | 7日结算 {s.get('gmv_7d')}",
        f"计划总数 {len(comps)} | 带「保」{ins} 条 | 当前判定可赔 {elig} 条 | 在投 {act} 条",
    ]
    return "\n".join(lines)


def log_lines(data: dict, ana: dict) -> list:
    logs = data.get("logs") or {}
    names = {str(c.get("id")): (c.get("name") or c.get("short") or str(c.get("id")))
             for c in (ana.get("comps") or [])}
    out = []
    for pid, items in logs.items():
        if not items:
            continue
        nm = names.get(str(pid), str(pid))
        for it in items:
            body = it.get("content")
            if isinstance(body, list):
                body = " / ".join(body)
            out.append(f"- {nm}（ID {pid}）{it.get('time')} {it.get('title')}：{body}")
    return out


# ------------------------------------------------------------------ 诊断

PLAN_JSON_SCHEMA = """严格输出 JSON 数组，每个元素一个计划，字段如下：
{"id":"计划ID","verdict":"keep|close|watch|boost","reason":"一句话说清依据（必须引用给定数字）",
 "action":"具体动作（改什么改成多少，或「什么都不用做」）","risk":"这个动作对赔付资格/花费的影响"}"""

PLAN_PROMPT = """下面是千川乘方账户里的一批计划，每条都已由程序算好各项指标。

{overview}

本次要诊断的计划：
{cards}

请逐条诊断。判断标准：
- close（建议关停）：**只给「老计划 + 已有预算 + 今天 0 消耗 + 明显跑不动」**。
  今天新建的计划标了【今天新建】，冷启动期 0 消耗很正常，除非它已经跑了很久还完全没量，
  否则一律给 watch（观察），不要建议关停——很多计划就是靠堆数量凑订单。
- keep（保持）：表现正常，或正在接近赔付条件，明确告诉老板不要动。
- watch（观察）：数据太少、或动它有踩「改 ROI 间隔不足 1 小时」红线风险。
- boost（可加量）：ROI 达标、跑得动、预算快用完。
两条硬要求：
① 如果这个计划正在冲赔付（订单没满 10 单、或实际 ROI 还没跌破门槛），
   那么「先别动它、尤其别改 ROI」通常才是正确判断，如实写出来；
   不要建议「提高预算」这类会拖慢冲单或踩红线的动作。
② close 这个动作对老板是有代价的（计划可能就这一条，之后没法再冲赔付）。
   除非它明确在浪费钱，否则优先给 watch。
{schema}

只输出 JSON，不要任何解释文字。"""

SUMMARY_PROMPT = """下面是千川乘方账户的完整情况，程序已算好所有指标。

{overview}

全部计划：
{cards}

今天的改动日志：
{logs}

请给出三部分，严格输出 JSON：
{{
 "overall":"3~5 句大白话，说清：今天整体是什么情况、该不该继续投、钱主要花在哪、有什么隐患",
 "top3":[{{"title":"一句话结论（必须是一个带具体动作的短句，不能是问句）","why":"为什么（引用给定数字）","how":"具体怎么做（必须有具体对象+具体数字+具体动作）"}}],
 "risks":["风险点1","风险点2"]
}}

写 top3 的硬要求：
- title 要像老板助理说的话，例如「今天先别动小熊帽，还差 6 单满 10 单」或
  「盯住小熊帽消耗，跑到 ¥229.84 才开始赔」；**禁止**写成「今天为什么赔」「该不该继续投」这种问句或栏目名；
  **禁止**在标题里断言「失去赔付资格」「肯定赔不了」这类绝对结论，只能说「有风险」。
- how 必须落到具体对象和具体数字，例如「把 XX 的 ROI 目标从 2.17 调到 2.15（平台小幅起量档）」
  或「今天什么都别改」。**禁止**「优化出价」「提升素材质量」「调整投放结构」这类空话。
- 三条必须是**对老板有用的动作或盯梢指标**，不能三条都是「什么都不用做」；
  如果今天确实不该动任何计划，就给「盯住哪个数字、到多少算过线」这种可执行的观察点。
- 如果某一条实在凑不出带具体数字的可执行动作，就**不要**把它放进 top3，
  把它写进 risks 就行——top3 里空话比少一条更糟。

其他要求：
- overall 第一句必须和【今日赔付判定】完全一致（今天赔 / 今天不赔），不许说反、不许改口；
- 数字只能引用上面给出的，不许自己算、不许编；
- 拿不准的地方就明说「数据不足，无法判断」。"""


def _plan_cards(comps: list, ids: set = None, today: str = "") -> str:
    sel = [c for c in comps if ids is None or str(c.get("id")) in ids]
    return "\n".join(plan_card(c, today) for c in sel)


def _today() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d")


def diagnose(data: dict, ana: dict) -> dict:
    """产出 AI 诊断结果。任何一步失败都返回 ok=False，报告自动回退规则版建议。"""
    res = {
        "ok": False,
        "overall": "",
        "top3": [],
        "risks": [],
        "plans": [],
        "logs_note": "",
        "error": "",
    }
    if not available():
        res["error"] = "未开启 AI 诊断或未配置密钥，当前显示规则版建议。"
        return res

    comps = ana.get("comps") or []
    if not comps:
        res["error"] = "没有可诊断的计划数据。"
        return res

    ov = overview_block(data, ana)
    logs = log_lines(data, ana)
    today = _today()

    # 1) 逐批做逐计划诊断（几批并发跑，省时间）
    per = 6
    chunks = [comps[i:i + per] for i in range(0, len(comps), per)]

    def _diag_chunk(chunk):
        ids = {str(c.get("id")) for c in chunk}
        txt = chat([
            {"role": "system", "content": SYS_TEXT},
            {"role": "user", "content": PLAN_PROMPT.format(
                overview=ov, cards=_plan_cards(comps, ids, today), schema=PLAN_JSON_SCHEMA)},
        ], max_tokens=2600)
        got = parse_json(txt)
        if isinstance(got, dict):
            got = got.get("plans") or []
        if not isinstance(got, list):
            return []
        out = []
        for item in got:
            if isinstance(item, dict) and item.get("id"):
                item["id"] = str(item["id"])
                out.append(item)
        return out

    log(f"  [AI] 并发诊断 {len(chunks)} 批（共 {len(comps)} 条计划）…")
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(chunks) or 1)) as ex:
        chunk_results = list(ex.map(_diag_chunk, chunks))
    plan_diag = [item for r in chunk_results for item in r]
    if not plan_diag:
        res["error"] = "AI 逐计划诊断没有返回可用结果，已回退规则版建议。"
        return res

    # 2) 汇总 + 总体诊断 + 日志解读
    diag_by_id = {p["id"]: p for p in plan_diag}
    cards = "\n".join(
        plan_card(c, today) + ("  ||AI判断：%s｜%s" % (diag_by_id.get(str(c.get('id')), {}).get("verdict", "-"),
                                             diag_by_id.get(str(c.get('id')), {}).get("reason", "-"))
                        if str(c.get("id")) in diag_by_id else "")
        for c in comps
    )
    log_txt = "\n".join(logs[:80]) if logs else "（今天没有改动日志）"
    log("  [AI] 汇总总体诊断与日志解读…")
    txt = chat([
        {"role": "system", "content": SYS_TEXT},
        {"role": "user", "content": SUMMARY_PROMPT.format(
            overview=ov, cards=cards, logs=log_txt)},
    ], max_tokens=2600)
    got = parse_json(txt) or {}
    if not isinstance(got, dict):
        got = {}

    res["overall"] = str(got.get("overall") or "").strip()
    res["top3"] = [t for t in (got.get("top3") or []) if isinstance(t, dict)][:3]
    res["risks"] = [str(r) for r in (got.get("risks") or []) if str(r).strip()][:6]
    res["plans"] = plan_diag
    res["logs_note"] = "日志解读已并入总体诊断（AI 已逐条看过今天的改动记录）。"
    res["ok"] = bool(res["overall"] or res["plans"])
    if not res["ok"]:
        res["error"] = "AI 返回内容不完整，已回退规则版建议。"
    return res


# ------------------------------------------------------------------ 追问

ASK_PROMPT = """下面是千川乘方账户当前的真实数据（程序已算好的事实）和已有的诊断结论。

{overview}

全部计划：
{cards}

已有诊断结论：
{diag}

老板现在问：{q}

请直接回答他这个问题，用大白话，3~6 句。
三条硬要求：
1. 数字只能引用上面给出的，不许自己算、不许编。
2. 提到某条计划要用它上面的完整名称，不许只写一串计划 ID。
3. 不许断言「已经失去赔付资格」——除非数据里明确写了违规，否则只能说「有失格风险」「可能会被平台判违规」。
如果问题需要的数据这里没有，就直说「这个数据我这边看不到，建议去千川后台看 XX」。
不要输出 JSON，直接说话。"""


def answer(data: dict, ana: dict, ai: dict, question: str) -> dict:
    """自由追问：基于当前真实数据回答。"""
    if not available():
        return {"ok": False, "text": "AI 未开启，暂时不能追问。请先在 config.json 里配置 AI 密钥。"}
    comps = ana.get("comps") or []
    diag = (ai or {}).get("overall") or "（暂无 AI 诊断结论）"
    ov = overview_block(data, ana)
    cards = _plan_cards(comps, None, _today())
    log("  [AI] 回答追问…")
    txt = chat([
        {"role": "system", "content": SYS_TEXT},
        {"role": "user", "content": ASK_PROMPT.format(
            overview=ov, cards=cards, diag=diag, q=question)},
    ], max_tokens=1600)
    if not txt:
        return {"ok": False, "text": "AI 调用失败（网络或额度问题），稍后再试一次。"}
    return {"ok": True, "text": txt.strip()}


# ------------------------------------------------------------------ 调整方案（AI 出方案，程序校验）

PROPOSAL_PROMPT = """下面这些计划，程序已经查过它们在千川后台编辑页里**平台自己给的推荐档位**。
你要为其中值得调整的计划挑一个档位，给出调整方案。

{overview}

候选计划（含平台真实存在的 ROI 档位）：
{cards}

挑方案的规则：
1. 只能从每个计划给出的「平台可选ROI档位」里挑一个值，**不许自己编数字**。
2. 每条候选计划后面那句「这条计划今天：……」就是这条计划自己的指标，
   引用数字时**只能引用同一行的数字**，不许拿别的计划的订单数或消耗来给这条计划说话。
3. 先搞清楚机制再写理由：把 ROI 目标调**低**，系统就会放宽出价去抢量，花的钱变多、成交也变多，
   于是「实际 ROI = 成交 ÷ 消耗」会**往下走**，才更有可能跌到门槛 ROI 以下而触发赔付。
   所以降 ROI 目标是**拉低**实际 ROI，**不是**「提升」实际 ROI。
   代价是花的钱明显变多、真实利润可能被压薄——这句话必须写进 reason 里。
4. 只有满足下面之一才值得提方案：
   ① 这个计划今天还没改过 ROI、还在冲 10 单（订单没满 10 单），而平台档位里有一个比当前目标低的档位
      —— 降 ROI 目标更容易触发赔付，但会更费钱，你要写清这个取舍；
   ② 这个计划 ROI 达标、跑得动、预算快用完 —— 提预算方案。
   注意：平台规定「预算修改幅度不能小于 100 元」，所以预算方案的 value 和当前值至少要差 100。
5. 不满足条件的就不要给方案。宁可只给 1~2 条，也不要凑数。
6. 距离上次改 ROI 不满 1 小时的计划不许给 ROI 方案（会踩违规红线）。
7. **最多给 2 条**，按「最值得改」排序。降 ROI 目标会让花钱明显变多，是有代价的动作，
   不是越多越好——只挑最该动的那 1~2 条，其余不要提。
8. 每条 reason 必须写这条计划**特有的**信息（它花了多少、还差几单、客单价多少、为什么是它最该改），
   不许把同一句理由换个数字套到别的计划上。
9. 候选计划里如果给了「老板计划名含义」（预估退货率/保本ROI/成本/售价/第几条计划），reason 里要用上它来讲清取舍：
   卡片里已直接给出「实际ROI 高于/低于老板的保本ROI」的结论——低于就在亏、高于还在赚，要照实引用；
   降 ROI 目标拉量冲赔付的代价要说清（可能会把实际 ROI 拖到保本线以下，且更费钱）。
   只可引用卡片里给出的数字，不许自己算新数字；「保本ROI」和赔付的「门槛ROI」是两回事，不许混用。

严格输出 JSON 数组，每条：
{{"id":"计划ID","field":"target_roi|budget","value":数字,"current":数字,"reason":"一句话说明为什么改、改了会带来什么（引用该计划自己那一行的数字，写清降 ROI 会拉低实际 ROI 但更费钱）"}}
只输出 JSON。"""


def attach_metrics(opt: dict, comp: dict) -> dict:
    """把该计划自己的指标（订单/消耗/ROI/门槛等）挂到档位信息上，
    免得 AI 拿别的计划的数字来给这条计划提方案。"""
    if not opt or not comp:
        return opt
    sim = comp.get("sim") or {}
    opt["orders"] = comp.get("orders")
    opt["spend"] = comp.get("spend")
    opt["gmv"] = comp.get("gmv")
    opt["actual_roi"] = comp.get("actual_roi")
    opt["threshold"] = comp.get("threshold")
    opt["target_roi"] = comp.get("target_roi")
    opt["eligible"] = comp.get("eligible")
    opt["insured"] = comp.get("insured")
    opt["paused_today"] = comp.get("paused_today")
    opt["missing"] = comp.get("missing") or []
    opt["spend_trigger"] = sim.get("spend_trigger")
    opt["orders_need"] = sim.get("orders_need")
    opt["plan_meta"] = comp.get("plan_meta") or {}
    opt["comp_actual_roi"] = comp.get("actual_roi")
    return opt


def _options_block(pid: str, opt: dict) -> str:
    lines = [
        f"计划ID {pid}｜名称「{opt.get('label')}」",
        f"当前ROI目标 {opt.get('roi_current')}｜当前日预算 {opt.get('budget_current')}",
    ]
    mt = meta_brief(
        opt.get("plan_meta") or {},
        opt.get("comp_actual_roi") if float(opt.get("spend") or 0) > 0 else None,
    )
    if mt:
        lines.append("老板计划名含义（程序已解析）：" + mt)
    # 该计划自己的指标（AI 提方案只能引用这一行的数字）
    lines.append(
        f"这条计划今天：消耗 {opt.get('spend')}｜净成交 {opt.get('gmv')}｜净成交订单 {opt.get('orders')}｜"
        f"实际ROI {opt.get('actual_roi')}｜门槛ROI {opt.get('threshold')}｜带保 "
        f"{'是' if opt.get('insured') else '否'}｜当前判定可赔 {'是' if opt.get('eligible') else '否'}"
    )
    if opt.get("missing"):
        lines.append("卡在哪：" + "；".join(opt["missing"][:3]))
    if opt.get("spend_trigger") is not None:
        lines.append(f"满10单后今日消耗超 {opt['spend_trigger']} 才开始赔")
    ro = opt.get("roi_options") or []
    if ro:
        lines.append("平台可选ROI档位：" + "、".join(
            f"{o.get('label') if isinstance(o, dict) else o}"
            for o in ro))
    else:
        lines.append("平台可选ROI档位：（未取到）")
    if opt.get("last_roi_change"):
        lines.append(f"今天最后一次改 ROI：{opt['last_roi_change']}（距现在 {opt.get('gap_minutes')} 分钟）")
    else:
        lines.append("今天还没有改过 ROI")
    return "- " + " | ".join(lines)


def make_proposals(data: dict, ana: dict, options: dict) -> list:
    """让 AI 基于平台真实档位挑调整方案；程序再逐条校验。"""
    if not options or not available():
        return []
    comps = {str(c.get("id")): c for c in (ana.get("comps") or [])}
    cards = "\n".join(_options_block(pid, opt) for pid, opt in options.items())
    ov = overview_block(data, ana)
    log("  [AI] 生成调整方案…")
    txt = chat([
        {"role": "system", "content": SYS_TEXT},
        {"role": "user", "content": PROPOSAL_PROMPT.format(overview=ov, cards=cards)},
    ], max_tokens=1800)
    got = parse_json(txt)
    if isinstance(got, dict):
        got = got.get("proposals") or got.get("plans") or []
    if not isinstance(got, list):
        return []

    out = []
    for it in got:
        if not isinstance(it, dict):
            continue
        pid = str(it.get("id") or "")
        field = str(it.get("field") or "")
        opt = options.get(pid)
        if not opt or field not in ("target_roi", "budget"):
            continue
        try:
            val = float(it.get("value"))
        except Exception:
            continue
        cur = opt.get("roi_current") if field == "target_roi" else opt.get("budget_current")
        if field == "target_roi":
            # 只允许平台真实存在的档位
            allowed = []
            for o in (opt.get("roi_options") or []):
                try:
                    allowed.append(float(o["value"] if isinstance(o, dict) else o))
                except Exception:
                    pass
            if allowed and not any(abs(val - a) < 1e-6 for a in allowed):
                continue
            if not allowed and cur is not None and abs(val - float(cur)) < 1e-6:
                continue
            if opt.get("gap_minutes") is not None and float(opt["gap_minutes"]) < 60:
                continue  # 一小时内改过 ROI，不给方案
        else:
            if cur is None or abs(val - float(cur)) < 1e-6:
                continue
            if val <= 0 or val > 1000000:
                continue
        out.append({
            "id": pid,
            "name": opt.get("label") or pid,
            "field": field,
            "value": val,
            "current": cur,
            "reason": str(it.get("reason") or "").strip(),
            # 把这条计划在平台上的全部可选档位也带上，让老板可以点别的档位
            "alt_options": [
                {"label": o.get("label"), "value": o.get("value")}
                for o in (opt.get("roi_options") or []) if isinstance(o, dict)
            ] if field == "target_roi" else [],
        })
    # 降 ROI 目标是有代价的动作，方案太多就是噪音，只保留最值得改的少数条
    return out[:MAX_PROPOSALS]


# ------------------------------------------------------------------ 执行引擎（预览 → 确认 → 执行 → 回读）

CDP_URL = "http://127.0.0.1:9222"


def helper_owns_cdp() -> bool:
    """确认 9222 调试端口上的 Chrome 是工具专用实例（不是你自己那个）。

    防误伤闸门：只要 9222 上的 Chrome 不是用专用资料目录
    QianchuanAssistantChrome 启动的，一律当作「不是我的」——
    绝不连、绝不关。查不到进程信息时保守放行（不因为查不到就乱动）。
    """
    import subprocess
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -match 'remote-debugging-port=9222' } | "
        "ForEach-Object { $_.CommandLine }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=25, check=False,
        ).stdout or ""
    except Exception:
        return True
    owners = [l for l in out.splitlines() if l.strip()]
    if not owners:
        return False
    return all("QianchuanAssistantChrome" in l for l in owners)


def edit_url(aavid: str, pid: str) -> str:
    return (
        "https://qianchuan.jinritemai.com/create-ad/overall-product"
        f"?aavid={aavid}&adId={pid}&smartBidType=0&type=edit"
    )


READ_OPTIONS_JS = r"""() => {
  const roi = document.querySelector('#overallRoiInputNumber');
  const bud = document.querySelector('input[aria-label="投放日预算"]');
  const nameEl = document.querySelector('#overall-product-order-name');
  const rx = /(建议出价|小幅起量|高性价比|加速放量)/;
  const seen = new Set();
  const roiOptions = [];
  document.querySelectorAll('input[type="radio"]').forEach(el => {
    const aria = el.getAttribute('aria-label') || '';
    if (!rx.test(aria)) return;
    const v = parseFloat(el.value);
    if (isNaN(v)) return;
    if (seen.has(v)) return;
    seen.add(v);
    roiOptions.push({label: aria.replace(/\s+/g, ' ').trim(), value: v});
  });
  roiOptions.sort((a, b) => b.value - a.value);
  return {
    roi_current: roi ? parseFloat(roi.value) : null,
    budget_current: bud ? parseFloat(bud.value) : null,
    label: nameEl ? nameEl.value : '',
    roi_options: roiOptions,
  };
}"""


async def _read_options(page, aavid: str, pid: str) -> dict:
    await page.goto(edit_url(aavid, pid), wait_until="domcontentloaded", timeout=60000)
    try:
        await page.wait_for_selector('#overallRoiInputNumber', timeout=25000)
    except Exception:
        pass
    # 千川的推荐档位是异步渲染的，表单先出来、档位后出来，要等它稳定
    opt = {}
    for _ in range(10):
        try:
            opt = await page.evaluate(READ_OPTIONS_JS)
        except Exception as e:
            return {"err": f"{type(e).__name__}: {e}"}
        if opt.get("roi_options") or opt.get("roi_current") is None:
            break
        await asyncio.sleep(1.0)
    return opt


async def _do_execute(page, aavid: str, pid: str, field: str, value: float,
                     dry_run: bool = False) -> dict:
    """在编辑页填值 → 保存。返回执行过程信息。dry_run=True 时只填值不保存。"""
    await page.goto(edit_url(aavid, pid), wait_until="domcontentloaded", timeout=60000)
    sel = "#overallRoiInputNumber" if field == "target_roi" else 'input[aria-label="投放日预算"]'
    try:
        await page.wait_for_selector(sel, timeout=25000)
    except Exception:
        pass
    await asyncio.sleep(1.0)
    el = await page.query_selector(sel)
    if not el:
        return {"ok": False, "step": "open", "msg": "编辑页没找到输入框（页面结构可能变了），已放弃，没有改动任何东西。"}
    before = await el.input_value()
    if field == "budget":
        # 平台前端硬限制：预算修改幅度不能小于 100 元（页面上有这句提示）
        try:
            b = float(before)
            v = float(value)
            if abs(v - b) < 100:
                return {"ok": False, "step": "validate",
                        "msg": f"平台规定「预算修改幅度不能小于 100 元」（当前 {before:g}，目标 {value:g}），"
                               f"所以没有提交，账户没有任何改动。"}
        except Exception:
            pass
    await el.click()
    await el.fill("")
    await el.type(str(value), delay=40)
    await asyncio.sleep(0.4)
    after_fill = await el.input_value()
    if dry_run:
        return {
            "ok": abs(float(after_fill) - float(value)) < 1e-6,
            "step": "dryrun",
            "before": before,
            "after": after_fill,
            "msg": f"演练模式：已把输入框从 {before} 填成 {after_fill}，没有点保存，账户没有任何改动。",
        }
    btn = await page.query_selector('button:has-text("保存"), .aurora-qc-btn-primary:has-text("保存")')
    if not btn:
        return {"ok": False, "step": "fill", "msg": f"已填入 {after_fill}，但没找到「保存」按钮，未提交。"}
    await btn.click()
    await asyncio.sleep(3.0)
    # 回读验证
    try:
        check = await _read_options(page, aavid, pid)
    except Exception as e:
        check = {"err": str(e)}
    got = check.get("roi_current") if field == "target_roi" else check.get("budget_current")
    ok = got is not None and abs(float(got) - float(value)) < 1e-6
    return {
        "ok": ok,
        "step": "verify",
        "before": before,
        "after": got,
        "msg": ("已保存并回读确认生效。" if ok else
                f"已点保存，但回读到的值是 {got}（期望 {value}），请到千川后台确认一下。"),
    }


def execute_change(aavid: str, pid: str, field: str, value: float,
                   ensure_chrome=None, close_chrome=None, dry_run: bool = False) -> dict:
    """执行一次改动。必须由用户显式确认后才调用。dry_run=True 时只填值不保存。"""
    from playwright.async_api import async_playwright

    launched = False
    if ensure_chrome is not None:
        launched = bool(ensure_chrome())
    try:
        async def _run():
            pw = await async_playwright().start()
            try:
                # 防误伤闸门：9222 上必须确实是工具专用 Chrome 才连
                if not helper_owns_cdp():
                    raise RuntimeError(
                        '9222 调试端口上的浏览器不是工具专用的那个，'
                        '为了不碰你自己的 Chrome，已放弃操作（未连接、未关闭任何东西）。')
                browser = await pw.chromium.connect_over_cdp(CDP_URL)
                ctx = browser.contexts[0]
                page = next((p for p in ctx.pages if "qianchuan.jinritemai.com" in (p.url or "")), None)
                created = False
                if page is None:
                    page = await ctx.new_page()
                    created = True
                try:
                    return await _do_execute(page, aavid, pid, field, value, dry_run=dry_run)
                finally:
                    if created:
                        try:
                            await page.close()
                        except Exception:
                            pass
            finally:
                await pw.stop()

        return asyncio.run(_run())
    except Exception as e:
        return {"ok": False, "step": "run", "msg": f"执行失败：{type(e).__name__}: {e}"}
    finally:
        if launched and close_chrome is not None:
            time.sleep(1.2)
            try:
                close_chrome()
            except Exception:
                pass


def fetch_options_many(aavid: str, pids: list, ensure_chrome=None, close_chrome=None) -> dict:
    """并发只读抓取多条计划在千川后台的真实档位（不保存、不提交）。"""
    from playwright.async_api import async_playwright

    if not pids:
        return {}
    launched = False
    if ensure_chrome is not None:
        launched = bool(ensure_chrome())
    try:
        async def _run():
            pw = await async_playwright().start()
            try:
                # 防误伤闸门：9222 上必须确实是工具专用 Chrome 才连
                if not helper_owns_cdp():
                    raise RuntimeError(
                        '9222 调试端口上的浏览器不是工具专用的那个，'
                        '为了不碰你自己的 Chrome，已放弃操作（未连接、未关闭任何东西）。')
                browser = await pw.chromium.connect_over_cdp(CDP_URL)
                ctx = browser.contexts[0]
                pages, created = [], []
                for pid in pids:
                    page = await ctx.new_page()
                    created.append(page)
                    pages.append((pid, page))
                results = await asyncio.gather(
                    *[_read_options(p, aavid, pid) for pid, p in pages],
                    return_exceptions=True)
                out = {}
                for (pid, _), r in zip(pages, results):
                    if isinstance(r, dict) and not r.get("err"):
                        out[pid] = r
                    elif isinstance(r, Exception):
                        out[pid] = {"err": f"{type(r).__name__}: {r}"}
                for p in created:
                    try:
                        await p.close()
                    except Exception:
                        pass
                return out
            finally:
                await pw.stop()

        return asyncio.run(_run())
    except Exception as e:
        return {}
    finally:
        if launched and close_chrome is not None:
            time.sleep(1.2)
            try:
                close_chrome()
            except Exception:
                pass


def fetch_options(aavid: str, pid: str, ensure_chrome=None, close_chrome=None) -> dict:
    """只读抓取某计划在千川后台的真实档位（不保存、不提交）。"""
    from playwright.async_api import async_playwright

    launched = False
    if ensure_chrome is not None:
        launched = bool(ensure_chrome())
    try:
        async def _run():
            pw = await async_playwright().start()
            try:
                # 防误伤闸门：9222 上必须确实是工具专用 Chrome 才连
                if not helper_owns_cdp():
                    raise RuntimeError(
                        '9222 调试端口上的浏览器不是工具专用的那个，'
                        '为了不碰你自己的 Chrome，已放弃操作（未连接、未关闭任何东西）。')
                browser = await pw.chromium.connect_over_cdp(CDP_URL)
                ctx = browser.contexts[0]
                page = next((p for p in ctx.pages if "qianchuan.jinritemai.com" in (p.url or "")), None)
                created = False
                if page is None:
                    page = await ctx.new_page()
                    created = True
                try:
                    return await _read_options(page, aavid, pid)
                finally:
                    if created:
                        try:
                            await page.close()
                        except Exception:
                            pass
            finally:
                await pw.stop()

        return asyncio.run(_run())
    except Exception as e:
        return {"err": f"{type(e).__name__}: {e}"}
    finally:
        if launched and close_chrome is not None:
            time.sleep(1.2)
            try:
                close_chrome()
            except Exception:
                pass


# ------------------------------------------------------------------ 本地服务（追问 + 执行）

def make_server(aavid: str, data: dict, ana: dict, html: str, port: int = 8777,
                ensure_chrome=None, close_chrome=None):
    """起一个只监听 127.0.0.1 的小服务，提供报告页 + 追问 + 执行。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlparse

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            b = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(b)
            except Exception:
                pass

        def do_GET(self):
            p = urlparse(self.path).path
            if p in ("/", "/index.html"):
                self._send(200, html, "text/html; charset=utf-8")
            elif p == "/api/health":
                self._send(200, json.dumps({"ok": True, "ai": available()}, ensure_ascii=False))
            else:
                self._send(404, json.dumps({"error": "not found"}, ensure_ascii=False))

        def do_POST(self):
            p = urlparse(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            try:
                req = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                req = {}
            if p == "/api/ask":
                q = str(req.get("question") or "").strip()
                if not q:
                    self._send(400, json.dumps({"ok": False, "text": "问题不能为空"}, ensure_ascii=False))
                    return
                try:
                    r = answer(data, ana, ana.get("ai") or {}, q)
                except Exception as e:
                    r = {"ok": False, "text": f"AI 出错：{type(e).__name__}: {e}"}
                self._send(200, json.dumps(r, ensure_ascii=False))
            elif p == "/api/execute":
                if not req.get("confirm"):
                    self._send(400, json.dumps({"ok": False, "msg": "没有确认标记，已拒绝执行。"}, ensure_ascii=False))
                    return
                pid = str(req.get("id") or "")
                field = str(req.get("field") or "")
                if field not in ("target_roi", "budget"):
                    self._send(400, json.dumps({"ok": False, "msg": "不支持的改动类型。"}, ensure_ascii=False))
                    return
                try:
                    val = float(req.get("value"))
                except Exception:
                    self._send(400, json.dumps({"ok": False, "msg": "数值不合法。"}, ensure_ascii=False))
                    return
                if val <= 0 or val > 1000000:
                    self._send(400, json.dumps({"ok": False, "msg": "数值超出合理范围。"}, ensure_ascii=False))
                    return
                # 改 ROI 的红线保护：一小时内改过就不给执行
                if field == "target_roi":
                    comps = {str(c.get("id")): c for c in (ana.get("comps") or [])}
                    c = comps.get(pid) or {}
                    ch = (c.get("roi_changes_detail") or [])
                    if ch:
                        last = str(ch[-1].get("time") or "")
                        gap = minutes_since(last)
                        if gap is not None and gap < 60:
                            self._send(400, json.dumps({
                                "ok": False,
                                "msg": f"这条计划今天 {last} 刚改过 ROI，距现在只有 {gap} 分钟。"
                                       f"平台规则要求相邻两次改 ROI 间隔超过 1 小时，"
                                       f"现在改会让它当天失去成本保障，所以没有执行。"}, ensure_ascii=False))
                            return
                self._send(200, json.dumps(execute_change(
                    aavid, pid, field, val, ensure_chrome, close_chrome), ensure_ascii=False))
            else:
                self._send(404, json.dumps({"error": "not found"}, ensure_ascii=False))

    return ThreadingHTTPServer(("127.0.0.1", port), H)


def minutes_since(ts: str):
    from datetime import datetime
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None
    return int((datetime.now() - t).total_seconds() // 60)

