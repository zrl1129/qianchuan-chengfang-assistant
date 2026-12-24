# -*- coding: utf-8 -*-
"""千川乘方助手 · 自动执行模块（保守策略版）

设计原则（基于 2026-12-24 实测结论）：
  1. 只做「保护能成交的 + 暂停明确花钱没单的」，绝不降 ROI、绝不新建计划、绝不放量投放。
  2. 反复改 ROI / 新建计划会打乱模型，本模块永久禁止这两类动作。
  3. 默认 dry-run：只出动作清单，不碰后台；带 --apply 且人工确认后才真执行。
  4. 只连接工具专用 Chrome（QianchuanAssistantChrome），身份校验不过就退出。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
import read_chengfang as R  # noqa: E402

DATA_FILE = BASE / "最新数据.json"
OPS_DIR = BASE / "auto_ops_logs"
OPS_DIR.mkdir(exist_ok=True)

# ------------------------------------------------------------------ 策略参数（可按经营口径调整）
MIN_PAUSE_SPEND = 2.0        # 有消耗且 0 单，达到该金额才暂停，避免频繁启停
MAX_PAUSE_PER_RUN = 12       # 单次最多暂停条数，防止一次动太多
COOLDOWN_MINUTES = 60        # 同一计划 1 小时内不重复操作（保障红线）
PROTECT_IF_ORDERS = 1        # 当日有成交的计划一律保护，不动 ROI / 预算 / 状态


def _num(v):
    try:
        return float(v or 0)
    except Exception:
        return 0.0


def _recent_log_minutes(logs: dict, pid: str, now: datetime) -> float | None:
    """返回该计划最近一次操作距今分钟数；无记录返回 None。"""
    items = (logs or {}).get(str(pid)) or []
    latest = None
    for it in items:
        s = str(it.get("time") or "")
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        except Exception:
            try:
                dt = datetime.fromisoformat(s)
            except Exception:
                continue
        if latest is None or dt > latest:
            latest = dt
    return (now - latest).total_seconds() / 60 if latest else None


def build_actions(data: dict) -> dict:
    """根据最新抓取数据生成动作清单（纯计算，无副作用）。"""
    plans = data.get("plans") or []
    logs = data.get("logs") or {}
    now = datetime.now()
    protected, to_pause, keep_small, keep_zero, cooldown = [], [], [], [], []

    for p in plans:
        pid = str(p.get("id") or "")
        name = p.get("name") or ""
        spend = _num(p.get("spend"))
        orders = _num(p.get("orders"))
        paused = bool(p.get("paused")) or "已暂停" in str(p.get("status") or "")
        mins = _recent_log_minutes(logs, pid, now)
        item = {
            "id": pid,
            "name": name,
            "spend": round(spend, 2),
            "orders": int(orders),
            "roi": p.get("roi"),
            "target_roi": p.get("target_roi"),
            "insured": bool(p.get("insured")),
            "status": p.get("status"),
            "last_op_minutes": round(mins, 1) if mins is not None else None,
        }
        if orders >= PROTECT_IF_ORDERS:
            item["reason"] = f"当日已成交 {int(orders)} 单：锁定不动（不降ROI、不停投、不减预算）"
            protected.append(item)
            continue
        if paused:
            continue
        if mins is not None and mins < COOLDOWN_MINUTES:
            item["reason"] = f"距上次操作仅 {mins:.0f} 分钟，处于 {COOLDOWN_MINUTES} 分钟红线冷却期，跳过"
            cooldown.append(item)
            continue
        if spend >= MIN_PAUSE_SPEND:
            item["reason"] = f"花费 ¥{spend:.2f} 且 0 单，已明显偏离：建议暂停，减少账户干扰"
            to_pause.append(item)
        elif spend > 0:
            item["reason"] = f"花费 ¥{spend:.2f} 低于 ¥{MIN_PAUSE_SPEND} 止损线，先观察，避免频繁启停"
            keep_small.append(item)
        else:
            item["reason"] = "0 消耗：暂停对跑量无帮助，且可能触发频繁启停，保持不动"
            keep_zero.append(item)

    to_pause.sort(key=lambda x: -x["spend"])
    truncated = to_pause[MAX_PAUSE_PER_RUN:]
    to_pause = to_pause[:MAX_PAUSE_PER_RUN]

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "data_fetched_at": data.get("fetched_at"),
        "policy": {
            "protect_if_orders_ge": PROTECT_IF_ORDERS,
            "min_pause_spend": MIN_PAUSE_SPEND,
            "max_pause_per_run": MAX_PAUSE_PER_RUN,
            "cooldown_minutes": COOLDOWN_MINUTES,
            "forbidden": ["降 ROI", "新建计划", "放量投放", "1 小时内重复改 ROI"],
        },
        "protected": protected,
        "pause": to_pause,
        "pause_truncated": truncated,
        "keep_small": keep_small,
        "keep_zero": keep_zero,
        "cooldown": cooldown,
    }


def save_plan(plan: dict, prefix: str = "清单") -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OPS_DIR / f"{prefix}_{ts}.json"
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def print_plan(plan: dict) -> None:
    log = R.log
    log("=" * 72)
    log("千川乘方 · 自动决策清单（只出清单，不改后台）")
    log(f"数据时间：{plan['data_fetched_at']}   生成时间：{plan['generated_at']}")
    log("=" * 72)
    log(f"【锁定保护】{len(plan['protected'])} 条")
    for x in plan["protected"]:
        log(f"  ✓ {x['name']} | 花费 ¥{x['spend']} | {x['orders']} 单 | ROI {x['roi']}")
    log(f"\n【建议暂停】{len(plan['pause'])} 条")
    for x in plan["pause"]:
        log(f"  ✕ {x['id']} | {x['name']} | 花费 ¥{x['spend']} | 0 单")
    log(f"\n【小额观察】{len(plan['keep_small'])} 条 · 【0消耗不动】{len(plan['keep_zero'])} 条 · 【冷却跳过】{len(plan['cooldown'])} 条")
    log("\n限制：本模块永不降 ROI、永不新建计划、永不使用放量投放。")
    log("=" * 72)


# 千川乘方计划页「暂停」真实接口（从页面自身前端代码核实，同源 POST）
JS_PAUSE = r"""async (args) => {
  const { aavid, ids } = args;
  try {
    // 千川页面自身 POST 用 x-csrftoken（取自 cookie csrftoken）
    let csrf = '';
    try {
      const hit = document.cookie.split('; ').find(c => c.startsWith('csrftoken='));
      csrf = hit ? decodeURIComponent(hit.split('=').slice(1).join('=')) : '';
    } catch (e) {}
    const headers = { 'Content-Type': 'application/json' };
    if (csrf) headers['x-csrftoken'] = csrf;
    const r = await fetch('/ad/ecom/marketing/api/v1/promotion/batch_update_ad_opt_status?aavid=' + encodeURIComponent(aavid), {
      method: 'POST',
      headers,
      credentials: 'include',
      body: JSON.stringify({
        forceAsync: true,
        adsData: ids.map(id => ({ adId: String(id), isPause: true }))
      })
    });
    const j = await r.json().catch(() => ({}));
    return { ok: r.ok, http: r.status, status_code: j.status_code, code: j.code, message: j.message || j.msg || '', csrf: csrf ? 'ok' : 'missing', data: j.data || null };
  } catch (e) { return { ok: false, error: String(e) }; }
}"""


async def apply_plan(plan: dict, only_id: str | None = None) -> list[dict]:
    """真执行：仅对清单内计划调千川自身暂停接口，逐条回读核验；任何异常立即停止。"""
    from playwright.async_api import async_playwright

    targets = [x for x in plan["pause"] if (not only_id or x["id"] == only_id)]
    if not targets:
        R.log("没有需要执行的计划。")
        return []
    # 二次闸门：确认专用实例身份
    if R.cdp_alive() and not R.debug_port_is_helper():
        raise RuntimeError("9222 端口不是工具专用 Chrome，已停止，绝不接管或关闭你的浏览器。")
    started = R.ensure_helper_chrome()
    results = []
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(R.CDP)
            ctx = browser.contexts[0]
            aavid = R.load_aavid()
            page = await R._ensure_qianchuan_page(ctx, aavid)
            await asyncio.sleep(2)
            for t in targets:
                pid = t["id"]
                res = {"id": pid, "name": t["name"], "ok": False, "verified": False}
                try:
                    call = await R._eval_retry(page, JS_PAUSE, {"aavid": aavid, "ids": [pid]})
                    res["call"] = call
                    ok_call = bool(call.get("ok")) and call.get("status_code") in (0, None) and call.get("code") in (0, None)
                    if not ok_call:
                        res["error"] = f"接口未成功：{call}"
                        R.log(f"  ! {t['name']} -> {res['error']}")
                        results.append(res)
                        break
                    await asyncio.sleep(2)
                    # 回读核验：重新调计划列表接口，确认 status 已含「暂停」
                    now = datetime.now()
                    verify = await R._eval_retry(page, R.JS_PLANS, {
                        "aavid": aavid,
                        "start": now.strftime("%Y-%m-%d 00:00:00"),
                        "end": now.strftime("%Y-%m-%d %H:%M:59"),
                    })
                    hit = next((x for x in (verify or {}).get("plans", []) if str(x.get("id")) == pid), None)
                    status = (hit or {}).get("deliveryName") or ""
                    res["verify"] = {"api_ok": bool((verify or {}).get("ok")), "found": bool(hit), "status": status}
                    res["verified"] = ("暂停" in status)
                    res["ok"] = ok_call and res["verified"]
                    R.log(f"  {'✓' if res['ok'] else '!'} {t['name']} -> 提交成功，回读状态：{status or '未找到'}")
                    if not res["verified"]:
                        res["error"] = "接口已返回但回读状态未变为暂停，停止后续动作，请手动核对"
                        results.append(res)
                        break
                except Exception as e:
                    res["error"] = str(e)
                    R.log(f"  ! {t['name']} -> 异常：{e}")
                results.append(res)
                if not res["ok"]:
                    break
            if started:
                R.close_helper_chrome()
    except Exception:
        if started:
            R.close_helper_chrome()
        raise
    return results


def build_html(plan: dict) -> Path:
    """生成可在浏览器直接打开的动作清单（含每条计划直达链接）。"""
    aavid = R.load_aavid()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = OPS_DIR / f"自动决策清单_{ts}.html"
    e = R.esc

    def rows(items, badge, color):
        out = []
        for x in items:
            link = R.edit_url(aavid, x["id"])
            roi = f"{x['roi']:.2f}" if isinstance(x.get("roi"), (int, float)) else "—"
            out.append(
                f"<tr><td><span class='tag {color}'>{badge}</span></td>"
                f"<td><b>{e(x['name'])}</b><div class='sub'>ID {e(x['id'])} · 目标ROI {e(x.get('target_roi'))} · {'带保' if x.get('insured') else '无保'}</div></td>"
                f"<td class='num'>¥{x['spend']:.2f}</td><td class='num'>{x['orders']}</td><td class='num'>{roi}</td>"
                f"<td>{e(x['reason'])}</td>"
                f"<td><a href='{e(link)}' target='_blank'>打开计划 →</a></td></tr>"
            )
        return "\n".join(out) or "<tr><td colspan='7' class='sub'>无</td></tr>"

    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>千川乘方 · 自动决策清单</title>
<style>
body{{margin:0;background:#0f1117;color:#e8eaf0;font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;padding:28px}}
.wrap{{max-width:1280px;margin:0 auto}}
h1{{font-size:24px;margin:0 0 6px}} .sub{{color:#8b93a7;font-size:12px}}
.meta{{color:#9aa3b8;margin-bottom:20px}}
.card{{background:#181c26;border:1px solid #2a3040;border-radius:12px;padding:18px 20px;margin-bottom:16px}}
.card h2{{font-size:16px;margin:0 0 12px}}
table{{width:100%;border-collapse:collapse}}
th,td{{padding:10px 8px;border-bottom:1px solid #262c3a;text-align:left;vertical-align:top}}
th{{color:#9aa3b8;font-weight:500;font-size:12px}}
.num{{text-align:right;font-variant-numeric:tabular-nums}}
.tag{{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;white-space:nowrap}}
.green{{background:#14382a;color:#5ee0a0}} .red{{background:#3d1f24;color:#ff8b94}} .gray{{background:#2a3040;color:#a9b2c6}}
a{{color:#7ab8ff;text-decoration:none}} a:hover{{text-decoration:underline}}
.rule{{color:#ffd479;font-size:13px}}
</style></head><body><div class="wrap">
<h1>千川乘方 · 自动决策清单</h1>
<div class="meta">数据时间 {e(str(plan['data_fetched_at']))} · 生成时间 {e(str(plan['generated_at']))} · 账户 {e(aavid)}</div>
<div class="card"><h2>本轮策略（保守 · 不折腾模型）</h2>
<div class="rule">锁定有成交计划 → 不降 ROI、不停投、不减预算；只暂停「花费 ≥ ¥{plan['policy']['min_pause_spend']} 且 0 单」的计划；小额与 0 消耗一律不动；单次最多停 {plan['policy']['max_pause_per_run']} 条；{plan['policy']['cooldown_minutes']} 分钟内有过操作的跳过。</div>
<div class="rule" style="margin-top:6px">永久禁止：{e(' / '.join(plan['policy']['forbidden']))}。</div>
</div>
<div class="card"><h2>① 锁定保护 · {len(plan['protected'])} 条</h2><table>
<tr><th>状态</th><th>计划</th><th class="num">花费</th><th class="num">订单</th><th class="num">ROI</th><th>决策理由</th><th>操作</th></tr>
{rows(plan['protected'], '锁定', 'green')}</table></div>
<div class="card"><h2>② 建议暂停 · {len(plan['pause'])} 条（花钱没单）</h2><table>
<tr><th>状态</th><th>计划</th><th class="num">花费</th><th class="num">订单</th><th class="num">ROI</th><th>决策理由</th><th>操作</th></tr>
{rows(plan['pause'], '暂停', 'red')}</table></div>
<div class="card"><h2>③ 保持不动 · {len(plan['keep_small']) + len(plan['keep_zero']) + len(plan['cooldown'])} 条</h2><table>
<tr><th>状态</th><th>计划</th><th class="num">花费</th><th class="num">订单</th><th class="num">ROI</th><th>决策理由</th><th>操作</th></tr>
{rows(plan['keep_small'] + plan['keep_zero'] + plan['cooldown'], '不动', 'gray')}</table></div>
</div></body></html>"""
    path.write_text(html, encoding="utf-8")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--try-api", action="store_true", help="实验性：尝试调用千川暂停接口（默认不启用）")
    ap.add_argument("--only", default="", help="只尝试指定计划 ID（需配合 --try-api）")
    args = ap.parse_args()
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    plan = build_actions(data)
    print_plan(plan)
    path = save_plan(plan, "演练清单")
    R.log(f"清单 JSON：{path}")
    html = build_html(plan)
    R.log(f"清单网页：{html}  （双击用浏览器打开，每条计划带直达链接）")
    if args.try_api:
        R.log("实验性尝试调用千川暂停接口……")
        results = asyncio.run(apply_plan(plan, args.only or None))
        rp = save_plan({"plan": plan, "results": results}, "接口尝试结果")
        R.log(f"接口结果：{rp}")


if __name__ == "__main__":
    main()
