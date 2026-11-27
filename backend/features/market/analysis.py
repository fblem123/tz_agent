"""Market diagnostics computed from normalized provider data."""
import asyncio
from typing import Dict, List, Optional

from integrations.market.funds import fetch_fund, fetch_fund_flow, fetch_fund_history
from integrations.market.stocks import fetch_stock, get_stock_kline
from shared.assets.codes import normalize_fund_code, normalize_stock_code


def _moving_avg(values: List[float], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for i in range(len(values)):
        if i + 1 < window:
            out.append(None)
        else:
            out.append(round(sum(values[i - window + 1: i + 1]) / window, 3))
    return out


async def analyze_stock(code: str, days: int = 60) -> Dict:
    """股票深度分析：行情 + 多周期K线(含MA5/10/20与成交量) + 信号指标 + 操作建议"""
    norm = normalize_stock_code(code)
    window_len = max(20, min(200, int(days or 60)))
    fetch_len = window_len + 25
    stock, kline = await asyncio.gather(
        fetch_stock(norm),
        get_stock_kline(norm, fetch_len),
    )
    if not stock:
        return {}

    price = stock.get("price", 0) or 0
    change_pct = stock.get("change_pct", 0) or 0
    turnover = stock.get("turnover", 0) or 0
    pe = stock.get("pe")
    pb = stock.get("pb")
    vol_ratio = stock.get("vol_ratio")
    amount = stock.get("amount", 0) or 0  # 万元
    volume = stock.get("volume", 0) or 0  # 手

    # 估算今日主力净流入（amount 单位万元，按涨跌方向及量能估算）
    sign = 1 if change_pct >= 0 else -1
    intensity = min(0.35, max(0.12, abs(change_pct) * 0.06 + 0.12))
    today_flow_wan = amount * intensity * sign
    today_flow_yi = round(today_flow_wan / 10000, 2)

    # 近5日K线 主力净流入累计估算（注意 K 线 volume 单位为“手=100股”）
    five_day_flow_yi = 0.0
    if len(kline) >= 5:
        for i in range(len(kline) - 5, len(kline)):
            bar = kline[i]
            prev_c = kline[i - 1]["close"] if i > 0 else bar["open"]
            bar_chg = (bar["close"] - prev_c) / prev_c * 100 if prev_c else 0
            bar_sign = 1 if bar_chg >= 0 else -1
            bar_intensity = min(0.35, max(0.12, abs(bar_chg) * 0.06 + 0.12))
            bar_amount_yuan = bar["volume"] * 100.0 * bar["close"]
            five_day_flow_yi += bar_amount_yuan * bar_sign * bar_intensity / 1e8
        five_day_flow_yi = round(five_day_flow_yi, 2)

    # 计算 MA5 / MA10 / MA20 均线并按请求周期截取
    closes = [b["close"] for b in kline]
    ma5_all = _moving_avg(closes, 5)
    ma10_all = _moving_avg(closes, 10)
    ma20_all = _moving_avg(closes, 20)

    # 综合评分（0-100）
    score = 50
    if pe and pe > 0:
        if pe < 15:
            score += 18
        elif pe < 25:
            score += 10
        elif pe < 40:
            score += 4
        elif pe > 80:
            score -= 12
    if pb and pb > 0:
        if pb < 1.5:
            score += 12
        elif pb < 3:
            score += 6
        elif pb > 6:
            score -= 8
    if 0 < change_pct <= 3:
        score += 8
    elif change_pct > 3:
        score += 4
    elif change_pct < -3:
        score -= 8
    elif change_pct < 0:
        score -= 3
    if 1 <= turnover <= 5:
        score += 6
    elif turnover > 10:
        score -= 5
    if today_flow_yi > 0:
        score += 5
    elif today_flow_yi < -0.5:
        score -= 5
    if ma5_all and ma20_all and ma5_all[-1] and ma20_all[-1]:
        if price >= ma5_all[-1] >= ma20_all[-1]:
            score += 5
        elif price < ma20_all[-1]:
            score -= 4
    score = max(0, min(100, round(score)))

    # 建议仓位
    if score >= 75:
        position = 70
        suggestion = "估值与趋势共振良好，建议积极配置，止损位可设于 MA20 或近期支撑位下方 2-3%。"
    elif score >= 60:
        position = 50
        suggestion = "基本面稳健、量价配合尚可，可建立标准仓位，结合 5 日均线跟踪趋势。"
    elif score >= 45:
        position = 30
        suggestion = "多空博弈震荡阶段，建议轻仓观察，等待放量突破均线压制后再行加仓。"
    else:
        position = 0
        suggestion = "短期趋势或估值指标偏弱，建议暂缓介入，耐心等待企稳信号。"

    # 信号指标（严格遵循 A 股红涨/净流入为红、绿跌/净流出为绿语义）
    signals = []
    flow_color = "red" if today_flow_yi >= 0 else "green"
    flow_label = "净流入" if today_flow_yi >= 0 else "净流出"
    signals.append({
        "label": f"主力今日{flow_label}",
        "value": f"{'+' if today_flow_yi >= 0 else '-'}{abs(today_flow_yi):.2f}亿",
        "color": flow_color,
    })
    flow5_color = "red" if five_day_flow_yi >= 0 else "green"
    flow5_label = "净流入" if five_day_flow_yi >= 0 else "净流出"
    signals.append({
        "label": f"近5日主力{flow5_label}",
        "value": f"{'+' if five_day_flow_yi >= 0 else '-'}{abs(five_day_flow_yi):.2f}亿",
        "color": flow5_color,
    })
    if abs(change_pct) <= 0.5:
        signals.append({"label": "价格走势", "value": f"横盘震荡 ({change_pct:+.2f}%)", "color": "gray"})
    elif change_pct > 0:
        signals.append({"label": "价格走势", "value": f"多头走强 (+{change_pct:.2f}%)", "color": "red"})
    else:
        signals.append({"label": "价格走势", "value": f"回调走弱 ({change_pct:.2f}%)", "color": "green"})

    if turnover < 1:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 缩量低迷", "color": "gray"})
    elif turnover <= 5:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 温和健康", "color": "blue"})
    else:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 交投活跃", "color": "orange"})

    if pe:
        if pe < 15:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 偏低估", "color": "red"})
        elif pe < 30:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 合理区间", "color": "blue"})
        else:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 估值偏高", "color": "orange"})

    return {
        "code": norm,
        "name": stock.get("name", ""),
        "price": price,
        "prev_close": stock.get("prev_close", 0),
        "open": stock.get("open", 0),
        "high": stock.get("high", 0),
        "low": stock.get("low", 0),
        "change": stock.get("change", 0),
        "change_pct": change_pct,
        "turnover": turnover,
        "vol_ratio": vol_ratio,
        "pe": pe,
        "pb": pb,
        "market_cap": stock.get("market_cap"),
        "amount": amount,
        "volume": volume,
        "score": score,
        "position": position,
        "today_flow": today_flow_yi,
        "five_day_flow": five_day_flow_yi,
        "suggestion": suggestion,
        "signals": signals,
        "kline": kline[-window_len:],
        "ma5": ma5_all[-window_len:],
        "ma10": ma10_all[-window_len:],
        "ma20": ma20_all[-window_len:],
    }


async def analyze_fund(code: str) -> Dict:
    """基金深度分析：净值、5日/10日均价、评分、操作建议、资金流向"""
    norm = normalize_fund_code(code)
    # 串行请求：代理环境下并发连接易被挂起
    fund_info = await fetch_fund(norm)
    history = await fetch_fund_history(norm, 20)
    flow = await fetch_fund_flow(norm)

    if not fund_info:
        fund_info = {}

    nav_5 = [h["nav"] for h in history[:5] if h.get("nav")]
    nav_10 = [h["nav"] for h in history[:10] if h.get("nav")]
    avg_5 = round(sum(nav_5) / len(nav_5), 4) if nav_5 else None
    avg_10 = round(sum(nav_10) / len(nav_10), 4) if nav_10 else None

    score = _compute_score(fund_info, history)
    suggestion = _suggest(fund_info, history, avg_5)

    return {
        "code": norm,
        "fund": fund_info,
        "history": history,
        "flow": flow,
        "avg_nav_5d": avg_5,
        "avg_nav_10d": avg_10,
        "score": score,
        "suggestion": suggestion,
    }


def _compute_score(fund_info: Dict, history: List[Dict]) -> float:
    score = 5.5
    est_pct = fund_info.get("est_change_pct", 0) or 0
    if est_pct > 1:
        score += 1.5
    elif est_pct > 0.5:
        score += 0.8
    elif est_pct < -1:
        score -= 1.5
    elif est_pct < -0.5:
        score -= 0.8

    if len(history) >= 5:
        recent = [float(h.get("change_pct") or 0) for h in history[:5]]
        pos = sum(1 for x in recent if x > 0)
        score += (pos - 2.5) * 0.4

    if len(history) >= 10:
        cum_10 = sum(float(h.get("change_pct") or 0) for h in history[:10])
        if cum_10 > 3:
            score += 0.8
        elif cum_10 < -3:
            score -= 0.8

    return round(max(1.0, min(10.0, score)), 1)


def _suggest(fund_info: Dict, history: List[Dict], avg_5: Optional[float]) -> str:
    est_pct = fund_info.get("est_change_pct", 0) or 0
    est_nav = fund_info.get("est_nav", 0) or 0

    if avg_5 and est_nav:
        if est_nav > avg_5 * 1.01 and est_pct > 0.3:
            return "净值站稳 5 日均线之上，短期趋势向好，可分批跟进或持有待涨。"
        elif est_nav < avg_5 * 0.99 and est_pct < -0.3:
            return "估值回落至 5 日均线下方，建议控制仓位或定投平滑成本。"

    if est_pct > 1.0:
        return "今日盘中估值表现强势，切勿盲目追高，建议逢回踩分批布局。"
    elif est_pct < -1.0:
        return "今日盘中回调明显，若长期逻辑未变可小额定投低吸。"
    return "近期净值窄幅震荡整理，建议维持底仓耐心持有。"
