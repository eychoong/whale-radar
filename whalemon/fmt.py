KIND = {"OPEN": "开仓", "ADD": "加仓", "REDUCE": "减仓", "FLIP": "反手", "CLOSE": "平仓", "LIQUIDATED": "被强平",
        "DEPOSIT": "转入", "WITHDRAW": "转出", "UNKNOWN": "未知转账", "NEAR_LIQ": "接近强平", "COHORT_FLIP": "巨鲸群体转向"}


def side(szi):
    return "做多" if szi > 0 else "做空"


def usd(v):
    a = abs(v)
    s = f"{a / 1e8:.2f}亿" if a >= 1e8 else f"{a / 1e4:.0f}万" if a >= 1e5 else f"{a / 1e4:.1f}万" if a >= 1e4 else f"{a:.0f}"
    return ("-$" if v < 0 else "$") + s


def coin(c):
    return f"{c.split(':')[1]}({c.split(':')[0]})" if ":" in c else c


def describe(e):
    """One readable line for an event row."""
    d, k, c = e["detail"], e["kind"], coin(e["coin"] or "")
    if k in ("DEPOSIT", "WITHDRAW", "UNKNOWN"):
        return f"{KIND[k]} {usd(e['usd'])}" + (f"（{d.get('type')} {d.get('token', '')}）" if k == "UNKNOWN" else "")
    if k == "NEAR_LIQ":
        return f"{c} {side(d['to'])}离强平只剩 {d['dist']:.1f}%"
    if k == "COHORT_FLIP":
        return f"大户整体在 {c} 上转为净{'多' if d['net'] > 0 else '空'}（{usd(d['net'])}）"
    head = {"FLIP": f"反手{side(d['to'])}" if d.get("to") else "反手",
            "CLOSE": f"平掉{side(d['from'])}" if d.get("from") else "平仓"}.get(k, KIND[k])
    way = f"{side(d['to'])} " if k in ("OPEN", "ADD", "REDUCE") and d.get("to") else ""
    tail = f"，实现盈亏 {usd(d['pnl'])}" if d.get("pnl") else ""
    return f"{head} {way}{c} {usd(e['usd'])}{tail}" + ("（离线期间）" if d.get("offline") else "")
