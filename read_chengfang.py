# -*- coding: utf-8 -*-
"""千川「乘方 / 全域推广」赔付体检 · 最终版

双击「双击看乘方赔付.bat」即可：
  1) 自动拉起工具专用 Chrome（复制过你的千川登录态，绝不动你正在用的 Chrome）
  2) 只读抓取：乘方计划列表 + 分时数据 + 操作日志
  3) 生成一份「一眼看懂能不能赔」的体检报告，并在你的 Chrome 里打开
  4) 自动关闭工具专用 Chrome

数据口径（巨量千川《乘方成本保障规则》主计划·推商品·控成本）：
  · 保障周期：单个自然日当日 00:00-23:59
  · 条件：① 带「保」在保障期 ② 当日转化订单 ≥ 10 单
          ③ 实际 ROI < 全天目标 ROI × 80%
          ④ 没有违规操作（相邻两次改 ROI 要间隔 > 1 小时；乘方/全域互切或
             增删成本项间隔 ≥ 1 小时；投放初期急停、频繁启停可能失格）
  · 全天目标 ROI = 总成交 ÷ 总出价金额；
    总出价金额 = Σ 各时段（该时段成交 ÷ 该时段目标 ROI − 该时段预估达人佣金）
  · 赔付金额 = 总实际消耗 − 总出价金额（负数按 0）
  · 赠款发放，不可提现；推商品数据回传约 8 个自然日，以平台核算为准。
  本工具按小时成交量与当时生效的目标 ROI 分段加权近似，未扣平台剔除订单。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
import ai_audit  # noqa: E402  AI 智能诊断模块（同目录）
LOCAL_CONFIG = BASE / "config.json"
CDP = "http://127.0.0.1:9222"
QIANCHUAN_HOME = "https://qianchuan.jinritemai.com/"
LIST_URL = (
    "https://qianchuan.jinritemai.com/overall-prom"
    "?aavid={aavid}&campaignType=1&uniTab=ad&page=1&pageSize=50"
)


def log(msg: str) -> None:
    print(msg, flush=True)


# ------------------------------------------------------------------ 环境与 Chrome

def load_aavid() -> str:
    if LOCAL_CONFIG.exists():
        try:
            data = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
            if data.get("aavid"):
                return str(data["aavid"]).strip()
        except Exception:
            pass
    return ""


def chrome_exe() -> str | None:
    for p in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
    ):
        if p.is_file():
            return str(p)
    return None


def cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(CDP + "/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _helper_profile() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "QianchuanAssistantChrome"


def _launch_chrome(visible: bool = False, url: str = QIANCHUAN_HOME) -> None:
    exe = chrome_exe()
    if not exe:
        raise RuntimeError("没找到 Chrome，请确认电脑装了 Google Chrome。")
    args = [
        exe,
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=9222",
        f"--user-data-dir={_helper_profile()}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if visible:
        # 显式指定可见坐标，避免沿用后台隐藏窗口的 -32000 位置导致登录页跑到屏幕外拉不回来
        args += ["--new-window", "--window-position=120,80", "--window-size=1280,860", url]
    else:
        args += ["--window-position=-32000,-32000", "--window-size=1280,800", url]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, close_fds=True, creationflags=flags)


HELPER_PROFILE_NAME = "QianchuanAssistantChrome"


def _chrome_cmdlines() -> list:
    """列出所有 chrome.exe 的命令行（用于判断某个 Chrome 到底是谁的）。"""
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "ForEach-Object { $_.CommandLine }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=25, check=False,
        ).stdout or ""
    except Exception:
        return []
    return [l for l in out.splitlines() if l.strip()]


def debug_port_is_helper() -> bool:
    """确认 9222 调试端口上的 Chrome 确实是工具专用实例。

    这是防止误伤用户浏览器的第一道闸：只要 9222 上的 Chrome 不是
    用 QianchuanAssistantChrome 资料目录启动的（比如你自己开了调试端口），
    一律当作「不是我的」，绝不连、绝不关。
    查不到进程信息时保守返回 True（不因为查不到就乱动）。
    """
    lines = _chrome_cmdlines()
    if not lines:
        return True
    owners = [l for l in lines if "remote-debugging-port=9222" in l]
    if not owners:
        return False
    return all(HELPER_PROFILE_NAME in l for l in owners)


def ensure_helper_chrome() -> bool:
    """确保工具专用 Chrome 在 9222 上（绝不动用户自己的 Chrome）。
    返回 True 表示是这次新拉起来的（读完会关掉它）。"""
    if cdp_alive():
        # 端口活着，但先确认它是谁的 —— 不是专用实例就绝不接管
        if not debug_port_is_helper():
            raise RuntimeError(
                "9222 调试端口被别的 Chrome 占着（不是工具专用的那个）。"
                "为了不碰你的浏览器，我已停止操作，不会连接也不会关闭它。\n"
                "如果你自己开了带调试端口的 Chrome，请关掉那个窗口再试。"
            )
        return False
    _launch_chrome(visible=False)
    for _ in range(40):
        time.sleep(1)
        if cdp_alive():
            if not debug_port_is_helper():
                raise RuntimeError(
                    "工具专用 Chrome 启动后，9222 端口上的进程身份不符合预期，"
                    "已停止操作，不会关闭任何浏览器。"
                )
            return True
    raise RuntimeError("工具专用 Chrome 没能在 9222 启动，请重试一次。")


def close_helper_chrome() -> None:
    """只关掉工具专用 Chrome。

    双重保险（2026-12-22 加固）：
      ① 必须命令行里同时含专用 user-data-dir 与调试端口参数；
      ② 只杀带 --user-data-dir 的主进程，不逐个杀子进程。
    任何一条不满足就什么都不做，绝不碰你自己的 Chrome。
    """
    if sys.platform != "win32":
        return
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -match 'user-data-dir=.*{HELPER_PROFILE_NAME}' "
        "-and $_.CommandLine -match 'remote-debugging-port=9222' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=20,
            check=False,
        )
    except Exception:
        pass


def _clear_helper_login_cookies(url: str = QIANCHUAN_HOME) -> None:
    """清掉工具专用 Chrome 里失效/串号的巨量·千川登录 cookie，强制回到扫码登录页。

    只操作 QianchuanAssistantChrome 专用实例（先做身份校验），绝不碰用户自己的 Chrome。
    """
    import asyncio
    from playwright.async_api import async_playwright

    async def _run():
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(CDP)
            ctx = browser.contexts[0]
            cookies = await ctx.cookies()
            # 专用 profile 只用于千川登录，清掉全部旧 cookie 即可强制回到扫码页
            if cookies:
                await ctx.clear_cookies()
            page = next((p for p in ctx.pages if (p.url or "").startswith("http")), None)
            if page is None:
                page = await ctx.new_page()
            try:
                await page.goto(url, wait_until="commit", timeout=30000)
            except Exception:
                pass

    for _ in range(40):
        if cdp_alive() and debug_port_is_helper():
            break
        time.sleep(0.5)
    asyncio.run(_run())


def login_mode() -> int:
    """打开一个可见的专用 Chrome 窗口，先清掉旧登录态，再让用户扫码登录千川一次。"""
    log("正在打开「千川登录专用窗口」…（和你平时用的 Chrome 是分开的，不会影响你原来的窗口）")
    close_helper_chrome()
    time.sleep(1)
    _launch_chrome(visible=True, url=QIANCHUAN_HOME)
    log("正在清掉专用窗口里旧的登录态，让扫码页能正常显示…")
    try:
        _clear_helper_login_cookies()
    except Exception as e:
        log(f"清理旧登录态时遇到提示：{e}（不影响，请继续在窗口里操作）")
    log("")
    log("请在弹出的窗口里用抖音 App 扫码登录千川（手机上点「确认登录」）：")
    log("  ★ 一定要用你平时能看到千川账户的那个抖音号扫码（别用没有账户权限的号）")
    log("  ★ 这是工具专用窗口，和你自己 Chrome 的登录态是分开的，需要单独扫一次")
    log("正在等待登录结果…")

    async def _wait_login() -> bool:
        from playwright.async_api import async_playwright
        aavid = load_aavid() or ""
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(CDP)
            ctx = browser.contexts[0]
            for _ in range(60):
                await asyncio.sleep(2)
                try:
                    cookies = await ctx.cookies()
                    has_session = any(
                        c.get("name") in ("sessionid", "sessionid_ss")
                        and any(k in (c.get("domain") or "") for k in ("jinritemai.com", "oceanengine.com"))
                        for c in cookies
                    )
                    pg = next((p for p in ctx.pages if "oceanengine.com" in (p.url or "") or "jinritemai.com" in (p.url or "")), None)
                    url = (pg.url or "").lower() if pg else ""
                    if has_session and "/login" not in url and "passport" not in url:
                        # 升级版账户列表页：自动点目标账户的「查看计划」，切到该账户的计划页
                        if pg and "account-manage/ecp/bidding/universe/account" in url and aavid:
                            try:
                                clicked = await pg.evaluate('''(aavid) => {
                                  const rows=[...document.querySelectorAll('tr')];
                                  const r=rows.find(x=>(x.innerText||'').includes(aavid));
                                  if(!r) return false;
                                  const btn=[...r.querySelectorAll('span,a,button')].find(e=>(e.innerText||'').trim()==='查看计划');
                                  if(!btn) return false;
                                  btn.click(); return true;
                                }''', aavid)
                                if clicked:
                                    for _ in range(10):
                                        await asyncio.sleep(1)
                                        if any(
                                            "universe/uni" in (x.url or "") or "qianchuan.jinritemai.com" in (x.url or "")
                                            for x in ctx.pages
                                        ):
                                            break
                            except Exception:
                                pass
                        return True
                except Exception:
                    continue
        return False

    try:
        ok = asyncio.run(_wait_login())
    except Exception:
        ok = False
    if ok:
        log("✅ 登录成功！现在可以关掉这个专用窗口，回到桌面双击「双击看乘方赔付.bat」就能用了。")
    else:
        log("两分钟内还没检测到登录成功：请在专用窗口里完成扫码，并在手机上点「确认登录」。")
    return 0


def open_in_user_chrome(path: Path) -> None:
    """在用户自己平时用的 Chrome 里打开报告。"""
    exe = chrome_exe()
    if exe:
        try:
            subprocess.Popen([exe, str(path)])
            return
        except Exception:
            pass
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        pass


# ------------------------------------------------------------------ 小工具

def num(text):
    if text is None:
        return None
    t = str(text).replace(",", "").replace("¥", "").strip()
    if t in ("", "-", "--", "—"):
        return None
    t = t.replace("%", "")
    try:
        return float(t)
    except ValueError:
        return None


def fmt_money(v):
    if v is None:
        return "--"
    if v < 0:
        return "-¥%s" % f"{abs(v):,.2f}"
    return "¥%s" % f"{v:,.2f}"


def fmt_int(v):
    if v is None:
        return "--"
    try:
        return str(int(round(float(v))))
    except Exception:
        return str(v)


def fmt_roi(v):
    return "%.2f" % v if v is not None else "--"


def first_num(cell):
    return num(str(cell).split("基础")[0].strip())


def short_name(name: str) -> str:
    return re.sub(r"^\d{4}-\d{1,2}-\d{1,2}-", "", name or "")


# 计划名约定（老板定的格式，2026-12-22 她当面讲解）：
#   2026-12-22秋裤儿-25%-2.32-27.5-79.9-A
#   2026-12-22-秋裤儿-25%-2.32-27.5-79.9-A（日期和代号之间可能带 -，也可能不带）
#   = 日期 · 产品代号 · 预估退货率% · 老板自己算的保本ROI · 成本 · 售价 · 该产品第几条计划(A=第1条，B=第2条)
#   容错：少数老计划漏写了保本ROI（只有 退货率%-成本-售价-序号），也要能解析。
_PLAN_NAME_RX = re.compile(
    r"^(?P<date>\d{4}-\d{1,2}-\d{1,2})\s*[-_ ]?\s*(?P<body>.+?)\s*-\s*"
    r"(?P<rate>\d+(?:\.\d+)?)%\s*-\s*"
    r"(?P<nums>(?:\d+(?:\.\d+)?\s*-\s*){1,3})"
    r"(?P<seq>[A-Za-z]+)\s*$"
)


def parse_plan_name(name: str) -> dict:
    """把计划名拆成老板约定的字段（date/code/return_rate/breakeven_roi/cost/price/seq）。
    解析不出的字段为 None；不管能不能全解析，都不会抛异常。"""
    out = {
        "date": None, "code": None, "return_rate": None,
        "breakeven_roi": None, "cost": None, "price": None, "seq": None,
    }
    n = (name or "").strip()
    m = _PLAN_NAME_RX.match(n)
    if not m:
        n2 = re.sub(r"^\d{4}-\d{1,2}-\d{1,2}\s*[-_]?\s*", "", n)
        out["code"] = (n2.split("-")[0].strip() if n2 else "") or None
        return out
    out["date"] = m.group("date")
    out["code"] = (m.group("body") or "").strip(" -_") or None
    try:
        out["return_rate"] = float(m.group("rate"))
    except Exception:
        pass
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m.group("nums") or "")]
    if len(nums) >= 3:
        out["breakeven_roi"], out["cost"], out["price"] = nums[-3], nums[-2], nums[-1]
    elif len(nums) == 2:
        out["cost"], out["price"] = nums[-2], nums[-1]
    out["seq"] = (m.group("seq") or "").upper() or None
    return out


def parse_product(name: str) -> str:
    """从计划名里解析出产品代号（同一个产品常有多条计划，按产品聚合才看得出钱亏在哪）。"""
    code = parse_plan_name(name).get("code")
    if code:
        return code
    n = (name or "").strip()
    n2 = re.sub(r"^\d{4}-\d{1,2}-\d{1,2}\s*[-_]?\s*", "", n)
    return (n2.split("-")[0].strip() if n2 else n) or "未识别"


def _g(x) -> str:
    """数字去掉多余的小数 0（25.0 -> 25，27.50 -> 27.5）。"""
    try:
        return ("%g" % float(x))
    except Exception:
        return str(x)


def meta_text(meta: dict) -> str:
    """计划名解码成一句人话（报告/AI 共用）。字段缺失就跳过。"""
    if not meta:
        return ""
    parts = []
    if meta.get("return_rate") is not None:
        parts.append(f"预估退货率 {_g(meta['return_rate'])}%")
    if meta.get("breakeven_roi") is not None:
        parts.append(f"保本ROI {_g(meta['breakeven_roi'])}")
    if meta.get("cost") is not None:
        parts.append(f"成本 {_g(meta['cost'])}")
    if meta.get("price") is not None:
        parts.append(f"售价 {_g(meta['price'])}")
    if meta.get("seq"):
        parts.append(f"该产品第 {meta['seq']} 条计划")
    return " · ".join(parts)


def esc(x) -> str:
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def edit_url(aavid: str, pid: str) -> str:
    return (
        "https://qianchuan.jinritemai.com/create-ad/overall-product"
        f"?aavid={aavid}&adId={pid}&smartBidType=0&type=edit"
    )


def list_url(aavid: str) -> str:
    return LIST_URL.format(aavid=aavid)


# ------------------------------------------------------------------ 抓取

JS_ROWS = r"""() => [...document.querySelectorAll('tr')].map(tr =>
    [...tr.querySelectorAll('th,td')].map(td => (td.innerText||'').replace(/\s+/g,' ').trim())
).filter(r => r.some(c => c))"""

JS_PLANS = r"""async (args) => {
  const { aavid, start, end } = args;
  const payload = {
    RoiAgent: true,
    UseNewChain: true,
    Params: {
      DiscardTotalNum: true,
      AdFilter: {
        AdlabScene: 1,
        MarGoal: 1,
        IsOverallRoi: 1,
        DataTimeRange: { StartTime: start, EndTime: end },
        SmartBidType: 0,
        UniPromShopFilter: { UniPromShopView: 1 }
      },
      Metrics: ['stat_cost_for_overall_roi2'],
      OrderBy: { Type: 2, Field: 'stat_cost_for_overall_roi2' },
      NeedRequestOptional: true,
      ListAdsModules: [10, 4, 20, 36, 53, 7, 8],
      SophonxDataSetKey: 'overall_roi_promotion_list_for_product',
      PageParams: { Page: 1, PageSize: 100 }
    }
  };
  try {
    const r = await fetch('/ad/api/pmc/v1/uni-promotion/ad/list-required?aavid=' + encodeURIComponent(aavid), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify(payload)
    });
    if (!r.ok) return { ok: false, error: '计划列表接口 HTTP ' + r.status };
    const j = await r.json();
    if (j.status_code !== 0) {
      return { ok: false, code: j.status_code, error: (j.message || '计划列表接口返回异常') };
    }
    const ads = ((j.data || {}).adInfos) || [];
    const details = await Promise.all(ads.map(async (a) => {
      try {
        const r2 = await fetch('/ad/api/creation/v1/ad/ad-detail-plus?adid=' + encodeURIComponent(a.id) + '&aavid=' + encodeURIComponent(aavid), { credentials: 'include' });
        if (!r2.ok) return null;
        const j2 = await r2.json();
        const d = ((j2.data || {}).adDetailInfo) || {};
        const ci = d.compensateStatusInfo || null;
        return {
          protect: (d.adCostProtectStatus !== undefined && d.adCostProtectStatus !== null) ? d.adCostProtectStatus : null,
          compStatus: ci ? ci.compensateStatus : null,
          compSuccess: ci ? !!ci.success : false,
          compReason: ci ? (ci.reason || '') : '',
          deliveryName: d.adDeliveryName || '',
          deliveryType: (d.adDeliveryType !== undefined && d.adDeliveryType !== null) ? d.adDeliveryType : null,
          goal: (d.ecpRoi2Goal !== undefined && d.ecpRoi2Goal !== null) ? d.ecpRoi2Goal : null,
          budget: d.budget || null
        };
      } catch (e) { return null; }
    }));
    return {
      ok: true,
      plans: ads.map((a, i) => {
        const d = details[i] || {};
        return {
          id: a.id,
          name: a.name || '',
          goal: (d.goal !== null && d.goal !== undefined) ? d.goal : a.ecpRoi2Goal,
          budget: d.budget || a.budget || null,
          deliveryName: d.deliveryName || a.adDeliveryName || '',
          deliveryType: (d.deliveryType !== null && d.deliveryType !== undefined) ? d.deliveryType : a.adDeliveryType,
          protect: d.protect,
          compStatus: d.compStatus,
          compSuccess: d.compSuccess,
          compReason: d.compReason || '',
          smartBidType: a.smartBidType
        };
      }),
      detail_ok: details.filter(Boolean).length,
      total: ads.length
    };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}"""

JS_EBP_PLANS = r"""async (args) => {
  const { ebpid, startTime, endTime } = args;
  try {
    const r = await fetch('/api/ebp/promotion/ecp/get_roi2_ad_list?ebpid=' + encodeURIComponent(ebpid), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
      body: JSON.stringify({
        startTime, endTime,
        cascadeMetrics: ['ad_name', 'ad_id'],
        fields: ['stat_cost_for_roi2','total_pay_order_count_for_roi2','total_pay_order_gmv_for_roi2',
                 'total_prepay_and_pay_order_roi2','total_cost_per_pay_order_for_roi2',
                 'total_pay_order_coupon_amount_for_roi2','total_pay_order_gmv_include_coupon_for_roi2'],
        orderField: 'stat_cost_for_roi2', orderType: 1,
        offset: 1, limit: 200, accountType: 80,
        filter: { pricingCategory: [2], campaign: { marketingGoal: ['1'] }, ad: {} },
        refer: 'ebp,7460465270428139529,7471055054527823910,ebp_promotion_ecp_roi2_product_ad'
      })
    });
    if (!r.ok) return { ok: false, error: '升级版计划接口 HTTP ' + r.status };
    const j = await r.json();
    if (j.code !== 0) return { ok: false, error: (j.msg || '升级版计划接口返回异常') };
    const ads = ((j.data || {}).list) || [];
    return {
      ok: true,
      plans: ads.map(a => ({
        id: a.ad_id,
        name: a.ad_name || '',
        goal: a.ecp_roi2_goal,
        budget: a.ad_budget,
        deliveryName: a.ad_status_name || '',
        advertiserId: a.advertiser_id || '',
        goodsName: a.ad_goods_first_name || '',
        metrics: a.metrics || {}
      }))
    };
  } catch (e) { return { ok: false, error: String(e) }; }
}"""

JS_HOURLY = r"""async (args) => {
  const { ids, aavid, start, end } = args;
  const conds = [
    { Field: 'advertiser_id', Operator: 7, Values: [aavid] },
    { Field: 'ad_id', Operator: 7, Values: ids },
    { Field: 'roi2_project_scene_fork', Operator: 7, Values: ['0'] },
    { Field: 'is_overall_roi', Operator: 7, Values: ['1'] }
  ];
  const body = {
    Metrics: [
      'stat_cost_for_overall_roi2',
      'total_order_settle_amount_for_roi2_1h',
      'total_order_settle_count_for_roi2_1h',
      'total_prepay_and_pay_settle_overall_roi2_1h',
      'total_order_real_settle_amount_for_roi2_1h',
      'total_refund_order_gmv_for_roi2_1h_rate',
      'total_pay_order_gmv_include_coupon_for_roi2',
      'total_pay_order_count_for_roi2',
      'shop_estimated_comission_cost',
      'total_order_settle_amount_for_roi2_7d',
      'total_order_settle_count_for_roi2_7d'
    ],
    refer: '',
    DataSetKey: 'overall_upgrade_promotion_ad_table_list_product',
    OrderBy: [{ Type: 1, Field: 'stat_time_hour' }],
    Dimensions: ['ad_id', 'stat_time_hour'],
    Filters: { ConditionRelationshipType: 1, Conditions: conds },
    StartTime: start,
    EndTime: end
  };
  try {
    const r = await fetch('/ad/api/data/v1/common/statQuery?aavid=' + aavid + '&reqFrom=compareTrend', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify(body)
    });
    const j = await r.json();
    const rows = (((j.data || {}).StatsData || {}).Rows) || [];
    const g = (m, k) => (m && m[k] && m[k].Value !== undefined && m[k].Value !== null) ? m[k].Value : 0;
    return {
      ok: r.status === 200 && j.status_code === 0,
      rows: rows.map((x) => {
        const m = x.Metrics || {};
        return {
          ad: (x.Dimensions.ad_id || {}).Value,
          hour: (x.Dimensions.stat_time_hour || {}).ValueStr,
          cost: g(m, 'stat_cost_for_overall_roi2'),
          gmv: g(m, 'total_order_settle_amount_for_roi2_1h'),
          orders: g(m, 'total_order_settle_count_for_roi2_1h'),
          roi: g(m, 'total_prepay_and_pay_settle_overall_roi2_1h'),
          real: g(m, 'total_order_real_settle_amount_for_roi2_1h'),
          refundRate: g(m, 'total_refund_order_gmv_for_roi2_1h_rate'),
          payGmv: g(m, 'total_pay_order_gmv_include_coupon_for_roi2'),
          payOrders: g(m, 'total_pay_order_count_for_roi2'),
          comm: g(m, 'shop_estimated_comission_cost'),
          gmv7: g(m, 'total_order_settle_amount_for_roi2_7d'),
          ord7: g(m, 'total_order_settle_count_for_roi2_7d')
        };
      })
    };
  } catch (e) {
    return { ok: false, rows: [], error: String(e) };
  }
}"""

JS_LOGS = r"""async (args) => {
  const { ids, aavid, start, end } = args;
  const out = {};
  let anyOk = false;
  for (const id of ids) {
    try {
      const u = '/ad/api/pmc/v1/ad/get_opt_log?objectID=' + encodeURIComponent(id)
        + '&startTime=' + encodeURIComponent(start) + '&endTime=' + encodeURIComponent(end)
        + '&currentPage=1&pageSize=100&type=1&aavid=' + encodeURIComponent(aavid);
      const r = await fetch(u, { credentials: 'include' });
      const j = await r.json();
      if (r.status === 200) anyOk = true;
      const logs = ((j.data || {}).logs) || [];
      out[id] = logs.map((x) => ({
        time: x.createTime || '',
        title: x.contentTitle || '',
        content: Array.isArray(x.contentLog) ? x.contentLog : [String(x.contentLog || '')],
        operator: x.operator || x.operatorName || ''
      }));
    } catch (e) {
      out[id] = [];
    }
  }
  return { ok: anyOk, logs: out };
}"""


def parse_plans_from_rows(rows):
    summary_cells = None
    plans = []
    for r in rows:
        if "整体消耗" in " ".join(r):
            continue
        if r and r[0].startswith("共") and len(r) >= 15:
            summary_cells = r
            continue
        if len(r) >= 23 and "ID：" in r[1]:
            m = re.search(r"^(.*?)\s*ID：(\d+)", r[1])
            name = m.group(1).strip() if m else r[1]
            pid = m.group(2) if m else ""
            setcell = r[3]
            bm = re.search(r"每日预算\s*([\d.,]+)元", setcell)
            tm = re.search(r"综合营销ROI目标\s*([\d.]+)", setcell)
            status = r[2]
            plans.append(
                {
                    "name": name,
                    "id": pid,
                    "status": status,
                    "paused": "暂停" in status,
                    "insured": "保" in status,
                    "budget": num(bm.group(1)) if bm else None,
                    "target_roi": num(tm.group(1)) if tm else None,
                    "mode": r[3].split("目标")[-1].split("元")[-1].strip() if "目标" in r[3] else "",
                    "type": r[7],
                    "spend": first_num(r[8]),
                    "roi": first_num(r[9]),
                    "net_gmv": first_num(r[10]),
                    "orders": first_num(r[11]),
                    "pay_net_gmv": first_num(r[12]),
                    "refund_1h": first_num(r[13]),
                    "settle_rate": first_num(r[14]),
                    "gross_orders": first_num(r[15]),
                    "gross_gmv": first_num(r[16]),
                    "user_pay_gmv": first_num(r[17]),
                    "gmv_7d": first_num(r[18]),
                    "cost_total": first_num(r[19]),
                    "order_cost": first_num(r[20]),
                    "commission": first_num(r[21]),
                    "gross_order_cost": first_num(r[22]),
                }
            )
    summary = {}
    total_plan_count = None
    if summary_cells:
        mt = re.search(r"(\d+)", summary_cells[0])
        total_plan_count = int(mt.group(1)) if mt else None
        summary = {
            "spend": num(summary_cells[2]),
            "roi": num(summary_cells[3]),
            "net_gmv": num(summary_cells[4]),
            "orders": num(summary_cells[5]),
            "pay_net_gmv": num(summary_cells[6]),
            "refund_1h": num(summary_cells[7]),
            "settle_rate": num(summary_cells[8]),
            "gross_orders": num(summary_cells[9]),
            "gross_gmv": num(summary_cells[10]),
            "user_pay_gmv": num(summary_cells[11]),
            "gmv_7d": num(summary_cells[12]),
            "cost_total": num(summary_cells[13]),
            "order_cost": num(summary_cells[14]),
            "commission": num(summary_cells[15]),
            "gross_order_cost": num(summary_cells[16]),
        }
    return summary, plans, total_plan_count


def build_plan_from_api(x: dict) -> dict:
    """把接口拿到的计划字段整理成和原来表格解析一致的字典。"""
    status = str(x.get("deliveryName") or "").strip()
    comp_status = x.get("compStatus")
    protect = x.get("protect")
    try:
        cs = int(comp_status) if comp_status is not None else None
    except Exception:
        cs = None
    try:
        pt = int(protect) if protect is not None else None
    except Exception:
        pt = None
    # 与页面「保」标记同口径：有保障状态信息、且保障状态不是 1（无），且保障开关不是 0（无）
    insured = (cs is not None and cs != 1) and (pt is None or pt != 0)
    if insured and "保" not in status:
        status = (status + " 保").strip()
    budget = None
    try:
        if x.get("budget") not in (None, "", "0", 0):
            budget = round(float(x.get("budget")) / 100000.0, 2)
    except Exception:
        budget = None
    goal = None
    try:
        if x.get("goal") not in (None, ""):
            goal = float(x.get("goal"))
    except Exception:
        goal = None
    return {
        "name": x.get("name") or "",
        "id": str(x.get("id") or ""),
        "status": status or "投放中",
        "paused": ("暂停" in status),
        "insured": insured,
        "budget": budget,
        "target_roi": goal,
        "mode": "",
        "type": "",
        "spend": 0.0,
        "roi": None,
        "net_gmv": 0.0,
        "orders": 0.0,
        "pay_net_gmv": 0.0,
        "refund_1h": 0.0,
        "settle_rate": 0.0,
        "gross_orders": 0.0,
        "gross_gmv": 0.0,
        "user_pay_gmv": 0.0,
        "gmv_7d": 0.0,
        "cost_total": 0.0,
        "order_cost": None,
        "commission": None,
        "gross_order_cost": None,
        "_comp_status": cs,
        "_comp_success": bool(x.get("compSuccess")),
        "_comp_reason": x.get("compReason") or "",
        "_protect": pt,
    }


def build_plan_from_ebp(x: dict) -> dict:
    """把 2026-12-23 升级版 get_roi2_ad_list 的计划字段整理成内部统一格式。"""
    p = build_plan_from_api({
        "id": x.get("id"),
        "name": x.get("name"),
        "goal": x.get("goal"),
        "deliveryName": x.get("deliveryName"),
        "budget": None,
        "protect": None,
        "compStatus": None,
    })
    m = x.get("metrics") or {}

    def _f(k: str) -> float:
        try:
            return float(m.get(k) or 0.0)
        except Exception:
            return 0.0

    try:
        p["budget"] = round(float(x.get("budget")), 2) if x.get("budget") not in (None, "") else None
    except Exception:
        p["budget"] = None
    spend = _f("stat_cost_for_roi2")
    orders = _f("total_pay_order_count_for_roi2")
    roi = _f("total_prepay_and_pay_order_roi2")
    p["spend"] = spend
    p["orders"] = orders
    p["roi"] = roi if orders > 0 else None
    p["user_pay_gmv"] = _f("total_pay_order_gmv_for_roi2")
    p["gross_gmv"] = _f("total_pay_order_gmv_include_coupon_for_roi2")
    p["gross_order_cost"] = _f("total_cost_per_pay_order_for_roi2") if orders > 0 else None
    p["order_cost"] = p["gross_order_cost"]
    p["commission"] = _f("total_pay_order_coupon_amount_for_roi2")
    p["_ebp"] = True
    p["_goods_name"] = x.get("goodsName") or ""
    p["_advertiser_id"] = x.get("advertiserId") or ""
    return p


def _agg_rows(rows: list[dict]) -> dict:
    cost = gmv = orders = real = pay_gmv = pay_orders = gmv7 = comm = 0.0
    for x in rows:
        cost += float(x.get("cost") or 0.0)
        gmv += float(x.get("gmv") or 0.0)
        orders += float(x.get("orders") or 0.0)
        real += float(x.get("real") or 0.0)
        pay_gmv += float(x.get("payGmv") or 0.0)
        pay_orders += float(x.get("payOrders") or 0.0)
        gmv7 += float(x.get("gmv7") or 0.0)
        comm += float(x.get("comm") or 0.0)
    return {
        "cost": cost,
        "gmv": gmv,
        "orders": orders,
        "real": real,
        "pay_gmv": pay_gmv,
        "pay_orders": pay_orders,
        "gmv7": gmv7,
        "comm": comm,
    }


def derive_stats(plans: list[dict], hourly_rows: list[dict]) -> dict:
    """用分时数据汇总出总览和每条计划的成交/售前售后指标（替代原表格里的汇总行）。"""
    by_ad: dict[str, list[dict]] = {}
    for r in hourly_rows:
        ad = r.get("ad")
        if ad:
            by_ad.setdefault(ad, []).append(r)

    for p in plans:
        a = _agg_rows(by_ad.get(p.get("id"), []))
        spend = round(a["cost"], 2)
        gmv = round(a["gmv"], 2)
        orders = int(round(a["orders"]))
        gross_gmv = round(a["pay_gmv"], 2)
        p["spend"] = spend
        p["cost_total"] = spend
        p["net_gmv"] = gmv
        p["orders"] = float(orders)
        p["roi"] = round(gmv / spend, 4) if spend > 0 else None
        p["pay_net_gmv"] = round(a["real"], 2)
        p["user_pay_gmv"] = round(a["real"], 2)
        p["gross_orders"] = float(int(round(a["pay_orders"])))
        p["gross_gmv"] = gross_gmv
        p["refund_1h"] = round(max(0.0, (gross_gmv - gmv) / gross_gmv * 100.0), 2) if gross_gmv > 0 else 0.0
        p["gmv_7d"] = round(a["gmv7"], 2)
        p["settle_rate"] = round(a["gmv7"] / gmv * 100.0, 2) if gmv > 0 else 0.0
        p["order_cost"] = round(spend / orders, 2) if orders > 0 else None
        p["gross_order_cost"] = p["order_cost"]
        p["commission"] = round(a["comm"], 2) if a["comm"] > 0 else None

    t = _agg_rows(hourly_rows)
    spend = round(t["cost"], 2)
    gmv = round(t["gmv"], 2)
    orders = int(round(t["orders"]))
    gross_gmv = round(t["pay_gmv"], 2)
    summary = {
        "spend": spend,
        "roi": round(gmv / spend, 4) if spend > 0 else None,
        "net_gmv": gmv,
        "orders": float(orders),
        "pay_net_gmv": round(t["real"], 2),
        "refund_1h": round(max(0.0, (gross_gmv - gmv) / gross_gmv * 100.0), 2) if gross_gmv > 0 else 0.0,
        "settle_rate": round(t["gmv7"] / gmv * 100.0, 2) if gmv > 0 else 0.0,
        "gross_orders": float(int(round(t["pay_orders"]))),
        "gross_gmv": gross_gmv,
        "user_pay_gmv": round(t["real"], 2),
        "gmv_7d": round(t["gmv7"], 2),
        "cost_total": spend,
        "order_cost": round(spend / orders, 2) if orders > 0 else None,
        "commission": round(t["comm"], 2) if t["comm"] > 0 else None,
        "gross_order_cost": round(spend / orders, 2) if orders > 0 else None,
    }
    return summary


_NAV_ERR = (
    "execution context was destroyed", "cannot find context", "frame was detached",
    "navigation", "target closed", "page closed",
)


async def _eval_retry(page, expr, arg=None, tries: int = 5, wait: float = 1.2):
    """页面 SPA 自动跳转时 evaluate 会报 Execution context was destroyed，等待后重试。"""
    last = None
    for i in range(tries):
        try:
            return await page.evaluate(expr, arg) if arg is not None else await page.evaluate(expr)
        except Exception as e:
            last = e
            msg = str(e).lower()
            if not any(k in msg for k in _NAV_ERR) or i == tries - 1:
                raise
            await asyncio.sleep(wait)
    raise last


async def _goto_lenient(page, url: str, timeout: int = 30000) -> None:
    """千川升级版 SPA 长连接多，domcontentloaded 可能迟迟不触发；commit 后靠轮询等渲染即可。"""
    try:
        await page.goto(url, wait_until="commit", timeout=timeout)
    except Exception:
        # 超时不直接判定失败：页面往往已经在渲染，后面靠 URL 稳定 + 接口轮询确认
        pass


async def _ensure_qianchuan_page(ctx, aavid: str, timeout: int = 20):
    """旧接口必须在 qianchuan.jinritemai.com 源下发；确保有千川计划页并返回它。

    12/23 升级版登录后默认落在 business.oceanengine.com，直接在该域请求
    /ad/api/pmc/v1/... 会返回 40001 未登录；打开千川计划页后同源请求即恢复。
    """
    qc = next((p for p in ctx.pages if "qianchuan.jinritemai.com/overall-prom" in (p.url or "") and aavid in (p.url or "")), None)
    if qc is not None:
        return qc
    qc = await ctx.new_page()
    try:
        await _goto_lenient(qc, LIST_URL.format(aavid=aavid))
    except Exception:
        pass
    for _ in range(timeout):
        await asyncio.sleep(1)
        if "qianchuan.jinritemai.com/overall-prom" in (qc.url or ""):
            break
    return qc


async def fetch_all(aavid: str, close_browser: bool = False) -> dict:
    from playwright.async_api import async_playwright

    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    end_str = now.strftime("%Y-%m-%d %H:%M:59")
    start_str = day + " 00:00:00"
    day0 = int(datetime(now.year, now.month, now.day).timestamp())
    day1 = day0 + 86400
    log_end = datetime.fromtimestamp(day1).strftime("%Y-%m-%d 00:00:00")

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        target_url = LIST_URL.format(aavid=aavid)
        page = next((p for p in ctx.pages if any(k in (p.url or "") for k in (
            "qianchuan.jinritemai.com", "business.oceanengine.com/ebp/account-manage/ecp/bidding/universe",
        ))), None)
        created = False
        if page is None:
            page = await ctx.new_page()
            created = True
        try:
            on_target = (
                ("overall-prom" in (page.url or "") and aavid in (page.url or ""))
                or "universe/uni" in (page.url or "")
            )
            if not on_target:
                await _goto_lenient(page, target_url)
                # 登录失效时千川会连续跳转到巨量引擎升级版/登录页，等 URL 稳定后再读，避免导航竞态
                last_url, stable = page.url, 0
                for _ in range(20):
                    await asyncio.sleep(0.5)
                    cur = page.url
                    if cur == last_url:
                        stable += 1
                        if stable >= 3:
                            break
                    else:
                        last_url, stable = cur, 0
            await asyncio.sleep(2)

            text = ""
            try:
                text = await _eval_retry(page, "() => document.body ? document.body.innerText : ''", tries=3)
            except Exception:
                pass
            login_err = (
                "千川登录态失效了，或当前专用窗口登录的账号下没有千川账户："
                "请双击桌面「千川乘方助手」里的「登录千川.bat」，"
                "用你平时能看到千川账户的那个抖音号扫码登录一次，再重新双击看赔付。"
            )
            cur_url = (page.url or "").lower()
            # oew_src=ecp_login 是从登录入口跳转的正常参数，不能当登录失效判断
            login_redirect = any(k in cur_url for k in ("/login", "passport"))
            no_account = "当前暂无账户数据" in text or "合计（0项）" in text
            if (
                login_redirect or no_account
                or "扫码登录" in text or "验证码登录" in text
                or "请登录" in text or "手机号登录" in text
            ):
                raise RuntimeError(login_err)

            # 旧接口必须在 qianchuan.jinritemai.com 源下发；落在升级版页面时自动补开千川计划页
            try:
                page = await _ensure_qianchuan_page(ctx, aavid) or page
                await asyncio.sleep(1)
            except Exception:
                pass

            # 2026-12-22 起千川乘方页面改版（计划视图表格不再渲染行），改为直接调用页面同源接口：
            # 1) 计划列表 + 单条计划详情（拿成本保障「保」状态）
            # 2) 分时数据 3) 操作日志
            api = None
            for _ in range(3):
                try:
                    api = await _eval_retry(page, JS_PLANS, {"aavid": aavid, "start": start_str, "end": end_str})
                except Exception:
                    api = None
                if api and api.get("ok") and api.get("plans"):
                    break
                await asyncio.sleep(1.5)
            summary, plans, total_count = {}, [], 0
            ebp_mode = False
            if api and api.get("ok") and api.get("plans"):
                plans = [build_plan_from_api(x) for x in (api.get("plans") or [])]
                total_count = len(plans)
            else:
                # 2026-12-23 起千川计划页迁到巨量引擎升级版，改用升级版同源接口
                m = re.search(r"ebpid=(\d+)", page.url or "")
                ebpid = m.group(1) if m else "1865134940621320"
                ebp = None
                try:
                    ebp = await _eval_retry(
                        page, JS_EBP_PLANS,
                        {"ebpid": ebpid, "startTime": str(day0), "endTime": str(day1)},
                    )
                except Exception as e:
                    ebp = {"ok": False, "error": str(e)}
                if ebp and ebp.get("ok") and ebp.get("plans"):
                    plans = [build_plan_from_ebp(x) for x in (ebp.get("plans") or [])]
                    # 只留当前 aavid 的计划
                    plans = [p for p in plans if not p.get("_advertiser_id") or str(p["_advertiser_id"]) == str(aavid)]
                    total_count = len(plans)
                    ebp_mode = True
                else:
                    # 兜底：如果页面改回旧表格样式，仍按老办法读表格
                    async def _wait_rows(seconds: int) -> int:
                        for _ in range(seconds):
                            n = await _eval_retry(page, "() => document.querySelectorAll('tr[data-row-key]').length", tries=3)
                            if n and n > 1:
                                return n
                            await asyncio.sleep(1)
                        return 0

                    n = await _wait_rows(8)
                    if n == 0:
                        try:
                            await _goto_lenient(page, LIST_URL.format(aavid=aavid))
                        except Exception:
                            pass
                        n = await _wait_rows(8)
                    await page.wait_for_timeout(800)
                    rows = await _eval_retry(page, JS_ROWS, tries=3)
                    summary, plans, total_count = parse_plans_from_rows(rows)
            if not plans:
                err = str((api or {}).get("error") or "")
                code = (api or {}).get("code")
                if "登录" in err or "403" in err or "401" in err or code in (401, 403, 10001, 10002):
                    raise RuntimeError(login_err)
                raise RuntimeError(
                    "没读到乘方计划列表" + (f"（{err}）" if err else "")
                    + "。请先确认已登录（双击「登录千川.bat」扫码一次），或过 10 秒再双击一次；如果还不行，把这个提示截图发我。"
                )

            ids = [p["id"] for p in plans if p.get("id")]
            hourly, logs = {}, {}
            if not ebp_mode:
                try:
                    hourly = await _eval_retry(
                        page, JS_HOURLY,
                        {"ids": ids, "aavid": aavid, "start": start_str, "end": end_str},
                    )
                except Exception:
                    hourly = {}
                try:
                    logs = await _eval_retry(
                        page, JS_LOGS,
                        {"ids": ids, "aavid": aavid, "start": start_str, "end": log_end},
                    )
                except Exception:
                    logs = {}
            hrows = (hourly or {}).get("rows") or []
            if (hourly or {}).get("ok") and hrows:
                # 用分时接口汇总：总览 + 每条计划的成交 / 售前售后 / 签收结算口径
                summary = derive_stats(plans, hrows)
            elif ebp_mode:
                spend = sum(float(p.get("spend") or 0) for p in plans)
                orders = sum(float(p.get("orders") or 0) for p in plans)
                gmv = sum(float(p.get("user_pay_gmv") or 0) for p in plans)
                gross_gmv = sum(float(p.get("gross_gmv") or 0) for p in plans)
                summary = {
                    "spend": round(spend, 2),
                    "roi": round(gmv / spend, 2) if spend > 0 else None,
                    "net_gmv": round(gmv, 2),
                    "orders": round(orders),
                    "order_cost": round(spend / orders, 2) if orders > 0 else None,
                    "gross_orders": round(orders),
                    "gross_gmv": round(gross_gmv, 2),
                    "refund_1h": 0.0,
                    "settle_rate": 0.0,
                    "gmv_7d": 0.0,
                    "commission": 0.0,
                }
        finally:
            if created:
                try:
                    await page.close()
                except Exception:
                    pass
            if close_browser:
                # 工具专用 Chrome 是本脚本拉起来的：优雅关闭，让登录态正常落盘。
                # 关之前再确认一次 9222 上的确实是专用实例——不是就绝不关（防止误伤你自己的 Chrome）。
                try:
                    if debug_port_is_helper():
                        sess = await browser.new_browser_cdp_session()
                        await sess.send("Browser.close")
                except Exception:
                    pass

    return {
        "fetched_at": now.isoformat(timespec="seconds"),
        "summary": summary,
        "total_plans": total_count,
        "plans": plans,
        "hourly": (hourly or {}).get("rows") or [],
        "hourly_ok": bool((hourly or {}).get("ok")),
        "logs": (logs or {}).get("logs") or {},
        "logs_ok": bool((logs or {}).get("ok")),
    }


# ------------------------------------------------------------------ 分析

ROI_CHANGE_RE = re.compile(r"ROI目标[:：]\s*([0-9.]+)\s*->\s*([0-9.]+)")
PAUSE_WORDS = ("暂停", "停投", "关闭计划")


def _safe_dt(s: str):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def build_products(comps: list, today_prefix: str = "") -> list:
    """把计划按商品聚合成一张商品表。
    同一个商品往往有多条计划，只看计划表会以为「有 16 个东西在跑」，
    按商品合起来才看得出钱到底亏在哪个商品上。"""
    buckets = {}
    for c in comps:
        pname = parse_product(c.get("name") or "")
        b = buckets.setdefault(pname, {
            "name": pname, "n": 0, "spend": 0.0, "gmv": 0.0, "orders": 0.0,
            "insured": False, "eligible": False, "est": 0.0, "budget": 0.0,
            "paused": True, "today_new": False, "roi_changes": 0,
            "target_roi": None, "threshold": None, "_max_spend": -1.0,
            "ids": [], "plans": [],
        })
        spend = float(c.get("spend") or 0)
        b["n"] += 1
        b["spend"] += spend
        b["gmv"] += float(c.get("gmv") or 0)
        b["orders"] += float(c.get("orders") or 0)
        b["insured"] = b["insured"] or bool(c.get("insured"))
        b["eligible"] = b["eligible"] or bool(c.get("eligible"))
        b["est"] += float(c.get("est") or 0)
        b["budget"] += float(c.get("budget") or 0)
        b["paused"] = b["paused"] and bool(c.get("paused"))
        b["roi_changes"] += len(c.get("roi_changes_detail") or [])
        b["ids"].append(str(c.get("id")))
        b["plans"].append(c.get("short") or "")
        if today_prefix and (c.get("name") or "").startswith(today_prefix):
            b["today_new"] = True
        # 目标 ROI / 门槛 ROI 取「消耗最大」那条计划的，避免拿冷启动计划的标准来评判
        if c.get("target_roi") is not None and spend > b["_max_spend"]:
            b["target_roi"] = c.get("target_roi")
            b["threshold"] = c.get("threshold")
            b["_max_spend"] = spend

    out = []
    for b in buckets.values():
        spend, gmv, orders = b["spend"], b["gmv"], b["orders"]
        b["roi"] = (gmv / spend) if spend > 0 else None
        if b["eligible"]:
            b["tag"] = "ok"
            b["tag_text"] = "能赔"
            b["adv"] = "已满足赔付条件，等平台核实后以赠款到账（赠款不能提现）"
        elif orders > 0:
            need = 10 - orders
            b["tag"] = "run"
            b["tag_text"] = "在冲赔付"
            b["adv"] = f"还差 {need:g} 单满 10 单；今天先别动它，尤其别改 ROI（间隔要超 1 小时）"
        elif spend > 0:
            b["tag"] = "burn"
            b["tag_text"] = "烧钱没出单"
            b["adv"] = "今天最该盯的：花的钱没换来订单，要么换素材，要么把 ROI 目标降 0.1~0.2 起量"
        elif b["today_new"]:
            b["tag"] = "new"
            b["tag_text"] = "刚建未起量"
            b["adv"] = "今天刚建的，冷启动期 0 消耗属正常，先观察 2~3 小时"
        else:
            b["tag"] = "idle"
            b["tag_text"] = "有预算没动"
            b["adv"] = "抢不到量：把 ROI 目标降 0.1~0.2，或补 2~3 条新素材"
        out.append(b)

    rank = {"ok": 0, "run": 1, "burn": 2, "idle": 3, "new": 4}
    out.sort(key=lambda b: (rank.get(b["tag"], 9), -b["spend"]))
    return out


def analyze(data: dict, aavid: str) -> dict:
    plans = data.get("plans") or []
    summary = data.get("summary") or {}
    hourly_rows = data.get("hourly") or []
    logs_all = data.get("logs") or {}
    today_prefix = datetime.now().strftime("%Y-%m-%d")

    by_ad: dict[str, list[dict]] = {}
    for r in hourly_rows:
        ad = r.get("ad")
        if ad:
            by_ad.setdefault(ad, []).append(r)

    comps: list[dict] = []
    actions: list[dict] = []
    labels: dict[str, list[str]] = {}
    zero_active: list[dict] = []
    total_est = 0.0

    for p in plans:
        pid = p.get("id") or ""
        hrs_raw = sorted(by_ad.get(pid, []), key=lambda x: x.get("hour") or "")
        raw_logs = logs_all.get(pid) or []

        # ---- 目标 ROI 改动时间线
        roi_changes = []
        for lg in raw_logs:
            for c in (lg.get("content") or []):
                m = ROI_CHANGE_RE.search(str(c))
                if m:
                    roi_changes.append(
                        {
                            "time": lg.get("time") or "",
                            "old": float(m.group(1)),
                            "new": float(m.group(2)),
                            "text": str(c),
                        }
                    )
        roi_changes.sort(key=lambda e: e["time"])
        # 每次改动都记下来：时间、旧值→新值、距上次多久、是否超过 1 小时
        roi_changes_detail = []
        _prev_dt = None
        for e in roi_changes:
            _dt = _safe_dt(e["time"])
            _gap = (_dt - _prev_dt).total_seconds() if (_dt and _prev_dt) else None
            roi_changes_detail.append(
                {
                    "time": e["time"],
                    "old": e["old"],
                    "new": e["new"],
                    "gap_h": round(_gap / 3600, 2) if _gap is not None else None,
                    "ok": _gap is None or _gap > 3600,
                }
            )
            if _dt:
                _prev_dt = _dt
        pause_logs = [
            lg
            for lg in raw_logs
            if any(any(w in str(c) for w in PAUSE_WORDS) for c in (lg.get("content") or []))
        ]

        def target_at(hour_str: str):
            if not roi_changes:
                return p.get("target_roi")
            hh = int(hour_str[11:13]) if len(hour_str) >= 13 else 0
            hhmm_end = ("%02d:00" % (hh + 1)) if hh < 23 else "24:00"
            val = roi_changes[0]["old"]
            for e in roi_changes:
                t = (e.get("time") or "")[11:16]
                if t and t < hhmm_end:
                    val = e["new"]
            return val

        # ---- 每小时明细 + 出价金额加权
        hours = []
        for h in hrs_raw:
            tg = target_at(h.get("hour") or "")
            cost = float(h.get("cost") or 0.0)
            gmv = float(h.get("gmv") or 0.0)
            orders_h = float(h.get("orders") or 0.0)
            comm = float(h.get("comm") or 0.0)
            bid = (gmv / tg - comm) if tg else None
            hours.append(
                {
                    "hour": h.get("hour") or "",
                    "cost": round(cost, 2),
                    "gmv": round(gmv, 2),
                    "orders": orders_h,
                    "target": tg,
                    "bid": bid,
                    "comm": comm,
                }
            )

        if hours:
            spend = round(sum(x["cost"] for x in hours), 2)
            gmv = round(sum(x["gmv"] for x in hours), 2)
            orders = int(round(sum(x["orders"] for x in hours)))
            bid_total = round(sum(x["bid"] for x in hours if x["bid"] is not None), 2)
        else:
            spend = round(float(p.get("spend") or 0.0), 2)
            gmv = round(float(p.get("net_gmv") or 0.0), 2)
            orders = int(round(float(p.get("orders") or 0.0)))
            tg_now = p.get("target_roi")
            bid_total = round(gmv / tg_now - (p.get("commission") or 0.0), 2) if tg_now else 0.0

        target_now = p.get("target_roi")
        actual_roi = (gmv / spend) if spend > 0 else None
        all_target = (gmv / bid_total) if (bid_total and bid_total > 0 and gmv > 0) else None
        threshold = round(all_target * 0.8, 3) if all_target else None

        ok_orders = orders >= 10
        ok_roi = (actual_roi is not None) and (threshold is not None) and (actual_roi < threshold)
        interval_ok = True
        for i in range(1, len(roi_changes)):
            t0 = _safe_dt(roi_changes[i - 1]["time"])
            t1 = _safe_dt(roi_changes[i]["time"])
            if t0 and t1 and (t1 - t0).total_seconds() <= 3600:
                interval_ok = False
        paused_now = bool(p.get("paused"))
        paused_today = paused_now or bool(pause_logs)
        insured = bool(p.get("insured"))
        eligible = insured and ok_orders and ok_roi and interval_ok and not paused_today
        est = round(max(0.0, spend - bid_total), 2) if eligible else 0.0
        est_if = round(max(0.0, spend - bid_total), 2) if (spend > 0 and bid_total > 0) else 0.0

        # ---- 满 10 单之后，要消耗多少才开始赔（按当前客单价 + 分时加权目标 ROI 推算）
        sim = {
            "orders_now": orders,
            "orders_need": max(0, 10 - orders),
            "gmv_each": None,
            "gmv_at_10": None,
            "bid_at_10": None,
            "all_target_at_10": None,
            "threshold_at_10": None,
            "spend_trigger": None,
            "base_spend": None,
            "examples": [],
            "pay_if_now": est_if,
        }
        if orders > 0 and gmv > 0 and bid_total > 0:
            gmv_each = gmv / orders
            if orders >= 10:
                gmv10, bid10 = gmv, bid_total
            else:
                gmv10 = gmv_each * 10
                # 目标 ROI、佣金占比不变时，出价金额与成交金额成正比
                bid10 = bid_total * (gmv10 / gmv)
            all10 = gmv10 / bid10 if bid10 > 0 else None
            thr10 = all10 * 0.8 if all10 else None
            trigger = gmv10 / thr10 if thr10 else None
            if trigger and trigger > 0:
                base = math.ceil(trigger)
                sim.update(
                    {
                        "gmv_each": round(gmv_each, 2),
                        "gmv_at_10": round(gmv10, 2),
                        "bid_at_10": round(bid10, 2),
                        "all_target_at_10": round(all10, 4),
                        "threshold_at_10": round(thr10, 3),
                        "spend_trigger": round(trigger, 2),
                        "base_spend": base,
                    }
                )
                for extra in (0, 20, 50, 100):
                    sp = base + extra
                    roi_e = gmv10 / sp
                    pay_e = round(max(0.0, sp - bid10), 2) if roi_e < thr10 else 0.0
                    sim["examples"].append({"spend": sp, "roi": round(roi_e, 3), "pay": pay_e})

        # ---- 没满足的条件（大白话）
        fails: list[str] = []
        if not insured:
            fails.append("状态里没有「保」，不在成本保障范围")
        if not ok_orders and (spend > 0 or insured):
            fails.append(f"订单 {orders}/10，不够 10 单")
        if insured and spend > 0 and not ok_roi:
            if gmv <= 0 or threshold is None:
                fails.append("今天还没有成交，暂时算不出 ROI 门槛")
            elif actual_roi is not None and actual_roi >= threshold:
                fails.append(
                    f"实际 ROI {actual_roi:.2f} 没有低于门槛 {threshold:.2f}"
                    f"（跑得比保本线好，所以不赔）"
                )
        if not interval_ok:
            fails.append("今天两次修改目标 ROI 间隔不足 1 小时")
        if paused_today:
            fails.append("今天暂停过（投放初期急停或频繁启停会失去保障资格）")

        # ---- 一句话结论
        if eligible:
            reason = f"可获赔 {fmt_money(est)}"
        elif not insured:
            reason = "不在保障范围"
        elif spend <= 0:
            reason = "今天没消耗"
        elif not ok_orders and not ok_roi and gmv > 0:
            reason = f"订单不够（{orders}/10），ROI 也没低过门槛"
        elif not ok_orders:
            reason = f"订单不够（{orders}/10）"
        elif not ok_roi:
            if actual_roi is not None and threshold is not None:
                reason = f"ROI 没低过门槛（{actual_roi:.2f} > {threshold:.2f}）"
            else:
                reason = "还没有成交"
        elif not interval_ok:
            reason = "改 ROI 间隔不满 1 小时"
        else:
            reason = "今天暂停过"

        comp = {
            "id": pid,
            "name": p.get("name") or "",
            "short": short_name(p.get("name") or ""),
            "plan_meta": parse_plan_name(p.get("name") or ""),
            "status": p.get("status") or "",
            "paused": paused_now,
            "insured": insured,
            "budget": p.get("budget"),
            "target_roi": target_now,
            "spend": spend,
            "gmv": gmv,
            "orders": orders,
            "actual_roi": round(actual_roi, 4) if actual_roi is not None else None,
            "bid_total": bid_total,
            "all_target": round(all_target, 4) if all_target else None,
            "threshold": threshold,
            "eligible": eligible,
            "est": est,
            "est_if": est_if,
            "missing": fails,
            "reason": reason,
            "roi_changes": roi_changes,
            "roi_changes_detail": roi_changes_detail,
            "sim": sim,
            "hours": hours,
            "raw_logs": raw_logs,
            "pause_logs": pause_logs,
            "paused_today": paused_today,
            "commission": p.get("commission"),
            "funnel": {
                "gross_orders": p.get("gross_orders"),
                "gross_gmv": p.get("gross_gmv"),
                "net_orders": orders,
                "net_gmv": gmv,
                "refund_1h": p.get("refund_1h"),
                "settle_rate": p.get("settle_rate"),
                "gmv_7d": p.get("gmv_7d"),
                "commission": p.get("commission"),
            },
            "checks": {
                "insured": insured,
                "orders_ok": ok_orders,
                "orders_now": orders,
                "orders_need": 10,
                "roi_ok": ok_roi,
                "actual_roi": round(actual_roi, 4) if actual_roi is not None else None,
                "threshold": threshold,
                "all_target": round(all_target, 4) if all_target else None,
                "interval_ok": interval_ok,
                "paused_today": paused_today,
                "paused_now": paused_now,
                "ops_ok": interval_ok and not paused_today,
                "spend_positive": spend > 0,
            },
        }
        comps.append(comp)
        if eligible:
            total_est += est

        # ---------------- 诊断标签 + 行动
        tags: list[str] = []
        prio_action = None
        eurl = edit_url(aavid, pid)
        thr_txt = f"{threshold:.2f}" if threshold is not None else "--"

        if eligible:
            tags.append("触发成本保障")
            prio_action = {
                "prio": "P0",
                "title": f"「{comp['short']}」今天已触发成本保障，先别动它",
                "why": f"订单 {orders} 单 ≥10，实际 ROI {actual_roi:.2f} 低于门槛 {threshold:.2f}，"
                       f"按公式粗估可赔 {fmt_money(est)}。这期间暂停、改 ROI、切营销方式会丢资格。",
                "how": "今天保持原样跑完，等平台核实后以赠款到账（赠款不能提现，推商品一般约 8 天回传完）。",
                "id": pid,
                "url": eurl,
            }
        elif insured and spend > 0 and not paused_now:
            if orders < 10 and spend >= 5:
                tags.append("保障中·订单还不够")
                thr_note = (
                    f"就算满 10 单，实际 ROI 也要低于门槛 {thr_txt} 才会赔。"
                    if threshold is not None
                    else "就算满 10 单，实际 ROI 还要低于「全天目标 ROI × 80%」才会赔（今天还没成交，暂时算不出具体门槛）。"
                )
                prio_action = {
                    "prio": "P1",
                    "title": f"「{comp['short']}」想拿赔付：满 10 单前别停、别改 ROI",
                    "why": f"已花 {fmt_money(spend)}，订单 {orders}/10（还差 {10 - orders} 单）；{thr_note}",
                    "how": "先观察别动它；如果花到 ¥30 还 0 单，说明转化不行，别为了凑单硬烧。"
                           "当天改 ROI 两次要隔 1 小时以上。",
                    "id": pid,
                    "url": eurl,
                }
            elif orders >= 10 and not ok_roi:
                tags.append("保障中·ROI 没低过门槛")

        if paused_now:
            tags.append("已暂停")
            if spend >= max(50.0, (summary.get("spend") or 0) * 0.3) and prio_action is None:
                other = max(0.0, (summary.get("spend") or 0) - spend)
                share = spend / (summary.get("spend") or 1) * 100
                if threshold is not None and orders >= 10:
                    pay_note = (
                        f"它今天订单 {orders}/10 已够，但实际 ROI {fmt_roi(actual_roi)} 没有低于门槛 {threshold:.2f}，"
                        "就算不停也拿不到赔付，不用为了赔付硬跑。"
                    )
                elif threshold is not None:
                    pay_note = (
                        f"它今天订单 {orders}/10 还不够，而且已经暂停，会影响保障资格，别指望这条拿赔付。"
                    )
                else:
                    pay_note = "它今天还没有成交，拿不到赔付。"
                prio_action = {
                    "prio": "P0",
                    "title": f"今天 {share:.0f}% 的消耗来自已暂停的「{comp['short']}」",
                    "why": f"这条计划今天花了 {fmt_money(spend)}、{orders} 单、实际 ROI {fmt_roi(actual_roi)}，"
                           f"但现在是暂停状态；其它投放中的计划今天合计只花了 {fmt_money(other)}。",
                    "how": f"想让它继续跑，就去计划行把左边开关打开；不打算跑就保持暂停。{pay_note}",
                    "id": pid,
                    "url": eurl,
                }

        if not paused_now and spend == 0:
            tags.append("投放中·没消耗")
            zero_active.append(comp)

        if not paused_now and spend > 0 and orders == 0:
            tags.append("有消耗·0 成交")
            if prio_action is None:
                if spend >= 20:
                    prio_action = {
                        "prio": "P1",
                        "title": f"「{comp['short']}」花了 {fmt_money(spend)} 还没出单",
                        "why": "有消耗 0 成交，离 10 单赔付门槛还很远，继续烧没有意义。",
                        "how": "在计划行「编辑」把目标 ROI 降 10% 左右或直接暂停，换素材重开；"
                               "若带「保」且刚起量，最多观察到消耗 30 元。",
                        "id": pid,
                        "url": eurl,
                    }
                elif spend < 5:
                    tags.append("刚起量")

        if (
            not paused_now
            and spend > 0
            and orders > 0
            and actual_roi is not None
            and target_now
            and actual_roi >= target_now
        ):
            tags.append("ROI 达标")
            if p.get("budget") and spend >= p["budget"] * 0.8 and prio_action is None:
                prio_action = {
                    "prio": "P2",
                    "title": f"「{comp['short']}」跑得起量，预算快用完（{fmt_money(spend)}/{fmt_money(p['budget'])}）",
                    "why": f"实际 ROI {actual_roi:.2f} 已达到目标 {target_now:.2f}。",
                    "how": "在计划行「编辑」把每日预算提高 30%~50%（或加素材继续放大），每次只改一个变量。",
                    "id": pid,
                    "url": eurl,
                }

        labels[pid] = tags
        if prio_action:
            actions.append(prio_action)

    # 0 消耗计划合并成两条（老计划 / 今天新建）
    if zero_active:
        fresh = [c for c in zero_active if (c["name"] or "").startswith(today_prefix)]
        old = [c for c in zero_active if not (c["name"] or "").startswith(today_prefix)]

        def _names(lst, k=4):
            s2 = "、".join(c["short"] for c in lst[:k])
            return s2 + (f" 等 {len(lst)} 条" if len(lst) > k else "")

        if old:
            actions.append(
                {
                    "prio": "P1",
                    "title": f"投放中的老计划有 {len(old)} 条今天 0 消耗：{_names(old)}",
                    "why": "有预算但一分钱没花，说明没抢到量。常见原因：ROI 目标偏高、素材少或不过审、模型跑不动。",
                    "how": "点右侧「打开该计划编辑页」把综合营销 ROI 目标降 0.1~0.2，或补 2~3 条新素材重开一条；"
                           "当天改 ROI 两次须间隔 1 小时以上，否则当天丢成本保障。",
                    "id": old[0]["id"],
                    "url": edit_url(aavid, old[0]["id"]),
                }
            )
        if fresh:
            actions.append(
                {
                    "prio": "P2",
                    "title": f"今天新建的 {len(fresh)} 条计划还没起量：{_names(fresh)}",
                    "why": "新建计划刚进冷启动期，暂时 0 消耗属正常。",
                    "how": "先观察 2~3 小时；到晚上还没消耗，再考虑降 ROI 目标或补素材。",
                    "id": fresh[0]["id"],
                    "url": edit_url(aavid, fresh[0]["id"]),
                }
            )

    prio_rank = {"P0": 0, "P1": 1, "P2": 2}
    actions.sort(key=lambda a: prio_rank.get(a["prio"], 9))

    eligible_n = sum(1 for c in comps if c["eligible"])
    insured_n = sum(1 for c in comps if c["insured"])
    order_ok_n = sum(1 for c in comps if c["checks"]["orders_ok"] and c["spend"] > 0)
    roi_ok_n = sum(1 for c in comps if c["checks"]["roi_ok"] and c["spend"] > 0)
    ops_bad = [c for c in comps if c["spend"] > 0 and not c["checks"]["ops_ok"]]
    ops_ok_n = sum(1 for c in comps if c["spend"] > 0 and c["checks"]["ops_ok"])

    cands = [c for c in comps if c["insured"] and c["spend"] > 0 and not c["eligible"]]
    cands.sort(key=lambda c: (1 if c["checks"]["orders_ok"] else 0, c["spend"], c["orders"]), reverse=True)
    nearest_id = cands[0]["id"] if cands else None

    return {
        "comps": comps,
        "products": build_products(comps, today_prefix),
        "actions": actions[:8],
        "labels": labels,
        "eligible_n": eligible_n,
        "insured_n": insured_n,
        "total_est": round(total_est, 2),
        "order_ok_n": order_ok_n,
        "roi_ok_n": roi_ok_n,
        "ops_ok_n": ops_ok_n,
        "ops_bad": [{"id": c["id"], "short": c["short"]} for c in ops_bad],
        "nearest_id": nearest_id,
        "hourly_ok": bool(data.get("hourly_ok")),
        "logs_ok": bool(data.get("logs_ok")),
    }


# ------------------------------------------------------------------ 报告样式

CSS = r"""
:root{
  --ink:#1f2328; --muted:#6b7280; --line:#ece8de; --bg:#f4f2ec; --card:#fffdf9;
  --green:#0f7b5a; --green-bg:#e6f4ed; --red:#c0392b; --red-bg:#fdecea;
  --amber:#a15c07; --amber-bg:#fff3df; --blue:#1f5fbf; --blue-bg:#edf3ff;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto;padding:26px 20px 70px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:14px;flex-wrap:wrap;margin-bottom:14px}
h1{font-size:24px;margin:0 0 4px;letter-spacing:.4px}
.meta{color:var(--muted);font-size:13px}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
.hero{background:var(--card);border-radius:18px;padding:22px 24px 20px;box-shadow:0 2px 6px rgba(31,35,40,.05),0 14px 36px rgba(31,35,40,.06);border-top:6px solid #9aa3ad}
.hero.good{border-top-color:var(--green)}
.hero.bad{border-top-color:#8a94a0}
.hero-q{color:var(--muted);font-size:14px}
.hero-a{font-size:38px;font-weight:800;letter-spacing:.4px;margin:2px 0 6px;line-height:1.25}
.hero.good .hero-a{color:var(--green)}
.hero.bad .hero-a{color:#27313d}
.hero-sub{font-size:15px;color:#374151;max-width:980px}
.nearest{margin-top:12px;background:#f7f5ef;border-radius:12px;padding:10px 14px;font-size:14px;border:1px solid #efebe0}
.simbox{margin-top:12px;background:linear-gradient(135deg,#fffaf0,#fff6e8);border:1px solid #f0dcb8;border-radius:12px;padding:11px 14px;font-size:13.5px;line-height:1.75;color:#4b3c26}
.simbox .simtitle{font-weight:800;color:var(--amber);margin-bottom:3px}
.simbox .big{margin-top:5px;color:#3f3427}
.simbox .big b{color:var(--red)}
.simdetail{margin:8px 0 12px;background:#fffaf0;border:1px solid #f0dcb8;border-radius:12px;padding:10px 14px}
.simdetail .calc-title{color:var(--amber)}
.simdetail ol{margin:4px 0 6px;padding-left:20px}
.simdetail li{margin:3px 0}
.roi-change{background:#fff8ec;border:1px solid #f0dcb8;border-radius:10px;padding:8px 12px;margin:8px 0;font-size:13px}
.roi-change table{min-width:420px}
.chips{margin-top:12px;display:flex;gap:8px;flex-wrap:wrap}
.chip{background:#f2f0ea;border-radius:999px;padding:3px 11px;font-size:12.5px;color:#374151;white-space:nowrap}
.chip b{font-weight:700}
.kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin-top:16px}
.kpi{background:#faf8f3;border-radius:12px;padding:10px 14px}
.kpi .k{font-size:12px;color:var(--muted)}
.kpi .v{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.panel{background:var(--card);border-radius:16px;padding:18px 20px;margin-top:16px;box-shadow:0 2px 5px rgba(31,35,40,.04),0 10px 28px rgba(31,35,40,.05)}
h2{font-size:17px;margin:0 0 4px}
.hint{color:var(--muted);font-size:12.5px;margin:0 0 10px}
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{padding:9px 8px;border-bottom:1px solid #eeeae0;text-align:left;vertical-align:middle}
th{background:#faf7f1;color:#4b5563;font-weight:600;white-space:nowrap;font-size:12.5px}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.c,th.c{text-align:center;white-space:nowrap}
.pname{font-weight:600}
.sub{color:var(--muted);font-size:12px}
.ok{color:var(--green);font-weight:700}
.bad{color:var(--red);font-weight:700}
.dim{color:#9ca3af}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.b-ok{background:var(--green-bg);color:var(--green)}
.b-bad{background:var(--red-bg);color:var(--red)}
.b-off{background:#f1efe9;color:#6b7280}
.b-warn{background:var(--amber-bg);color:var(--amber)}
tr.plan-row{cursor:pointer}
tr.plan-row:hover{background:#fbf8f1}
tr.plan-row.open{background:#f8f4ea}
tr.detail-row{display:none;background:#fbf9f4}
tr.detail-row.open{display:table-row}
tr.detail-row td{padding:14px 16px}
.calc{border-left:3px solid #d9d2c3;padding-left:14px}
.calc-title{font-weight:700;margin-bottom:6px}
ol.steps{margin:0 0 10px;padding-left:20px}
ol.steps li{margin:4px 0}
table.mini{font-size:12.5px;margin-top:6px;background:#fffdf9}
table.mini th,table.mini td{padding:5px 8px}
.act{padding:12px 14px;margin-bottom:10px;border-left:4px solid #888;border-radius:10px}
.act .prio{font-weight:800;font-size:12px;margin-right:6px}
.act-why{margin-top:3px;color:#374151}
.act-how{margin-top:3px;color:#111;font-weight:500}
.go{font-weight:600;white-space:nowrap}
.funnel{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:8px 0 12px}
.fstep{background:#faf8f2;border-radius:12px;padding:10px 14px}
.fstep .k{font-size:12px;color:var(--muted)}
.fstep .v{font-size:20px;font-weight:700;font-variant-numeric:tabular-nums}
.fstep .s{font-size:12px;color:var(--muted)}
.concl{font-size:14.5px;background:#f1f7f3;border-radius:10px;padding:10px 14px;margin:8px 0}
.concl.warn{background:#fff5e4}
details.fold{margin-top:16px;background:var(--card);border-radius:16px;padding:14px 20px;box-shadow:0 2px 5px rgba(31,35,40,.04),0 10px 28px rgba(31,35,40,.05)}
details.fold>summary{cursor:pointer;font-weight:700;font-size:16px;list-style:none}
details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary::before{content:"▸ ";color:#9ca3af}
details.fold[open]>summary::before{content:"▾ "}
details.fold[open]>summary{margin-bottom:10px}
.rule{font-size:13px;color:#4b5563;line-height:1.9}
.rule b{color:var(--ink)}
.foot{color:var(--muted);font-size:12px;margin-top:20px;text-align:center}
.warnbar{background:#fff5e4;border:1px solid #f2dcb4;color:#7a4a05;border-radius:10px;padding:8px 12px;font-size:13px;margin-bottom:10px}
@media(max-width:860px){.kpis{grid-template-columns:repeat(2,1fr)}.funnel{grid-template-columns:repeat(2,1fr)}.hero-a{font-size:30px}}
/* ===== 高端化覆盖层：暖奶油 + 金色，与工作台同套视觉 ===== */
:root{--gold:#B8893B;--gold-soft:#D9B36A;--gold-pale:#F7EFDC;--paper:#FFFDF8;
  --ink:#2E2A24;--ink2:#6B6256;--ink3:#9A8F7E;--line:#EDE2CB;
  --shadow:0 10px 34px -14px rgba(150,120,60,.22),0 2px 8px rgba(150,120,60,.08)}
html{scroll-behavior:smooth}
body{background:radial-gradient(1200px 600px at 8% -5%,#FFF9EC 0%,transparent 55%),
  radial-gradient(1000px 700px at 100% 0%,#FBF3E2 0%,transparent 50%),#FDFBF6;
  color:var(--ink)}
.layout{display:grid;grid-template-columns:232px minmax(0,1fr);gap:26px;max-width:1340px;margin:0 auto;padding:26px 22px 70px}
.sidenav{position:sticky;top:22px;align-self:start;background:linear-gradient(170deg,#FFFBF0,#FBF4E4);
  border:1px solid var(--line);border-radius:18px;padding:20px 14px;box-shadow:var(--shadow)}
.nav-brand{display:flex;align-items:center;gap:11px;padding:0 8px 16px;margin-bottom:12px;border-bottom:1px solid var(--line)}
.nav-logo{width:42px;height:42px;border-radius:12px;display:grid;place-items:center;font-size:20px;flex-shrink:0;
  background:linear-gradient(145deg,var(--gold-pale),#FFF6E3);border:1px solid var(--line)}
.nav-brand b{font-size:15px;font-family:Georgia,"Songti SC",serif;line-height:1.25;display:block}
.nav-brand span{font-size:10.5px;color:var(--ink3)}
.nav-cap{font-size:10.5px;color:var(--ink3);font-weight:700;letter-spacing:1px;padding:0 10px 8px}
.sidenav .nav-item{display:flex;align-items:center;gap:11px;padding:10px 12px;border-radius:11px;color:var(--ink2);
  font-size:13px;margin-bottom:5px;transition:.2s;cursor:pointer;user-select:none;text-decoration:none}
.sidenav .nav-item:hover{background:var(--gold-pale);color:var(--ink);text-decoration:none}
.sidenav .nav-item.on{background:linear-gradient(135deg,var(--gold),#A6792E);color:#fff;font-weight:700;
  box-shadow:0 8px 20px -8px rgba(184,137,59,.6)}
.sidenav .nav-item .num{font-family:Georgia,serif;font-size:12px;opacity:.75;width:18px;flex-shrink:0}
.side-foot{margin-top:14px;padding:12px 8px 0;border-top:1px solid var(--line);font-size:10.5px;color:var(--ink3);line-height:1.7}
.side-foot b{color:var(--green)}
.maincol{min-width:0}
.wrap{max-width:none;margin:0;padding:0}
section[id],details[id]{scroll-margin-top:20px}
header{margin-bottom:18px;padding-bottom:16px;border-bottom:1px solid var(--line)}
h1{font-family:Georgia,"Songti SC",serif;font-size:27px;letter-spacing:.3px}
.hero{border-radius:20px;padding:28px 30px 24px;border-top:6px solid var(--gold);
  box-shadow:var(--shadow);background:linear-gradient(160deg,#FFFDF8,#FFF8E9)}
.hero.good{border-top-color:var(--green)}
.hero-a{font-size:42px;font-weight:800;letter-spacing:.4px}
.hero.good .hero-a{color:var(--green)}
.hero.bad .hero-a{color:var(--ink)}
.hero-q{font-size:13px;font-weight:700;color:var(--gold);letter-spacing:1px}
.hero-sub{color:var(--ink2)}
.nearest{background:#FFFBF0;border:1px solid var(--line)}
.kpis{margin-top:20px}
.kpi{background:#FFFCF5;border:1px solid var(--line);border-radius:14px;padding:12px 15px;box-shadow:0 1px 3px rgba(150,120,60,.05)}
.kpi .k{font-size:12px;color:var(--ink3);font-weight:600}
.kpi .v{font-size:24px;color:var(--ink);font-weight:700}
.panel{border-radius:18px;padding:20px 22px;box-shadow:var(--shadow);background:var(--paper);border:1px solid var(--line)}
h2{font-family:Georgia,"Songti SC",serif;font-size:18px;display:flex;align-items:center;gap:9px}
h2::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--gold);flex-shrink:0}
th{background:#FBF7EC;color:var(--ink2)}
td,th{border-bottom-color:var(--line)}
tr.plan-row:hover{background:#FFF8E9}
tr.detail-row.open{background:#FFFBF0}
.act{border-radius:12px;background:#FFFCF5}
.fstep{background:#FFFCF5;border:1px solid var(--line)}
.concl{background:#EAF4EC;color:#1E5E3E}
.concl.warn{background:#FFF5E4;color:#8A6522}
details.fold{border-radius:16px;box-shadow:var(--shadow);background:var(--paper);border:1px solid var(--line)}
details.fold>summary{font-family:Georgia,"Songti SC",serif;font-size:15px}
.warnbar{background:#FFF5E4;border-color:#F0DCB8;color:#8A6522}
.foot{border-top:1px solid var(--line);padding-top:16px;margin-top:26px}
@media(max-width:900px){.layout{grid-template-columns:1fr}.sidenav{position:relative;top:0;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
  .nav-brand{width:100%}.nav-cap,.side-foot{display:none}.sidenav .nav-item{margin:0;padding:8px 11px}}
@media print{.sidenav{display:none}.layout{display:block}.panel,.hero,details.fold{box-shadow:none;break-inside:avoid}}

/* ---------- AI 智能诊断 ---------- */
.aicard{background:linear-gradient(135deg,#FFFBF0,#FFF7E8);border:1px solid #F0DCB8;border-radius:14px;padding:14px 16px;margin:2px 0 10px}
.aicard .ai-h{font-weight:800;color:#8A6522;font-size:15px;margin-bottom:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.aicard .ai-body{font-size:14.5px;line-height:1.85;color:#3f3427}
.aibadge{display:inline-block;font-size:11.5px;padding:1px 9px;border-radius:999px;background:#F0DCB8;color:#6b4d15;font-weight:700}
.aibadge.off{background:#ECE8DE;color:#6b7280}
.aicard.plain{background:#FFFDF7;border-color:#ece8de}
.aicard.plain .ai-h{color:#374151}
.top3{display:grid;gap:10px;margin-top:10px}
.top3 .t3{background:#fff;border:1px solid #ece8de;border-radius:12px;padding:11px 14px}
.top3 .t3 .t{font-weight:800;font-size:14.5px;color:#1f2328;margin-bottom:3px}
.top3 .t3 .w{font-size:13px;color:#4b5563}
.top3 .t3 .h{font-size:13px;color:#1E5E3E;margin-top:6px;background:#EAF4EC;border-radius:8px;padding:6px 10px}
.risks{background:#FFF5E4;border:1px solid #F0DCB8;border-radius:12px;padding:11px 15px;margin-top:10px;font-size:13.5px}
.risks .rh{font-weight:800;color:#8A6522;margin-bottom:4px}
.risks ul{margin:0;padding-left:19px}
.risks li{margin:3px 0}
.vplan{display:inline-block;font-size:12px;padding:1px 8px;border-radius:999px;background:#F2F0EA;color:#374151;margin-right:6px}
.vplan.keep{background:#EAF4EC;color:#1E5E3E}
.vplan.close{background:#FDECEA;color:#c0392b}
.vplan.watch{background:#FFF5E4;color:#8A6522}
.vplan.boost{background:#EDF3FF;color:#1f5fbf}
.askbox{background:#fff;border:1px solid #ece8de;border-radius:14px;padding:14px 16px;margin-top:14px}
.askrow{display:flex;gap:8px;flex-wrap:wrap}
.askrow input{flex:1;min-width:230px;border:1px solid #d9d3c4;border-radius:10px;padding:9px 12px;font:14px/1.4 inherit;background:#fffdf9;color:inherit}
.askrow button{border:0;border-radius:10px;padding:9px 20px;font:700 14px/1.4 inherit;background:linear-gradient(135deg,#C9A227,#A6792E);color:#fff;cursor:pointer}
.askrow button:disabled{opacity:.6;cursor:wait}
.answer{margin-top:10px;font-size:14px;line-height:1.85;white-space:pre-wrap;background:#FFFDF7;border:1px solid #f0ece0;border-radius:10px;padding:11px 13px}
.prop{border:1px solid #ece8de;border-radius:12px;padding:12px 15px;margin-top:9px;background:#fff}
.prop .pv{font-size:14px}
.prop .pv b{color:#c0392b;font-size:15px}
.prop .why{font-size:13px;color:#4b5563;margin:5px 0}
.prop .pbtns{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap;align-items:center}
.prop .pbtns button{border:1px solid #d9d3c4;background:#fffdf9;border-radius:9px;padding:6px 14px;font:600 13px/1.4 inherit;cursor:pointer;color:#374151}
.prop .pbtns button.go{background:linear-gradient(135deg,#C9A227,#A6792E);color:#fff;border-color:transparent}
.prop .pbtns button:disabled{opacity:.55;cursor:wait}
.prop .pres{margin-top:8px;font-size:13px;border-radius:9px;padding:7px 10px;display:none}
.prop .pres.ok{display:block;background:#EAF4EC;color:#1E5E3E}
.prop .pres.no{display:block;background:#FDECEA;color:#c0392b}
.aiwarn{background:#FFF5E4;border:1px solid #F0DCB8;border-radius:10px;padding:9px 12px;font-size:13px;color:#8A6522}

/* ---------- 按商品看 ---------- */
.prod-badge{display:inline-block;font-size:11.5px;padding:1px 9px;border-radius:999px;font-weight:700;white-space:nowrap}
.prod-badge.ok{background:#EAF4EC;color:#1E5E3E}
.prod-badge.run{background:#FFF5E4;color:#8A6522}
.prod-badge.burn{background:#FDECEA;color:#c0392b}
.prod-badge.idle{background:#EDF3FF;color:#1f5fbf}
.prod-badge.new{background:#F2F0EA;color:#6b7280}
.prod-name{font-weight:800;font-size:14px}
.prod-sub{font-size:12px;color:var(--muted);margin-top:1px}
.prod-advice{font-size:13px;color:#374151;line-height:1.6}
tr.prod-row.bad td{background:#FFF7F5}
tr.prod-row.warn td{background:#FFFCF4}
.prod-list{font-size:12px;color:var(--muted)}
.prod-sum{background:#faf8f3;border-radius:12px;padding:9px 13px;font-size:13.5px;margin-top:10px}
.prod-sum b{color:#c0392b}

"""

JS = r"""
document.querySelectorAll('tr.plan-row').forEach(function (tr) {
  tr.addEventListener('click', function () {
    var d = tr.nextElementSibling;
    if (!d || !d.classList.contains('detail-row')) return;
    tr.classList.toggle('open');
    d.classList.toggle('open');
  });
});
document.querySelectorAll('tr.detail-row a').forEach(function (a) {
  a.addEventListener('click', function (e) { e.stopPropagation(); });
});
/* 左侧章节导航：滚动高亮 + 点击平滑定位 */
(function(){
  var links=document.querySelectorAll('.sidenav .nav-item');
  var secs=[];
  links.forEach(function(a){secs.push(document.querySelector(a.getAttribute('href')))});
  function onScroll(){
    var y=window.scrollY+150,cur=0;
    secs.forEach(function(sec,i){if(sec&&sec.offsetTop<=y)cur=i});
    links.forEach(function(a,i){a.classList.toggle('on',i===cur)});
  }
  links.forEach(function(a){a.addEventListener('click',function(e){
    e.preventDefault();
    links.forEach(function(x){x.classList.remove('on')});
    a.classList.add('on');
    var sec=document.querySelector(a.getAttribute('href'));
    if(sec)window.scrollTo({top:sec.offsetTop-14,behavior:'smooth'});
  })});
  window.addEventListener('scroll',onScroll,{passive:true});
  onScroll();
})();

/* ---------- AI 追问 ---------- */
function askAI(){
  var q=document.getElementById('askQ');
  var btn=document.getElementById('askBtn');
  var box=document.getElementById('askA');
  if(!q||!btn||!box) return;
  var text=(q.value||'').trim();
  if(!text){ box.style.display='block'; box.className='answer'; box.textContent='先写下你的问题，例如：我今天为什么不赔？'; return; }
  if(location.protocol==='file:'){
    box.style.display='block'; box.className='answer';
    box.textContent='追问功能需要通过本地服务打开报告。请双击桌面「双击看乘方赔付.bat」重新生成（窗口保持开启），然后在 http://127.0.0.1:8777/ 里问。';
    return;
  }
  btn.disabled=true; btn.textContent='AI 思考中…';
  box.style.display='block'; box.className='answer'; box.textContent='AI 正在读你的数据…';
  fetch('/api/ask',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({question:text})})
   .then(function(r){return r.json()})
   .then(function(d){
     box.textContent = (d && d.text) ? d.text : ('AI 出错了，请稍后再试。');
   })
   .catch(function(e){
     box.textContent='请求失败：'+(e||'网络异常');
   })
   .then(function(){
     btn.disabled=false; btn.textContent='问 AI';
   });
}
(function(){
  var q=document.getElementById('askQ');
  if(!q) return;
  q.addEventListener('keydown',function(e){
    if(e.key==='Enter' && !e.shiftKey){ e.preventDefault(); askAI(); }
  });
})();

/* ---------- 执行调整（预览 → 确认 → 执行 → 回读） ---------- */
function execProp(btn,id,field,value){
  var card=btn.closest('.prop');
  if(!card) return;
  var res=card.querySelector('.pres');
  var all=card.querySelectorAll('.pbtns button');
  for(var i=0;i<all.length;i++){ all[i].disabled=true; }
  btn.textContent='执行中…';
  fetch('/api/execute',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:id,field:field,value:value,confirm:true})})
   .then(function(r){return r.json()})
   .then(function(d){
     res.className='pres '+(d && d.ok ? 'ok':'no');
     res.textContent=(d && d.msg) ? d.msg : (d && d.ok ? '已执行' : '执行失败，请到千川后台确认。');
     res.style.display='block';
     for(var i=0;i<all.length;i++){ all[i].disabled=false; }
     btn.textContent='✓ 确认执行';
   })
   .catch(function(e){
     res.className='pres no'; res.style.display='block';
     res.textContent='请求失败：'+(e||'网络异常');
     for(var i=0;i<all.length;i++){ all[i].disabled=false; }
     btn.textContent='✓ 确认执行';
   });
}

"""


# ------------------------------------------------------------------ 报告渲染

PRIO_STYLE = {"P0": ("#c0392b", "#fff5f4", "最急"), "P1": ("#a15c07", "#fff9f0", "建议"), "P2": ("#1f5fbf", "#f3f7ff", "可观察")}


def _chk(ok: bool, text_ok: str = "", text_bad: str = "") -> str:
    if ok:
        return f"<span class='ok'>✓</span>{(' ' + text_ok) if text_ok else ''}"
    return f"<span class='bad'>✗</span>{(' ' + text_bad) if text_bad else ''}"


VERDICT_WORD = {"keep": "保持", "close": "建议关停", "watch": "观察", "boost": "可加量"}


def _ai_section(ana: dict, aavid: str) -> str:
    """AI 智能诊断章节：总体结论 + 三件事 + 风险 + 逐计划判断 + 待执行方案 + 追问框。"""
    ai = ana.get("ai") or {}
    props = ana.get("ai_proposals") or []
    comps = {str(c.get("id")): c for c in (ana.get("comps") or [])}
    out = []

    if not ai.get("ok"):
        note = ai.get("error") or "AI 诊断暂不可用。"
        out.append(
            "<div class='aicard plain'><div class='ai-h'>AI 智能诊断"
            f"<span class='aibadge off'>未启用</span></div>"
            f"<div class='ai-body'>{esc(note)}<br>下方的「行动建议」仍然是程序按平台规则算出来的，照常可用。</div></div>"
        )
    else:
        out.append(
            "<div class='aicard'><div class='ai-h'>AI 总判断"
            "<span class='aibadge'>基于你今天的真实数据</span></div>"
            f"<div class='ai-body'>{esc(ai.get('overall') or '')}</div></div>"
        )

        t3 = ai.get("top3") or []
        if t3:
            cards = []
            for i, t in enumerate(t3, 1):
                cards.append(
                    "<div class='t3'><div class='t'>"
                    f"{i}. {esc(t.get('title') or '')}</div>"
                    f"<div class='w'>{esc(t.get('why') or '')}</div>"
                    f"<div class='h'>怎么做：{esc(t.get('how') or '')}</div></div>"
                )
            out.append("<div class='top3'>" + "".join(cards) + "</div>")

        risks = ai.get("risks") or []
        if risks:
            out.append(
                "<div class='risks'><div class='rh'>需要注意的风险</div><ul>"
                + "".join(f"<li>{esc(r)}</li>" for r in risks)
                + "</ul></div>"
            )

    # 逐计划判断
    plans = ai.get("plans") or []
    if plans:
        rows = []
        for p in plans:
            c = comps.get(str(p.get("id"))) or {}
            v = str(p.get("verdict") or "watch")
            rows.append(
                "<tr class='plan-row'>"
                f"<td><b>{esc(c.get('short') or c.get('name') or p.get('id'))}</b>"
                + (f"<div class='sub'>{esc(meta_text(c.get('plan_meta')))}</div>" if meta_text(c.get("plan_meta")) else "")
                + "</td>"
                f"<td><span class='vplan {esc(v)}'>{esc(VERDICT_WORD.get(v, v))}</span></td>"
                f"<td>{esc(p.get('reason') or '')}</td>"
                f"<td>{esc(p.get('action') or '')}</td>"
                f"<td>{esc(p.get('risk') or '')}</td>"
                "</tr>"
            )
        out.append(
            "<details class='fold' style='margin-top:14px'><summary>AI 逐条计划的判断"
            f"（{len(plans)} 条，点开看每条的理由）</summary>"
            "<div class='tbl-wrap'><table><thead><tr><th>计划</th><th>AI 判断</th>"
            "<th>依据</th><th>建议动作</th><th>对赔付的影响</th></tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table></div></details>"
        )

    # 待执行方案
    if props:
        cards = []
        for pr in props:
            fname = "ROI 目标" if pr.get("field") == "target_roi" else "日预算"
            cur = pr.get("current")
            try:
                curv = ("%.2f" % float(cur)) if cur is not None else "--"
            except Exception:
                curv = "--"
            try:
                valv = ("%.2f" % float(pr.get("value")))
            except Exception:
                valv = str(pr.get("value"))
            eurl = edit_url(aavid, str(pr.get("id")))
            alt = ""
            alt_opts = pr.get("alt_options") or []
            if alt_opts:
                btns = []
                for o in alt_opts:
                    try:
                        ov = float(o.get("value"))
                    except Exception:
                        continue
                    bl = o.get("label") or str(ov)
                    btns.append(
                        f"<button onclick=\"execProp(this,'{esc(str(pr.get('id')))}','target_roi',{ov})\">"
                        f"{esc(bl)}</button>")
                if btns:
                    alt = (
                        "<div class='pbtns' style='margin-top:6px'>"
                        "<span style='font-size:12.5px;color:#6b7280'>平台上还有这些档位，你自己挑：</span>"
                        + "".join(btns) + "</div>"
                    )
            cards.append(
                "<div class='prop'>"
                f"<div class='pv'><b>{esc(pr.get('name') or pr.get('id'))}</b> · {fname} "
                f"{esc(curv)} → <b>{esc(valv)}</b></div>"
                f"<div class='why'>{esc(pr.get('reason') or '')}</div>"
                "<div class='pbtns'>"
                f"<button class='go' onclick=\"execProp(this,'{esc(str(pr.get('id')))}','{esc(str(pr.get('field')))}',{valv})\">✓ 确认执行</button>"
                f"<a href='{eurl}' target='_blank' rel='noreferrer'>先打开编辑页自己看 ↗</a>"
                "</div>" + alt + "<div class='pres'></div></div>"
            )
        out.append(
            "<div class='aiwarn' style='margin-top:12px'>"
            "<b>下面是 AI 建议的调整方案，还没有执行。</b>点「确认执行」后，本工具会打开对应计划的编辑页、"
            "填好数值并点保存，然后回读确认是否真的生效。<br>"
            "注意：平台规则要求<b>相邻两次改 ROI 间隔超过 1 小时</b>，否则当天会失去成本保障；"
            "本工具会在执行前自动检查这一点，间隔不够会直接拒绝执行。"
            "执行后建议重新双击一次报告看最新数据。</div>"
            + "".join(cards)
        )

    # AI 今天不给方案时，也不让「可执行预览」这一块消失：
    # 把平台自己给的档位摆出来，老板想自己点也能点。
    if not props:
        opts_map = ana.get("ai_options") or {}
        if opts_map:
            by_id = {str(c.get("id")): c for c in (ana.get("comps") or [])}
            cand = [c for c in by_id.values()
                    if c.get("insured") and not c.get("eligible")
                    and str(c.get("id")) in opts_map]
            cand.sort(key=lambda c: (-(c.get("spend") or 0), -(c.get("orders") or 0)))
            cards = []
            for c in cand[:2]:
                pid = str(c.get("id"))
                opt = opts_map.get(pid) or {}
                ro = opt.get("roi_options") or []
                cur = opt.get("roi_current")
                if not ro or cur is None:
                    continue
                btns = []
                for o in ro:
                    try:
                        ov = float(o.get("value"))
                    except Exception:
                        continue
                    btns.append(
                        f"<button onclick=\"execProp(this,'{pid}','target_roi',{ov})\">"
                        f"{esc(o.get('label') or ov)}</button>")
                if not btns:
                    continue
                sim = c.get("sim") or {}
                extra = ""
                if sim.get("spend_trigger") is not None:
                    extra = (f"它现在 {c.get('orders')} 单，还差 {sim.get('orders_need')} 单；"
                             f"今日消耗超过 {sim.get('spend_trigger')} 元才开始赔。")
                cards.append(
                    "<div class='prop'>"
                    f"<div class='pv'><b>{esc(c.get('short') or c.get('name') or pid)}</b> · "
                    f"当前 ROI 目标 {esc(cur)}</div>"
                    f"<div class='why'>AI 判断今天没必要动它。{esc(extra)}"
                    "你要是自己想调（把 ROI 目标调低更容易把实际 ROI 压到门槛以下、更容易触发赔付，"
                    "但花的钱会明显变多），直接点下面平台自己给的档位即可——"
                    "工具只在你点下去并确认后才会动你的计划。</div>"
                    f"<div class='pbtns'>{''.join(btns)}</div>"
                    "<div class='pres'></div></div>"
                )
            if cards:
                out.append(
                    "<div class='aiwarn' style='margin-top:12px'>"
                    "<b>AI 认为今天不用改任何计划</b>（理由见上）。不过平台自己给的档位摆在这儿，"
                    "你要是有自己的判断，可以直接点。<br>"
                    "注意：平台规则要求<b>相邻两次改 ROI 间隔超过 1 小时</b>，"
                    "否则当天会失去成本保障；本工具执行前会自动检查，间隔不够会直接拒绝。"
                    "改预算则要注意平台规定<b>改动幅度不能小于 100 元</b>。</div>"
                    + "".join(cards)
                )

    ask = (
        "<div class='askbox'>"
        "<div style='font-weight:800;margin-bottom:8px'>还有想问的？直接问 AI（它看的是你今天的真实数据）</div>"
        "<div class='askrow'>"
        "<input id='askQ' placeholder='例如：我今天为什么不赔？哪个计划该关停？怎么样才能今天就拿到赔付？'>"
        "<button id='askBtn' onclick='askAI()'>问 AI</button>"
        "</div><div class='answer' id='askA'></div></div>"
    )
    return "".join(out) + ask


_ROI_CHANGE_RE = re.compile(r"综合营销ROI目标[:：]\s*([\d.]+)\s*->\s*([\d.]+)")
_VIDEO_ADD_RE = re.compile(r"增加视频ID[:：]\s*([0-9,\s]+)")
_VIDEO_DEL_RE = re.compile(r"删除视频ID[:：]\s*([0-9,\s]+)")


def _ops_stats(data: dict) -> dict:
    """从抓取数据里统计「操作强度 / 计划空转」指标，供逐日复盘对比。"""
    logs = data.get("logs") or {}
    plans = data.get("plans") or []
    s = data.get("summary") or {}
    roi_changes = []
    add_ids, del_ids = set(), set()
    new_ids = set()
    sys_fix = 0
    for pid, items in (logs.items() if isinstance(logs, dict) else []):
        for lg in (items or []):
            title = lg.get("title") or ""
            content = " || ".join(lg.get("content") or [])
            t = str(lg.get("time") or "")
            if title == "新建" and ("计划状态: 新建完成" in content or "付费方式" in content):
                new_ids.add(str(pid))
            if lg.get("operator") == "系统" or "一键修复" in content:
                sys_fix += 1
            for m in _ROI_CHANGE_RE.finditer(content):
                roi_changes.append({
                    "time": t, "pid": str(pid), "old": float(m.group(1)), "new": float(m.group(2)),
                })
            for m in _VIDEO_ADD_RE.finditer(content):
                add_ids.update(x.strip() for x in m.group(1).split(",") if x.strip().isdigit())
            for m in _VIDEO_DEL_RE.finditer(content):
                del_ids.update(x.strip() for x in m.group(1).split(",") if x.strip().isdigit())

    # 同一计划两次改 ROI 间隔不足 1 小时 → 平台成本保障可能失格
    by_pid = {}
    for rc in roi_changes:
        by_pid.setdefault(rc["pid"], []).append(rc)
    roi_risk = 0
    roi_by_plan = []
    for pid, chs in by_pid.items():
        chs.sort(key=lambda x: x["time"])
        risk = 0
        for a, b in zip(chs, chs[1:]):
            da, db = _safe_dt(a["time"]), _safe_dt(b["time"])
            if da and db and 0 <= (db - da).total_seconds() < 3600:
                risk += 1
        roi_risk += risk
        name = next((p.get("name") or pid for p in plans if str(p.get("id")) == pid), pid)
        roi_by_plan.append({
            "name": name, "n": len(chs), "first": chs[0]["old"], "last": chs[-1]["new"],
            "times": [x["time"][11:16] for x in chs], "risk": risk,
        })
    roi_by_plan.sort(key=lambda x: (-x["n"], x["name"]))

    today = str(data.get("fetched_at") or datetime.now().isoformat())[:10]
    zero_old, zero_new = [], []
    for p in plans:
        if (p.get("spend") or 0) > 0 or p.get("paused"):
            continue
        pid = str(p.get("id") or "")
        is_new = pid in new_ids or str(p.get("name") or "").startswith(today)
        (zero_new if is_new else zero_old).append(p)

    return {
        "date": today,
        "fetched_at": data.get("fetched_at") or "",
        "plan_n": len(plans),
        "insured_n": sum(1 for p in plans if p.get("insured")),
        "spend": s.get("spend") or 0,
        "orders": s.get("orders") or 0,
        "roi": s.get("roi"),
        "roi_changes": roi_changes,
        "roi_risk": roi_risk,
        "roi_by_plan": roi_by_plan,
        "video_add": len(add_ids),
        "video_del": len(del_ids),
        "new_n": len(new_ids),
        "sys_fix": sys_fix,
        "zero_old": zero_old,
        "zero_new": zero_new,
    }


def build_ops_review(data: dict, aavid: str) -> str:
    """固定复盘板块：改 ROI 次数 / 素材增删 / 0 消耗计划 的当日明细与逐日变化。"""
    cur = _ops_stats(data)
    hist = BASE / "history"
    days = []
    if hist.exists():
        for fp in sorted(hist.glob("*.json"), reverse=True)[:7]:
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
                st = _ops_stats(d)
                st["date"] = fp.stem
                days.append(st)
            except Exception:
                continue
    if days and days[0]["date"] == cur["date"]:
        days[0] = cur
    else:
        days.insert(0, cur)
    prev = days[1] if len(days) > 1 else None

    def _delta(a, b, fmt=lambda x: str(x)):
        if b is None:
            return ""
        try:
            diff = float(a) - float(b)
        except (TypeError, ValueError):
            return ""
        if abs(diff) < 0.005:
            return "<span class='dim'>持平</span>"
        cls = "b-ok" if diff > 0 else "b-bad"
        return f"<span class='{cls}'>{'+' if diff > 0 else ''}{fmt(diff)}</span>"

    day_rows = []
    for i, st in enumerate(days):
        last = days[i + 1] if i + 1 < len(days) else None
        roi_txt = ("%.2f" % st["roi"]) if st.get("roi") is not None else "--"
        chg = (
            f"消耗 {_delta(st['spend'], last['spend'], lambda x: fmt_money(x))} · "
            f"订单 {_delta(st['orders'], last['orders'], lambda x: fmt_int(x))} · "
            f"改ROI {_delta(len(st['roi_changes']), len(last['roi_changes']), lambda x: f'{int(x)}次')}"
        ) if last else "<span class='dim'>首日基线</span>"
        day_rows.append(
            "<tr>"
            f"<td class='pname'>{esc(st['date'])}{' <span class=\"badge\">本次</span>' if i == 0 else ''}</td>"
            f"<td class='dim'>{esc((st.get('fetched_at') or '')[11:16])}</td>"
            f"<td class='num'>{st['plan_n']}</td>"
            f"<td class='num'>{fmt_money(st['spend'])}</td>"
            f"<td class='num'>{fmt_int(st['orders'])}</td>"
            f"<td class='num'>{roi_txt}</td>"
            f"<td class='num'>{st['insured_n']}</td>"
            f"<td class='num'>{len(st['roi_changes'])}</td>"
            f"<td class='num'>+{st['video_add']} / -{st['video_del']}</td>"
            f"<td class='num'>{st['new_n']}</td>"
            f"<td class='num'>{len(st['zero_old']) + len(st['zero_new'])}</td>"
            f"<td style='font-size:12px'>{chg}</td>"
            "</tr>"
        )

    roi_rows = []
    for x in cur["roi_by_plan"]:
        flag = "<span class='b-bad'>间隔&lt;1h 有失格风险</span>" if x["risk"] else "<span class='dim'>正常</span>"
        roi_rows.append(
            "<tr>"
            f"<td class='pname'>{esc(short_name(x['name']))}</td>"
            f"<td class='num'>{x['n']} 次</td>"
            f"<td class='num'>{x['first']:.2f} → {x['last']:.2f}</td>"
            f"<td class='dim'>{esc('、'.join(x['times']))}</td>"
            f"<td>{flag}</td>"
            "</tr>"
        )
    if not roi_rows:
        roi_rows.append("<tr><td colspan='5' class='dim'>今天没有改过 ROI 目标。</td></tr>")

    def _zero_list(items, label):
        if not items:
            return f"<div class='dim'>{label}：无</div>"
        links = "、".join(
            f"<a href='{edit_url(aavid, str(p.get('id') or ''))}' target='_blank' rel='noreferrer'>{esc(short_name(p.get('name') or ''))}</a>"
            for p in items
        )
        return f"<div style='margin:6px 0'><b>{label}（{len(items)} 条）</b>：{links}</div>"

    heavy = len(cur["roi_changes"]) >= 10 or (cur["video_add"] + cur["video_del"]) >= 20
    risk_txt = (
        f"其中 <b>{cur['roi_risk']}</b> 次间隔不足 1 小时（有丢成本保障风险）；"
        if cur["roi_risk"] else ""
    )
    if heavy or cur["roi_risk"]:
        concl = (
            f"<div class='concl warn'><b>一句话结论：</b>今天改了 <b>{len(cur['roi_changes'])}</b> 次 ROI 目标、"
            f"增删素材 <b>+{cur['video_add']} / -{cur['video_del']}</b> 个，{risk_txt}"
            f"还有 <b>{len(cur['zero_old']) + len(cur['zero_new'])}</b> 条计划 0 消耗。"
            "操作过频会让控成本模型反复重学、系统只给试探流量；先停手 24 小时再看量。</div>"
        )
    else:
        concl = (
            f"<div class='concl'><b>一句话结论：</b>今天改了 <b>{len(cur['roi_changes'])}</b> 次 ROI 目标、"
            f"增删素材 <b>+{cur['video_add']} / -{cur['video_del']}</b> 个，0 消耗计划 <b>{len(cur['zero_old']) + len(cur['zero_new'])}</b> 条。"
            "操作节奏平稳，量起不来更可能是转化或素材本身的问题。</div>"
        )
    delta_line = ""
    if prev:
        delta_line = (
            f"<div class='hint' style='margin-top:8px'>和上一天（{esc(prev['date'])}）比："
            f"消耗 {_delta(cur['spend'], prev['spend'], lambda x: fmt_money(x))} · "
            f"订单 {_delta(cur['orders'], prev['orders'], lambda x: fmt_int(x))} · "
            f"计划 {_delta(cur['plan_n'], prev['plan_n'], lambda x: f'{int(x)}条')} · "
            f"改 ROI {_delta(len(cur['roi_changes']), len(prev['roi_changes']), lambda x: f'{int(x)}次')} · "
            f"0 消耗 {_delta(len(cur['zero_old']) + len(cur['zero_new']), len(prev['zero_old']) + len(prev['zero_new']), lambda x: f'{int(x)}条')}</div>"
        )

    return (
        "<section class='panel' id='ops'>"
        "<h2>操作复盘 · 逐日变化 <span class='aibadge'>每次抓完自动更新</span></h2>"
        "<div class='hint'>把「改 ROI 次数 / 素材增删 / 0 消耗计划」按天固定记下来（素材数是去重后的视频条数）。"
        "一天里反复下调 ROI 目标、大进大出换视频，会让控成本模型一直重新学习；"
        "而且当天两次改 ROI 间隔不足 1 小时，可能直接丢掉成本保障资格。</div>"
        "<div class='kpis'>"
        f"<div class='kpi'><div class='k'>今日改 ROI 次数</div><div class='v'>{len(cur['roi_changes'])}</div></div>"
        f"<div class='kpi'><div class='k'>素材增 / 删</div><div class='v'>+{cur['video_add']} / -{cur['video_del']}</div></div>"
        f"<div class='kpi'><div class='k'>今日新建计划</div><div class='v'>{cur['new_n']}</div></div>"
        f"<div class='kpi'><div class='k'>老计划 0 消耗</div><div class='v'>{len(cur['zero_old'])}</div></div>"
        f"<div class='kpi'><div class='k'>新计划 0 消耗</div><div class='v'>{len(cur['zero_new'])}</div></div>"
        "</div>"
        f"{concl}{delta_line}"
        "<h3 style='font-size:15px;margin:18px 0 8px'>逐日变化（最近最多 7 天）</h3>"
        "<div class='tbl-wrap'><table><thead><tr>"
        "<th>日期</th><th>抓取</th><th class='num'>计划</th><th class='num'>消耗</th><th class='num'>订单</th>"
        "<th class='num'>ROI</th><th class='num'>带保</th><th class='num'>改ROI</th><th class='num'>素材+/-</th>"
        "<th class='num'>新建</th><th class='num'>0消耗</th><th>较上日</th>"
        "</tr></thead><tbody>" + "".join(day_rows) + "</tbody></table></div>"
        "<details class='fold' style='margin-top:12px'>"
        f"<summary>今日改 ROI 明细（{len(cur['roi_by_plan'])} 条计划）与 0 消耗清单</summary>"
        "<div class='tbl-wrap'><table><thead><tr><th>计划</th><th class='num'>次数</th><th class='num'>目标变化</th>"
        "<th>改动时间</th><th>保障红线</th></tr></thead><tbody>" + "".join(roi_rows) + "</tbody></table></div>"
        "<div class='prod-sum' style='margin-top:12px'>"
        + _zero_list(cur["zero_old"], "老计划有预算但 0 消耗（没抢到量）")
        + _zero_list(cur["zero_new"], "今日新建 0 消耗（冷启动期）")
        + (f"<div class='dim'>另有系统「一键修复」自动改素材 {cur['sys_fix']} 次。</div>" if cur["sys_fix"] else "")
        + "</div></details></section>"
    )


def build_report(data: dict, ana: dict, aavid: str) -> str:
    s = data.get("summary") or {}
    comps = ana["comps"]
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    active_n = sum(1 for c in comps if not c["paused"])
    by_id = {c["id"]: c for c in comps}

    # ---------------- 结论（Hero）
    ebp_note = (
        " 注：本次未取到分时与操作日志，赔付资格请以平台页面为准；计划、消耗、订单、ROI 均为实时真实值。"
        if (not data.get("hourly_ok") and not data.get("logs_ok")) else ""
    )
    if ana["eligible_n"] > 0:
        hero_cls = "good"
        hero_title = f"今天预计能赔 {fmt_money(ana['total_est'])}"
        hero_sub = (
            f"{ana['eligible_n']} 条计划已同时满足 4 个条件（在保、订单≥10、实际 ROI 低于门槛、没违规操作）。"
            "平台核实后以赠款发放（推商品一般约 8 天回传完），赠款不能提现。"
        )
    elif ana["insured_n"] == 0:
        hero_cls = "bad"
        hero_title = "今天没有可赔付的计划"
        hero_sub = "当前没有任何计划处于成本保障范围（列表状态里没有「保」）。"
    else:
        hero_cls = "bad"
        hero_title = "今天拿不到赔付"
        hero_sub = (
            f"共 {len(comps)} 条计划，其中 {ana['insured_n']} 条带「保」在成本保障范围；"
            "但没有一条同时满足：订单 ≥10 单、实际 ROI 低于门槛（= 加权目标 ROI × 80%）、今天没有违规操作。"
        )
    hero_sub += ebp_note

    nearest_html = ""
    near = by_id.get(ana["nearest_id"]) if ana.get("nearest_id") else None
    if hero_cls == "bad" and near:
        ck = near["checks"]
        parts = []
        parts.append(f"订单 {ck['orders_now']}/10 " + ("<span class='ok'>✓</span>" if ck["orders_ok"] else "<span class='bad'>✗</span>"))
        if ck["actual_roi"] is not None and ck["threshold"] is not None:
            parts.append(
                f"实际 ROI {ck['actual_roi']:.2f}，门槛 {ck['threshold']:.2f} "
                + ("<span class='ok'>✓ 低于门槛</span>" if ck["roi_ok"] else "<span class='bad'>✗ 高于门槛</span>")
            )
        if ck["paused_today"]:
            parts.append("<span class='bad'>✗ 今天暂停过</span>")
        if not near["insured"]:
            parts.append("<span class='bad'>✗ 不在保</span>")
        if near["reason"]:
            parts.append(f"结论：<b>{esc(near['reason'])}</b>")
        extra = ""
        if ck["actual_roi"] is not None and ck["threshold"] is not None and not ck["roi_ok"]:
            extra = " 说明：平台只在「实际 ROI 低于门槛（花超了）」时才赔；这条跑得比保本线还好，不赔是正常的。"
        nearest_html = (
            f"<div class='nearest'><b>最接近的一条：</b>「{esc(near['short'])}」 · "
            + " · ".join(parts)
            + esc(extra)
            + "</div>"
        )

    def _sim_box(c):
        sm = (c.get("sim") or {}) if c else {}
        if not (c and c.get("insured") and sm.get("spend_trigger")):
            return ""
        return (
            "<div class='simbox'>"
            "<div class='simtitle'>一句话看懂：赔付怎么算</div>"
            "<div>① 带「保」 ② 当天满 10 单 ③ 实际 ROI 低于门槛 ④ 没违规操作（两次改 ROI 间隔要超过 1 小时、投放初期别急停）——四条全满足才赔。</div>"
            "<div>赔多少 = 总消耗 − 总出价金额；出价金额 = 各小时成交 ÷ 当时目标 ROI − 达人佣金。</div>"
            f"<div class='big'>按「{esc(c['short'])}」现在的客单价和目标 ROI 推算：<b>满 10 单后，消耗要超过 {fmt_money(sm['spend_trigger'])} 才开始赔</b>；"
            "之后每多花 1 元，约多赔 1 元。点下面任意一行看明细。</div>"
            "</div>"
        )

    sim_html = _sim_box(near)
    if not sim_html:
        for c in comps:
            sim_html = _sim_box(c)
            if sim_html:
                break

    chips = (
        f"<span class='chip'>带「保」 <b>{ana['insured_n']}/{len(comps)}</b> 条</span>"
        f"<span class='chip'>订单满 10 单 <b>{ana['order_ok_n']}</b> 条</span>"
        f"<span class='chip'>ROI 低过门槛 <b>{ana['roi_ok_n']}</b> 条</span>"
        f"<span class='chip'>正常无违规操作 <b>{ana['ops_ok_n']}</b> 条有消耗计划</span>"
        f"<span class='chip'>已触发赔付 <b>{ana['eligible_n']}</b> 条</span>"
    )

    warn_parts = []
    if not ana.get("hourly_ok"):
        warn_parts.append("分时数据没读到，已退回到计划列表汇总值近似计算")
    if not ana.get("logs_ok"):
        warn_parts.append("操作日志没读到，目标 ROI 改动按当前值近似（可能影响门槛）")
    warnbar = f"<div class='warnbar'>注意：{'；'.join(warn_parts)}。建议重新双击一次再试。</div>" if warn_parts else ""

    # ---------------- 每条计划赔付体检
    plan_rows = []
    sorted_comps = sorted(comps, key=lambda x: (x["spend"], x["orders"]), reverse=True)
    for c in sorted_comps:
        ck = c["checks"]
        roi_txt = "<span class='dim'>—</span>"
        if ck["actual_roi"] is not None and c["gmv"] > 0:
            if ck["threshold"] is None:
                roi_txt = f"{ck['actual_roi']:.2f}"
            elif ck["roi_ok"]:
                roi_txt = f"{ck['actual_roi']:.2f} <span class='ok'>✓</span>"
            else:
                roi_txt = f"{ck['actual_roi']:.2f} <span class='bad'>✗</span>"

        if c["eligible"]:
            verdict = f"<span class='badge b-ok'>能赔</span>"
            est_txt = f"<b class='ok'>{fmt_money(c['est'])}</b>"
        elif c["spend"] <= 0:
            verdict = "<span class='badge b-off'>今天没消耗</span><div class='sub'>暂无可赔数据</div>" if c["insured"] else "<span class='badge b-off'>不在保障范围</span>"
            est_txt = "<span class='dim'>—</span>"
        elif not c["insured"]:
            verdict = "<span class='badge b-off'>不在保障范围</span>"
            est_txt = "<span class='dim'>—</span>"
        else:
            verdict = f"<span class='badge b-bad'>不能赔</span><div class='sub'>{esc(c['reason'])}</div>"
            est_txt = "<span class='dim'>—</span>"

        sm = c.get("sim") or {}
        if c["insured"] and sm.get("spend_trigger"):
            lead = "当前已够 10 单" if c["checks"]["orders_ok"] else "满 10 单后"
            verdict += f"<div class='sub'>{lead}消耗超 {fmt_money(sm['spend_trigger'])} 才赔</div>"

        # 详情：怎么算的
        steps = []
        other = (
            "其他条件：带「保」"
            + (" <span class='ok'>✓</span>" if ck["insured"] else " <span class='bad'>✗</span>")
            + f"；订单 {ck['orders_now']}/10" + (" <span class='ok'>✓</span>" if ck["orders_ok"] else " <span class='bad'>✗</span>")
            + "；改 ROI 间隔 " + ("<span class='ok'>✓</span>" if ck["interval_ok"] else "<span class='bad'>✗ 不足 1 小时</span>")
            + "；今天暂停过 " + ("<span class='bad'>✗</span>" if ck["paused_today"] else "<span class='ok'>✓ 没有</span>")
            + "。"
        )
        if c["spend"] <= 0:
            if c["insured"]:
                steps.append("今天这条计划没有消耗，也没有成交，不产生赔付。")
            else:
                steps.append("状态里没有「保」，不在成本保障范围；今天也没有消耗。")
        elif c["gmv"] <= 0:
            steps.append(
                f"今天消耗 <b>{fmt_money(c['spend'])}</b>，还是 0 成交（0 单）→ 实际 ROI 为 0。"
            )
            steps.append(
                f"当前目标 ROI {fmt_roi(c['target_roi'])}；要有成交才能算出全天目标 ROI、门槛和赔付额，"
                "现在缺的就是成交；等有成交、订单满 10 单后，才谈得上赔付。"
            )
            steps.append(other)
        else:
            steps.append(
                f"今天消耗 <b>{fmt_money(c['spend'])}</b>，净成交 <b>{fmt_money(c['gmv'])}</b>，"
                f"订单 <b>{c['orders']} 单</b> → 实际 ROI = {fmt_money(c['gmv'])} ÷ {fmt_money(c['spend'])} = <b>{fmt_roi(ck['actual_roi'])}</b>。"
            )
            if c["roi_changes"]:
                ch = "、".join(f"{e['time'][11:16]} 从 {e['old']:g} 改到 {e['new']:g}" for e in c["roi_changes"])
                steps.append(
                    f"今天改过目标 ROI：{esc(ch)}。平台按每小时成交加权后，<b>全天目标 ROI = {fmt_roi(ck['all_target'])}</b>"
                    f"（不是页面现在显示的 {fmt_roi(c['target_roi'])}）。"
                )
            elif ck["all_target"] is not None:
                steps.append(f"今天没改过目标 ROI，<b>全天目标 ROI = {fmt_roi(ck['all_target'])}</b>。")

            if ck["threshold"] is not None and ck["actual_roi"] is not None:
                if ck["roi_ok"]:
                    steps.append(
                        f"赔付门槛 = 全天目标 ROI × 80% = {ck['all_target']:.2f} × 80% = <b>{ck['threshold']:.2f}</b>。"
                        f"实际 ROI {ck['actual_roi']:.2f} <b>低于</b> 门槛 {ck['threshold']:.2f} → <span class='ok'>满足「超成本」条件</span>。"
                    )
                else:
                    steps.append(
                        f"赔付门槛 = 全天目标 ROI × 80% = {ck['all_target']:.2f} × 80% = <b>{ck['threshold']:.2f}</b>。"
                        f"实际 ROI {ck['actual_roi']:.2f} <b>没有低于</b> 门槛 {ck['threshold']:.2f} → <span class='bad'>不满足「超成本」条件</span>（跑得比保本线好，平台不赔是正常的）。"
                    )

            if c["bid_total"]:
                steps.append(
                    f"总出价金额（平台认为按你的目标 ROI，这些成交最多该花的钱）= Σ 每小时（该小时成交 ÷ 当时目标 ROI − 达人佣金）= <b>{fmt_money(c['bid_total'])}</b>。"
                )
                if c["est"] > 0:
                    steps.append(
                        f"按公式赔付 = 消耗 − 出价金额 = {fmt_money(c['spend'])} − {fmt_money(c['bid_total'])} = <b class='ok'>{fmt_money(c['est'])}</b>。"
                    )
                else:
                    diff = c["spend"] - c["bid_total"]
                    steps.append(
                        f"按公式提前算：消耗 − 出价金额 = {fmt_money(c['spend'])} − {fmt_money(c['bid_total'])} = "
                        f"<b>{fmt_money(diff)}</b>（小于 0 按 0 算）→ 即使其他条件都满足，这条也赔不到钱。"
                    )
            steps.append(other)
        steps_html = "".join(f"<li>{t}</li>" for t in steps)

        # 满 10 单之后的赔付临界点：用当前客单价 + 分时加权目标 ROI 推算
        sim_detail_html = ""
        if c["insured"] and sm.get("spend_trigger"):
            ex_rows = ""
            for e in sm["examples"]:
                pay_txt = f"<b class='ok'>{fmt_money(e['pay'])}</b>" if e["pay"] > 0 else "0"
                ex_rows += (
                    f"<tr><td>{fmt_money(e['spend'])}</td>"
                    f"<td class='num'>{e['roi']:.2f}</td>"
                    f"<td class='num'>{pay_txt}</td></tr>"
                )
            sim_detail_html = (
                "<div class='simdetail'><div class='calc-title'>满 10 单后，要花多少才开始赔</div>"
                "<ol>"
                f"<li>现在 {sm['orders_now']} 单、净成交 {fmt_money(c['gmv'])}，平均每单约 <b>{fmt_money(sm['gmv_each'])}</b>；"
                f"按这个客单价，满 10 单时净成交约 <b>{fmt_money(sm['gmv_at_10'])}</b>。</li>"
                f"<li>按目标 ROI 分时加权，全天目标 ROI = <b>{fmt_roi(sm['all_target_at_10'])}</b>，"
                f"门槛 = {fmt_roi(sm['all_target_at_10'])} × 80% = <b>{fmt_roi(sm['threshold_at_10'])}</b>。</li>"
                f"<li>出价金额 ≈ {fmt_money(sm['gmv_at_10'])} ÷ {fmt_roi(sm['all_target_at_10'])} = <b>{fmt_money(sm['bid_at_10'])}</b>；"
                f"实际 ROI 要低于门槛，也就是<b>消耗要超过 {fmt_money(sm['spend_trigger'])}</b> 才开始赔。</li>"
                "<li>超过之后：赔付 = 消耗 − 出价金额，每多花 1 元约多赔 1 元。按当前客单价推算的几档如下：</li>"
                "</ol>"
                "<table class='mini'><thead><tr><th>满10单时消耗</th><th class='num'>实际ROI</th><th class='num'>预计赔付</th></tr></thead>"
                f"<tbody>{ex_rows}</tbody></table></div>"
            )

        # 中途改 ROI 的每一次操作，单独列清楚
        roi_detail_html = ""
        roi_detail = c.get("roi_changes_detail") or []
        if roi_detail:
            rrows = ""
            for d in roi_detail:
                gap = ("距上次 " + ("%.2f" % d["gap_h"]) + " 小时") if d["gap_h"] is not None else "当天第一次"
                ok = "<span class='ok'>✓ 合规</span>" if d["ok"] else "<span class='bad'>✗ 不足 1 小时</span>"
                rrows += (
                    f"<tr><td>{esc((d['time'] or '')[11:16])}</td>"
                    f"<td class='num'>{d['old']:g} → {d['new']:g}</td>"
                    f"<td>{gap}</td><td>{ok}</td></tr>"
                )
            d0, dn = roi_detail[0], roi_detail[-1]
            if dn["new"] < d0["old"]:
                impact = "这条是<b>改低</b>目标 ROI：门槛会降低、更难触发赔付；即使触发，出价金额变大，赔付基数也变小。"
            elif dn["new"] > d0["old"]:
                impact = "这条是<b>改高</b>目标 ROI：门槛升高、更容易触发赔付，出价金额变小，赔付基数也变大。"
            else:
                impact = "这条改回了原来的目标值，整体仍按分时加权计算。"
            roi_detail_html = (
                "<div class='roi-change'><b>今天改目标 ROI 的明细</b>"
                "（平台把每小时成交 ÷ 当时生效的目标 ROI 加权算全天目标）："
                "<table class='mini'><thead><tr><th>时间</th><th class='num'>目标 ROI</th><th>间隔</th><th>规则</th></tr></thead>"
                f"<tbody>{rrows}</tbody></table>"
                f"{impact}平台会看改动是否合理，频繁改可能被判违规。</div>"
            )

        mini = ""
        hrows = [h for h in c["hours"] if (h["cost"] or 0) > 0 or (h["gmv"] or 0) > 0]
        if hrows:
            trs = []
            for h in hrows:
                hr = (h["hour"] or "")[11:16]
                hr_roi = (h["gmv"] / h["cost"]) if h["cost"] else None
                trs.append(
                    f"<tr><td>{esc(hr)}</td><td class='num'>{fmt_money(h['cost'])}</td>"
                    f"<td class='num'>{fmt_money(h['gmv'])}</td><td class='num'>{fmt_int(h['orders'])}</td>"
                    f"<td class='num'>{fmt_roi(hr_roi)}</td><td class='num'>{('%g' % h['target']) if h['target'] else '--'}</td>"
                    f"<td class='num'>{fmt_money(h['bid']) if h['bid'] is not None else '--'}</td></tr>"
                )
            mini = (
                "<table class='mini'><thead><tr><th>小时</th><th class='num'>消耗</th><th class='num'>净成交</th>"
                "<th class='num'>订单</th><th class='num'>当小时 ROI</th><th class='num'>当时目标 ROI</th>"
                "<th class='num'>该小时出价金额</th></tr></thead><tbody>" + "".join(trs) + "</tbody></table>"
            )

        detail = (
            f"<div class='calc'><div class='calc-title'>「{esc(c['short'])}」 · 怎么算出来的</div>"
            f"<ol class='steps'>{steps_html}</ol>{sim_detail_html}{roi_detail_html}{mini}"
            f"<div class='sub' style='margin-top:8px'>计划 ID {esc(c['id'])} · 只读计算，不会改动计划 · "
            f"<a href='{edit_url(aavid, c['id'])}' target='_blank' rel='noreferrer'>打开这条计划的编辑页 ↗</a></div></div>"
        )

        if ck["ops_ok"]:
            ops_txt = "<span class='ok'>✓</span>"
        elif not ck["interval_ok"]:
            ops_txt = "<span class='bad'>✗</span> 改ROI太密"
        else:
            ops_txt = "<span class='bad'>✗</span> 暂停过"
        ord_txt = (
            _chk(ck["orders_ok"], f"{ck['orders_now']}/10", f"{ck['orders_now']}/10")
            if (c["spend"] > 0 or ck["insured"]) else "<span class='dim'>—</span>"
        )
        thr_cell = ("%.2f" % ck["threshold"]) if ck["threshold"] is not None else "<span class='dim'>—</span>"
        plan_rows.append(
            f"<tr class='plan-row'>"
            f"<td><div class='pname'>{esc(c['short'])}</div><div class='sub'>{'已暂停' if c['paused'] else '投放中'} · 日预算 {fmt_money(c['budget'])} · 目标ROI {fmt_roi(c['target_roi'])}</div>"
            + (f"<div class='sub'>{esc(meta_text(c.get('plan_meta')))}</div>" if meta_text(c.get("plan_meta")) else "")
            + "</td>"
            f"<td class='c'>{_chk(ck['insured'], '有', '无')}</td>"
            f"<td class='c'>{ord_txt}</td>"
            f"<td class='num'>{roi_txt}</td>"
            f"<td class='num'>{thr_cell}</td>"
            f"<td class='c'>{ops_txt}</td>"
            f"<td>{verdict}</td>"
            f"<td class='num'>{est_txt}</td></tr>"
            f"<tr class='detail-row'><td colspan='8'>{detail}</td></tr>"
        )
    if not plan_rows:
        plan_rows.append("<tr><td colspan='8' class='dim'>今天没有读到计划。</td></tr>")

    # ---------------- 行动建议
    action_cards = []
    for a in ana["actions"]:
        c, bg, word = PRIO_STYLE.get(a["prio"], ("#555", "#fafafa", "提示"))
        go = (
            f" <a class='go' href='{a['url']}' target='_blank' rel='noreferrer'>打开该计划编辑页 ↗</a>"
            if a.get("url") else ""
        )
        action_cards.append(
            f"<div class='act' style='border-left-color:{c};background:{bg}'>"
            f"<div><span class='prio' style='color:{c}'>{word}</span> <b>{esc(a['title'])}</b></div>"
            f"<div class='act-why'>为什么：{esc(a['why'])}</div>"
            f"<div class='act-how'>怎么做：{esc(a['how'])}{go}</div>"
            f"</div>"
        )
    if not action_cards:
        action_cards.append("<div class='dim'>今天没有需要处理的紧急项。</div>")

    # ---------------- AI 智能诊断章节
    ai_html = _ai_section(ana, aavid)

    # ---------------- 按商品看
    prods = ana.get("products") or []
    products_html = ""
    if prods:
        p_sell = sum(1 for p in prods if p["orders"] > 0)
        p_burn = [p for p in prods if p["tag"] == "burn"]
        p_burn_spend = sum(p["spend"] for p in p_burn)
        p_idle = sum(1 for p in prods if p["tag"] == "idle")
        p_run = sum(1 for p in prods if p["tag"] == "run")
        rows = []
        for p in prods:
            cls = "bad" if p["tag"] == "burn" else ("warn" if p["tag"] in ("run", "idle") else "")
            names = "、".join(p["plans"][:3]) + (f" 等 {len(p['plans'])} 条" if len(p["plans"]) > 3 else "")
            rows.append(
                f"<tr class='prod-row {cls}'>"
                f"<td><div class='prod-name'>{esc(p['name'])}</div>"
                f"<div class='prod-sub'>{esc(names)}</div></td>"
                f"<td class='num'>{p['n']}</td>"
                f"<td class='num'>{fmt_money(p['spend'])}</td>"
                f"<td class='num'>{fmt_money(p['gmv'])}</td>"
                f"<td class='num'>{fmt_int(p['orders'])}</td>"
                f"<td class='num'>{fmt_roi(p['roi'])}</td>"
                f"<td class='c'>{'是' if p['insured'] else '—'}</td>"
                f"<td class='c'><span class='prod-badge {esc(p['tag'])}'>{esc(p['tag_text'])}</span></td>"
                f"<td><div class='prod-advice'>{esc(p['adv'])}</div></td>"
                "</tr>"
            )
        products_html = (
            "<section class='panel' id='products'>"
            f"<h2>按商品看（{len(prods)} 个商品 · {p_sell} 个在出单）</h2>"
            "<div class='hint'>同一个商品常常挂好几条计划，只看计划表会以为「有 16 个东西在跑」；"
            "按商品合起来才看得出钱到底亏在哪个商品上。<br>"
            "<b>烧钱没出单</b>＝最该马上处理的；<b>在冲赔付</b>＝今天先别动它（尤其别改 ROI）。</div>"
            "<div class='kpis'>"
            f"<div class='kpi'><div class='k'>在投商品</div><div class='v'>{len(prods)}</div></div>"
            f"<div class='kpi'><div class='k'>今天出单的商品</div><div class='v'>{p_sell}</div></div>"
            f"<div class='kpi'><div class='k'>烧钱没出单</div><div class='v'>{len(p_burn)}</div></div>"
            f"<div class='kpi'><div class='k'>它们烧掉的钱</div><div class='v'>{fmt_money(p_burn_spend)}</div></div>"
            f"<div class='kpi'><div class='k'>在冲赔付的商品</div><div class='v'>{p_run}</div></div>"
            "</div>"
            "<div class='tbl-wrap'><table><thead><tr>"
            "<th>商品</th><th class='num'>计划</th><th class='num'>消耗</th><th class='num'>净成交</th>"
            "<th class='num'>订单</th><th class='num'>实际ROI</th><th class='c'>带保</th>"
            "<th>今天的状态</th><th>该怎么管</th>"
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
            + (f"<div class='prod-sum'>今天 <b>{len(p_burn)}</b> 个商品花了 <b>{fmt_money(p_burn_spend)}</b> 一单没出"
               + ("（小钱可先观察；金额大的赶紧换素材或降 ROI 目标起量）" if p_burn_spend > 0 else "")
               + f"；还有 {p_idle} 个商品有预算但一点没动。<br>"
               "「实际 ROI」是商品级口径：净成交 ÷ 消耗；同一个商品多条计划的钱已经合在一起算。</div>"
               if (p_burn or p_idle) else "")
            + "</section>"
        )

    # ---------------- 售前售后 & 签收结算
    gross_orders = s.get("gross_orders")
    gross_gmv = s.get("gross_gmv")
    net_orders = s.get("orders")
    net_gmv = s.get("net_gmv")
    refund_1h = s.get("refund_1h")
    settle_rate = s.get("settle_rate")
    gmv_7d = s.get("gmv_7d")
    commission = s.get("commission")

    loss_pct = None
    if gross_gmv and net_gmv is not None and gross_gmv > 0:
        loss_pct = max(0.0, (gross_gmv - net_gmv) / gross_gmv * 100)

    if gross_orders is None and net_gmv is None:
        as_concl = "<div class='concl warn'>今天还没有成交，售前售后暂时没有可分析的数据。</div>"
        as_cls = "warn"
    elif loss_pct is not None and loss_pct <= 0.05 and (refund_1h or 0) <= 0.05:
        as_concl = (
            "<div class='concl'><b>一句话结论：售后很干净。</b> "
            f"今天下单 {fmt_int(gross_orders)} 单、净成交 {fmt_int(net_orders)} 单，1 小时内退款 {fmt_float(refund_1h)}%，"
            f"成交 → 净成交没有流失；净成交结算率 {fmt_float(settle_rate)}%，7 日结算 {fmt_money(gmv_7d)}。"
            "没有出现“卖出又被退掉”的漏水，签收口径（7 日结算）与净成交一致。</div>"
        )
        as_cls = ""
    else:
        as_concl = (
            "<div class='concl warn'><b>一句话结论：售后有损耗。</b> "
            f"今天下单 {fmt_int(gross_orders)} 单 / {fmt_money(gross_gmv)}，净成交 {fmt_int(net_orders)} 单 / {fmt_money(net_gmv)}，"
            f"成交到净成交流失 {loss_pct:.1f}%；1 小时退款率 {fmt_float(refund_1h)}%，净成交结算率 {fmt_float(settle_rate)}%，"
            f"7 日结算 {fmt_money(gmv_7d)}。赔付看的是净成交口径，退款越多、越难达到订单门槛。</div>"
        ) if loss_pct is not None else "<div class='concl warn'>数据不完整，暂时无法判断售后损耗。</div>"
        as_cls = "warn"

    funnel_html = (
        "<div class='funnel'>"
        f"<div class='fstep'><div class='k'>① 下单（售前成交）</div><div class='v'>{fmt_int(gross_orders)} 单</div><div class='s'>{fmt_money(gross_gmv)}</div></div>"
        f"<div class='fstep'><div class='k'>② 1 小时退款后（净成交）</div><div class='v'>{fmt_int(net_orders)} 单</div><div class='s'>{fmt_money(net_gmv)} · 退款率 {fmt_float(refund_1h)}%</div></div>"
        f"<div class='fstep'><div class='k'>③ 7 日结算（签收口径）</div><div class='v'>{fmt_money(gmv_7d)}</div><div class='s'>净成交结算率 {fmt_float(settle_rate)}%</div></div>"
        f"<div class='fstep'><div class='k'>④ 预估达人佣金</div><div class='v'>{fmt_money(commission) if commission is not None else '—'}</div><div class='s'>有达人带货才会扣</div></div>"
        "</div>"
    )

    funnel_rows = []
    for c in sorted(comps, key=lambda x: (-x["spend"], -x["orders"])):
        f = c["funnel"]
        if (c["spend"] or 0) <= 0 and not (f.get("gross_orders") or 0):
            continue
        gg, ng = f.get("gross_gmv"), c["gmv"]
        loss = ""
        if gg and ng is not None and gg > 0:
            loss = f"{(gg - ng) / gg * 100:.1f}%"
        funnel_rows.append(
            f"<tr><td class='pname'>{esc(c['short'])}</td>"
            f"<td class='num'>{fmt_int(f.get('gross_orders'))}</td><td class='num'>{fmt_money(gg)}</td>"
            f"<td class='num'>{fmt_int(c['orders'])}</td><td class='num'>{fmt_money(ng)}</td>"
            f"<td class='num'>{loss or '--'}</td>"
            f"<td class='num'>{fmt_float(f.get('refund_1h'))}%</td>"
            f"<td class='num'>{fmt_float(f.get('settle_rate'))}%</td>"
            f"<td class='num'>{fmt_money(f.get('gmv_7d'))}</td>"
            f"<td class='num'>{fmt_money(f.get('commission')) if f.get('commission') is not None else '—'}</td></tr>"
        )
    if not funnel_rows:
        funnel_rows.append("<tr><td colspan='9' class='dim'>今天没有成交数据。</td></tr>")
    funnel_table = (
        "<div class='tbl-wrap'><table><thead><tr><th>计划</th><th class='num'>整体成交单</th><th class='num'>整体成交额</th>"
        "<th class='num'>净成交单</th><th class='num'>净成交额</th><th class='num'>成交→净流失</th>"
        "<th class='num'>1h退款率</th><th class='num'>净成交结算率</th><th class='num'>7日结算(签收口径)</th>"
        "<th class='num'>预估佣金</th></tr></thead><tbody>" + "".join(funnel_rows) + "</tbody></table></div>"
    )

    # ---------------- 全部计划一览
    detail_rows = []
    for c in sorted_comps:
        st = "已暂停" if c["paused"] else "投放中"
        st_cls = "b-off" if c["paused"] else "b-ok"
        insured_badge = " <span class='badge b-warn'>保</span>" if c["insured"] else ""
        tags = " ".join(f"<span class='badge b-off'>{esc(t)}</span>" for t in ana["labels"].get(c["id"], []))
        roi = c["actual_roi"]
        if roi is None:
            roi_html = "--"
        else:
            color = "var(--red)" if c["target_roi"] and roi < c["target_roi"] else "var(--green)"
            roi_html = f"<span style='color:{color};font-weight:600'>{roi:.2f}</span>"
        detail_rows.append(
            f"<tr><td><div class='pname'>{esc(c['short'])}</div><div class='sub'>ID {esc(c['id'])}</div>"
            + (f"<div class='sub'>{esc(meta_text(c.get('plan_meta')))}</div>" if meta_text(c.get("plan_meta")) else "")
            + "</td>"
            f"<td><div class='prod-name' style='font-size:13px'>{esc(parse_product(c.get('name') or ''))}</div></td>"
            f"<td><span class='badge {st_cls}'>{st}</span>{insured_badge}</td>"
            f"<td class='num'>{fmt_money(c['budget'])}</td>"
            f"<td class='num'>{fmt_roi(c['target_roi'])}</td>"
            f"<td class='num'>{fmt_money(c['spend'])}</td>"
            f"<td class='num'>{roi_html}</td>"
            f"<td class='num'>{fmt_money(c['gmv'])}</td>"
            f"<td class='num'>{fmt_int(c['orders'])}</td>"
            f"<td class='num'>{fmt_money(c.get('commission')) if c.get('commission') is not None else '--'}</td>"
            f"<td>{tags or '<span class=dim>—</span>'}</td>"
            f"<td><a class='go' href='{edit_url(aavid, c['id'])}' target='_blank' rel='noreferrer'>编辑 ↗</a></td></tr>"
        )
    all_table = (
        "<div class='tbl-wrap'><table><thead><tr><th>计划</th><th>商品</th><th>状态</th><th class='num'>日预算</th>"
        "<th class='num'>目标ROI</th><th class='num'>消耗</th><th class='num'>实际ROI</th><th class='num'>净成交</th>"
        "<th class='num'>订单</th><th class='num'>预估佣金</th><th>诊断</th><th>操作</th></tr></thead><tbody>"
        + "".join(detail_rows) + "</tbody></table></div>"
    )

    # ---------------- 操作日志
    log_entries = []
    for c in comps:
        for lg in (c["raw_logs"] or []):
            content = "；".join(str(x) for x in (lg.get("content") or []))
            t = lg.get("time") or ""
            log_entries.append(
                (
                    t,
                    f"<tr><td>{esc(c['short'])}</td><td class='num'>{esc(t[11:19])}</td>"
                    f"<td>{esc(lg.get('title') or '')}</td><td>{esc(content)}</td>"
                    f"<td class='dim'>{esc(lg.get('operator') or '')}</td></tr>",
                )
            )
    log_entries.sort(key=lambda x: x[0], reverse=True)
    log_rows = [h for _, h in log_entries]
    logs_html = (
        "<div class='tbl-wrap'><table><thead><tr><th>计划</th><th class='num'>时间</th><th>类型</th><th>内容</th><th>操作人</th></tr></thead>"
        "<tbody>" + "".join(log_rows) + "</tbody></table></div>"
        if log_rows else "<div class='dim'>今天没有任何改动记录（没改预算、没改 ROI、没暂停）。</div>"
    )

    ops_html = build_ops_review(data, aavid)

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>千川乘方 · 赔付体检 {esc(now)}</title>
<style>{CSS}</style></head><body>
<div class="layout">
<aside class="sidenav">
  <div class="nav-brand"><div class="nav-logo">📊</div><div><b>乘方赔付体检</b><span>平时只读 · AI 帮你读懂</span></div></div>
  <div class="nav-cap">报告章节</div>
  <a class="nav-item on" href="#overview"><span class="num">01</span>总览结论</a>
  <a class="nav-item" href="#aidiag"><span class="num">02</span>AI 智能诊断</a>
  <a class="nav-item" href="#products"><span class="num">03</span>按商品看</a>
  <a class="nav-item" href="#check"><span class="num">04</span>赔付体检</a>
  <a class="nav-item" href="#actions"><span class="num">05</span>行动建议</a>
  <a class="nav-item" href="#funnel"><span class="num">06</span>售前售后</a>
  <a class="nav-item" href="#ops"><span class="num">07</span>操作复盘</a>
  <a class="nav-item" href="#rules"><span class="num">08</span>规则口径</a>
  <div class="side-foot">想刷新数据？<br>再双击桌面「双击看乘方赔付.bat」<br><b>平时只读；只有你点「确认执行」才会改计划</b></div>
</aside>
<div class="maincol">


<header>
  <div>
    <h1>千川乘方 · 赔付体检</h1>
    <div class="meta">数据时间 {esc(now)} · 账户 {esc(aavid)} · 平时只读，不会动你的任何计划；只有你在报告里点「确认执行」才会改动 · 想刷新就再双击一次桌面上的「双击看乘方赔付.bat」</div>
  </div>
  <div><a href="{list_url(aavid)}" target="_blank" rel="noreferrer">打开千川乘方列表 ↗</a></div>
</header>

{warnbar}
<section class="hero {hero_cls}" id="overview">
  <div class="hero-q">今天平台会赔我钱吗？</div>
  <div class="hero-a">{esc(hero_title)}</div>
  <div class="hero-sub">{esc(hero_sub)}</div>
  {nearest_html}
  {sim_html}
  <div class="chips">{chips}</div>
  <div class="kpis">
    <div class="kpi"><div class="k">今日消耗</div><div class="v">{fmt_money(s.get('spend'))}</div></div>
    <div class="kpi"><div class="k">实际 ROI</div><div class="v">{('%.2f' % s['roi']) if s.get('roi') is not None else '--'}</div></div>
    <div class="kpi"><div class="k">净成交</div><div class="v">{fmt_money(s.get('net_gmv'))}</div></div>
    <div class="kpi"><div class="k">净成交订单</div><div class="v">{fmt_int(s.get('orders'))}</div></div>
    <div class="kpi"><div class="k">综合订单成本</div><div class="v">{fmt_money(s.get('order_cost'))}</div></div>
  </div>
</section>

<section class="panel" id="aidiag">
  <h2>AI 智能诊断 <span class="aibadge">读懂数据的助理</span></h2>
  <div class="hint">AI 只负责判断和解释——所有金额、订单数、门槛、赔付额，都是程序按平台规则算好后喂给它的，
  数字不由 AI 产生；它拿不准的地方会直接说「数据不足，无法判断」。</div>
  {ai_html}
</section>

{products_html}
<section class="panel" id="check">
  <h2>每条计划 · 能不能赔（点一行，展开看怎么算的）</h2>
  <div class="hint">表格里的 4 个条件（带「保」、订单≥10、实际 ROI 低于门槛、没违规操作）<b>全部打 ✓ 才会赔</b>，任何一条 ✗ 都不赔。<br>
  「门槛 ROI」= 全天加权目标 ROI × 80%，实际 ROI 必须低于它才算“花超了”；「没违规操作」= 两次改 ROI 间隔超过 1 小时、投放初期没急停、没有频繁启停（暂停过会有风险）。<br>
  每行的「满 10 单后消耗超 ¥X 才赔」是按当前客单价和加权目标 ROI 算的临界点：消耗超过 X 才开始赔，之后每多花 1 元约多赔 1 元。</div>
  <div class="tbl-wrap">
  <table>
    <thead><tr>
      <th>计划</th><th class="c">带「保」</th><th class="c">订单 ≥10</th>
      <th class="num">实际ROI</th><th class="num">门槛 ROI</th><th class="c">没违规操作</th><th>结论</th><th class="num">预计赔付</th>
    </tr></thead>
    <tbody>{''.join(plan_rows)}</tbody>
  </table>
  </div>
  <div class="hint" style="margin-top:10px">「预计赔付」是按平台公式做的参考估算（按小时加权近似、未扣平台剔除订单），最终以平台核实为准；赠款不能提现。</div>
</section>

<section class="panel" id="actions">
  <h2>今天建议你做什么（{len(ana['actions'])} 件事）</h2>
  <div class="hint">只给建议 + 直达编辑页；改不改、改多少由你决定。AI 建议的调整方案在上一章「AI 智能诊断」里，
  需要你自己点「确认执行」才会生效——本工具不会在你没点确认的情况下改任何计划。</div>
  {''.join(action_cards)}
</section>

<section class="panel" id="funnel">
  <h2>售前售后 &amp; 签收结算（卖出去的钱最后能不能到手）</h2>
  {funnel_html}
  {as_concl}
  <details class="fold" style="margin-top:6px;box-shadow:none;padding:10px 14px;background:#fbf9f4">
    <summary style="font-size:14px">展开每条计划的售前 / 售后 / 签收明细</summary>
    {funnel_table}
  </details>
  <div class="hint" style="margin-top:10px">
    怎么看：<b>整体成交</b>是顾客下单金额（售前）；<b>净成交</b>是扣掉 1 小时内退款后的金额，也是乘方算 ROI 的分子；
    <b>1h 退款率</b>越高说明秒退越多；<b>净成交结算率</b>是净成交里最终结算的比例；
    <b>7 日结算</b>是平台按签收后退款回传的 7 天口径，最接近真正到手的钱。抖店物流签收明细不在千川里，这里用 7 日结算当“签收口径”，不是抖店后台的物流签收表。
  </div>
</section>

{ops_html}

<details class="fold">
  <summary>全部计划一览（{len(comps)} 条：投放中 {active_n} 条 · 带「保」{ana['insured_n']} 条）</summary>
  {all_table}
</details>

<details class="fold">
  <summary>今日改动日志（改预算 / 改 ROI / 开关计划，共 {len(log_rows)} 条）</summary>
  {logs_html}
</details>

<details class="fold" id="rules">
  <summary>规则口径 &amp; 免责说明（点开看平台怎么算）</summary>
  <div class="rule">
    <b>保障周期：</b>单个自然日当日 00:00–23:59（推商品）。<br>
    <b>4 个条件：</b>① 计划带「保」在保障期内；② 当日转化订单 ≥ 10 单；③ 实际 ROI &lt; 全天目标 ROI × 80%；
    ④ 没有违规操作——推商品：相邻两次 ROI 修改的间隔要<b>超过 1 小时</b>（单次修改不直接失格）；「乘方」与「全域投放」互切、增删营销服务成本项的间隔也要 ≥ 1 小时；投放初期一有波动就急停、频繁启停会被平台判违规；一键起量等工具带来的订单不计入。<br>
    <b>全天目标 ROI</b> = 总成交 ÷ 总出价金额；<b>总出价金额</b> = Σ 各时段（该时段成交 ÷ 该时段目标 ROI − 该时段预估达人佣金）。主计划的乘方商品按这个公式算；规则里的 0.8 只用于「实际 ROI &lt; 全天目标 ROI × 80%」门槛判断，不在出价金额里重复扣。<br>
    <b>赔付金额</b> = 总实际消耗 − 总出价金额（小于 0 按 0，小于 0.01 元不发放）。<br>
    <b>其他规则：</b>用「达人带货佣金」时，全天目标 ROI 还要低于 1 ÷ 商品佣金率；如果当天同时投了「全域投放」，平台会把乘方和全域的订单、消耗、成交合并统计，本工具只读乘方页面，不包含全域。<br>
    <b>发放：</b>以赠款形式发放，不能提现、不能转让；推商品数据回传周期一般约 8 个自然日，具体以平台核实结果为准。<br>
    <b>本工具的近似：</b>按小时成交与当时生效的目标 ROI 分段加权，同一小时内改 ROI 的变化归到该小时；未扣除平台剔除的异常订单、1 分钟退款订单；只算主计划，不含素材追投、搜索抢首屏、看后搜一键投等独立任务；订单数按净成交口径近似。
  </div>
</details>

<div class="foot">数据来自本机千川「乘方 · 投放管理」页面（列表 + 分时接口 + 操作日志接口），仅供自己核对参考。规则原文见抖音电商学习中心《巨量千川「乘方」成本保障规则》。</div>
</div>
</div>
<script>{JS}</script>
</body></html>"""


def fmt_float(v, digits: int = 2) -> str:
    if v is None:
        return "--"
    try:
        return ("%." + str(digits) + "f") % float(v)
    except Exception:
        return str(v)


# ------------------------------------------------------------------ 主流程

def _pick_option_candidates(ana: dict, ai: dict, limit: int = 4) -> list:
    """挑出值得去千川后台看真实档位的计划（最多 limit 个，避免太慢）。"""
    comps = {str(c.get("id")): c for c in (ana.get("comps") or [])}
    diag = {str(p.get("id")): p for p in ((ai or {}).get("plans") or [])}
    out = []
    for pid, c in comps.items():
        d = diag.get(pid) or {}
        v = str(d.get("verdict") or "")
        ch = c.get("roi_changes_detail") or []
        roi_today = len(ch) > 0
        hit = False
        if v == "boost":
            hit = True
        elif (v in ("keep", "watch") and c.get("insured") and not c.get("eligible")
              and (c.get("orders") or 0) < 10 and not roi_today):
            hit = True
        if hit:
            out.append(pid)
    out.sort(key=lambda p: (diag.get(p) or {}).get("verdict") != "boost")
    return out[:limit]


def _start_server(aavid: str, data: dict, ana: dict, html: str):
    import threading
    for port in (8777, 8778, 8779, 8780):
        try:
            srv = ai_audit.make_server(
                aavid, data, ana, html, port=port,
                ensure_chrome=ensure_helper_chrome, close_chrome=close_helper_chrome,
            )
        except OSError:
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return port
    return None


def main() -> int:
    if "--login" in sys.argv:
        return login_mode()

    aavid = load_aavid()
    if not aavid:
        print("没有找到账户 ID（config.json 里没有 aavid），请检查工具的 config.json。")
        return 1

    log("[1/5] 正在连接工具专用浏览器（不会动你正在用的 Chrome）…")
    launched = ensure_helper_chrome()
    log("[2/5] 正在只读读取乘方计划、分时数据、操作日志（约 10~25 秒）…")
    data = asyncio.run(fetch_all(aavid, close_browser=False))

    ana = analyze(data, aavid)

    # ---------------- AI 智能诊断
    log("[3/5] 正在让 AI 读你的数据做诊断（约 40 秒，用的是免费模型）…")
    try:
        ai = ai_audit.diagnose(data, ana)
    except Exception as e:
        ai = {"ok": False, "error": f"AI 诊断出错：{type(e).__name__}: {e}"}
    ana["ai"] = ai

    # ---------------- 只读抓平台真实档位 → 生成可执行方案
    ana["ai_proposals"] = []
    if ai.get("ok"):
        cands = _pick_option_candidates(ana, ai)
        if cands:
            log(f"    正在查 {len(cands)} 条计划在千川后台的真实档位（只看不改）…")
            options = ai_audit.fetch_options_many(
                aavid, cands, ensure_chrome=ensure_helper_chrome, close_chrome=close_helper_chrome)
            for pid, opt in list(options.items()):
                if not opt or opt.get("err"):
                    options.pop(pid, None)
                    continue
                c = next((x for x in ana["comps"] if str(x.get("id")) == pid), {})
                ai_audit.attach_metrics(opt, c)
                ch = c.get("roi_changes_detail") or []
                if ch:
                    opt["last_roi_change"] = str(ch[-1].get("time") or "")
                    opt["gap_minutes"] = ai_audit.minutes_since(opt["last_roi_change"])
            if options:
                ana["ai_options"] = options
                try:
                    ana["ai_proposals"] = ai_audit.make_proposals(data, ana, options)
                except Exception as e:
                    print(f"  [AI] 生成方案失败：{e}")
    if launched:
        time.sleep(1.0)
        if cdp_alive():
            close_helper_chrome()

    log("[4/5] 正在生成体检报告…")
    html = build_report(data, ana, aavid)
    out = BASE / "乘方赔付体检_最新.html"
    out.write_text(html, encoding="utf-8")

    hist = BASE / "history"
    hist.mkdir(exist_ok=True)
    payload = {
        "fetched_at": data["fetched_at"],
        "summary": data["summary"],
        "plans": data["plans"],
        "hourly": data["hourly"],
        "logs": data["logs"],
        "hourly_ok": data["hourly_ok"],
        "logs_ok": data["logs_ok"],
        "analysis": {
            "eligible_n": ana["eligible_n"],
            "insured_n": ana["insured_n"],
            "total_est": ana["total_est"],
            "actions": ana["actions"],
            "products": ana.get("products") or [],
            "ai": ai,
            "ai_proposals": ana.get("ai_proposals") or [],
            "comps": [
                {k: v for k, v in c.items() if k not in ("hours", "raw_logs", "pause_logs")}
                for c in ana["comps"]
            ],
        },
    }
    txt = json.dumps(payload, ensure_ascii=False, indent=2)
    (BASE / "最新数据.json").write_text(txt, encoding="utf-8")
    (hist / f"{datetime.now().strftime('%Y-%m-%d')}.json").write_text(txt, encoding="utf-8")

    s = data["summary"]
    print()
    print("========== 今天的结果 ==========")
    if ana["eligible_n"] > 0:
        print(f"能赔：{ana['eligible_n']} 条计划，预计 {fmt_money(ana['total_est'])}（以平台核实为准）")
    else:
        print("今天拿不到赔付。")
        near = next((c for c in ana["comps"] if c["id"] == ana.get("nearest_id")), None)
        if near:
            print(f"最接近的是「{near['short']}」：{near['reason']}")
    print(
        f"今日消耗 {fmt_money(s.get('spend'))} | 实际ROI {('%.2f' % s['roi']) if s.get('roi') is not None else '--'} | "
        f"净成交 {fmt_money(s.get('net_gmv'))} | 订单 {fmt_int(s.get('orders'))}"
    )
    if ai.get("ok"):
        print("AI 诊断已完成（报告里有 AI 总判断、三件要紧事、逐计划判断）。")
    else:
        print(f"AI 诊断没跑起来：{ai.get('error')}（报告仍可用，走规则版建议）")

    # ---------------- 起本地服务：追问 + 执行预览
    port = _start_server(aavid, data, ana, html)
    if port:
        url = f"http://127.0.0.1:{port}/"
        print(f"报告已生成：{out}")
        print(f"正在你的 Chrome 里打开：{url}")
        print("")
        print("【请注意】追问和「确认执行」需要本窗口保持开启。")
        print("  · 在报告里可以随时问 AI、可以点「确认执行」自动改计划")
        print("  · 用完直接关掉这个黑色窗口即可（服务随之停止）")
        print("  · 报告文件也已保存到桌面，双击也能看（但那样不能追问）")
        if "--no-open" not in sys.argv:
            open_in_user_chrome(url)
        if "--serve" in sys.argv:
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        else:
            try:
                input("按回车键结束（服务会一起停止）：")
            except EOFError:
                pass
        return 0

    print(f"报告已生成：{out}")
    if "--no-open" not in sys.argv:
        print("正在你的 Chrome 里打开报告…")
        open_in_user_chrome(out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print()
        print("读取失败：" + str(exc))
        sys.exit(1)
