#!/usr/bin/env python3
"""
ETF 折溢价监控

每日运行，告诉你：
  1. 重点关注 ETF 的当前价 vs IOPV（净值）
  2. 折溢价百分比
  3. 溢价 > 阈值 或 折价 > 阈值 → 警告
  4. 建议动作

用法：
  uv run alert.py
  uv run alert.py --json
"""

from __future__ import annotations

import argparse
import time
import json
import sys
from dataclasses import dataclass
from typing import Any, Callable

import akshare as ak
import requests

# UA 注入
_session = requests.Session()
_session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "application/json, text/javascript, */*; q=0.01",
})

_original_get = requests.get
def _patched_get(url, **kwargs):
    headers = kwargs.pop("headers", {}) or {}
    for k, v in _session.headers.items():
        headers.setdefault(k, v)
    return _original_get(url, headers=headers, **kwargs)
requests.get = _patched_get

# 配置

# 重点关注 ETF（代码 → (名称, 类型, 备注, 溢价提醒阈值, 折价提醒阈值)）
# 类型: commodity=商品, qdii=跨境, bond=债券, stock=权益
WATCH = {
    "518880": ("黄金ETF", "commodity", "商品黄金，30/30/40 已有仓位", 3.0, 1.0),
    "159934": ("黄金ETF", "commodity", "黄金替补", 3.0, 1.0),
    "161226": ("白银基金", "commodity", "白银商品", 3.0, 2.0),
    "162411": ("华宝油气", "qdii", "原油QDII", 5.0, 1.0),
    "161129": ("原油LOF", "qdii", "原油LOF，易出高溢价", 5.0, 1.0),
    "513100": ("纳指ETF", "qdii", "纳斯达克100 QDII", 5.0, 0.5),
    "159632": ("纳指ETF", "qdii", "纳斯达克替补", 5.0, 0.5),
    "513500": ("标普500ETF", "qdii", "标普500 QDII", 5.0, 0.5),
    "513030": ("德国ETF", "qdii", "德国DAX", 5.0, 1.0),
    "159920": ("恒生ETF", "qdii", "恒生指数", 3.0, 1.0),
    "513900": ("港股科技", "qdii", "港股科技", 3.0, 1.0),
    "511880": ("银华日利", "bond", "场内货币基金", 0.5, 0.5),
}

FETCH_RETRIES = 3

LARGE_VOLUME_THRESHOLD = 10000000  # 成交额 ≥ 1000 万算活跃
EXTREME_PREMIUM = 10.0  # 溢价 ≥ 10% 亮红灯
EXTREME_DISCOUNT = 3.0   # 折价 ≥ 3% 亮红灯


@dataclass
class EtfQuote:
    code: str
    name: str
    category: str
    note: str
    price: float
    iopv: float
    premium_pct: float
    volume: float  # 成交额
    premium_threshold: float
    discount_threshold: float


def fetch_all_etf_data() -> dict[str, dict]:
    """从东方财富拉全量 ETF 行情"""
    for attempt in range(FETCH_RETRIES):
        try:
            df = ak.fund_etf_spot_em()
            # 转成 code → row dict
            result = {}
            for _, row in df.iterrows():
                code = str(row["代码"]).strip()
                result[code] = {
                    "name": str(row.get("名称", "")),
                    "price": float(row.get("最新价", 0) or 0),
                    "iopv": float(row.get("IOPV实时估值", 0) or 0),
                    "premium": float(row.get("基金折价率", 0) or 0),
                    "volume": float(row.get("成交额", 0) or 0),
                }
            return result
        except Exception as e:
            if attempt < FETCH_RETRIES - 1:
                time.sleep(2)
            else:
                raise RuntimeError(f"ETF 数据拉取失败: {e}")


def build_report() -> dict:
    data = fetch_all_etf_data()
    quotes = []
    for code, (name, cat, note, prem_th, disc_th) in WATCH.items():
        if code not in data:
            continue
        d = data[code]
        quotes.append(EtfQuote(
            code=code,
            name=d["name"],
            category=cat,
            note=note,
            price=d["price"],
            iopv=d["iopv"],
            premium_pct=d["premium"],
            volume=d["volume"],
            premium_threshold=prem_th,
            discount_threshold=disc_th,
        ))

    return {
        "date": time.strftime("%Y-%m-%d"),
        "time": time.strftime("%H:%M:%S"),
        "total_etf_count": len(data),
        "watch_etf_count": len(quotes),
        "alerts": _make_alerts(quotes),
        "quotes": [
            {
                "code": q.code,
                "name": q.name,
                "category": q.category,
                "price": q.price,
                "iopv": q.iopv,
                "premium_pct": q.premium_pct,
                "volume_yuan": q.volume,
                "note": q.note,
            }
            for q in quotes
        ],
    }


def _make_alerts(quotes: list[EtfQuote]) -> list[dict]:
    alerts = []
    for q in quotes:
        level = "normal"
        msg = ""
        if q.price == 0 or q.iopv == 0:
            continue
        if q.premium_pct > 0:
            # 溢价
            if q.premium_pct >= EXTREME_PREMIUM:
                level = "danger"
                msg = f"🔴 极端溢价 {q.premium_pct:.2f}% — 切勿追高"
            elif q.premium_pct >= q.premium_threshold:
                level = "warning"
                msg = f"⚠️ 高溢价 {q.premium_pct:.2f}%（阈值 {q.premium_threshold}%）— 注意风险"
            elif q.premium_pct >= q.premium_threshold * 0.5:
                level = "info"
                msg = f"ℹ️ 小幅溢价 {q.premium_pct:.2f}%"
        else:
            # 折价（负值）
            disc = abs(q.premium_pct)
            if disc >= EXTREME_DISCOUNT:
                level = "danger"
                msg = f"🟢 极端折价 {q.premium_pct:.2f}% — 可能是买入机会"
            elif disc >= q.discount_threshold:
                level = "warning"
                msg = f"💎 折价 {q.premium_pct:.2f}%（阈值 {q.discount_threshold}%）— 关注买入机会"
            elif disc >= q.discount_threshold * 0.5:
                level = "info"
                msg = f"ℹ️ 小幅折价 {q.premium_pct:.2f}%"
        if msg:
            alerts.append({
                "code": q.code, "name": q.name, "level": level, "msg": msg,
                "premium_pct": q.premium_pct,
                "volume_yuan": q.volume,
            })
    return alerts


def print_report(report: dict):
    print(f"📊 ETF 折溢价监控 ({report['date']} {report['time']})")
    print(f"全市场 ETF 数量：{report['total_etf_count']}  关注清单：{report['watch_etf_count']}")
    print()

    if report["alerts"]:
        print("🚨 提醒：")
        for a in report["alerts"]:
            active = "🟢" if a["volume_yuan"] >= LARGE_VOLUME_THRESHOLD else "⚠️ 低量"
            print(f"  {a['level']:<8} {a['code']:>6} {a['name']:<16} {a['msg']:<40} {active}")
        print()

    print(f"{'代码':>6} {'名称':<16} {'类型':<10} {'最新价':<8} {'IOPV':<8} {'折溢价':<8} {'成交额':<12} {'备注'}")
    print("-" * 90)
    for q in report["quotes"]:
        prem_str = f"{q['premium_pct']:+.2f}%" if q["premium_pct"] != 0 else "0.00%"
        vol_str = f"{q['volume_yuan']/100000000:.1f}亿" if q["volume_yuan"] >= 100000000 else f"{q['volume_yuan']/10000:.0f}万"
        cat_short = {"commodity": "商品", "qdii": "跨境", "bond": "债券", "stock": "权益"}.get(q["category"], q["category"])
        print(f"{q['code']:>6} {q['name']:<16} {cat_short:<10} {q['price']:<8.4f} {q['iopv']:<8.4f} {prem_str:<8} {vol_str:<12} {q['note']}")
    print()
    print("💡 溢价 = 市价比净值贵（卖出/不买），折价 = 市价比净值便宜（买入机会）")
    print("   跨境 ETF 溢价可能持续不收敛。商品 ETF 折溢价通常收敛较快。")


def main():
    parser = argparse.ArgumentParser(description="ETF 折溢价监控")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    args = parser.parse_args()

    try:
        report = build_report()
    except RuntimeError as e:
        print(f"错误：{e}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)


if __name__ == "__main__":
    main()
