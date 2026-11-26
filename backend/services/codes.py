"""
证券与基金代码标准化工具
"""
import re


def normalize_stock_code(code: str) -> str:
    """
    将各种常见输入格式统一为 sh/sz/bj + 6位代码：
    - '600036' / '600036.SH' / 'SH600036' -> 'sh600036'
    - '000001' / '000001.SZ' / '300750'   -> 'sz000001' / 'sz300750'
    - '830799' / '430047.BJ' / '920001'   -> 'bj830799' / 'bj430047' / 'bj920001'
    - 场内 ETF: '510300' -> 'sh510300', '159915' -> 'sz159915'
    """
    if not code:
        return ""
    raw = code.strip().lower()

    # 处理 600036.sh / 000001.sz / 830799.bj 格式
    if "." in raw:
        left, right = raw.split(".", 1)
        if right in ("sh", "ss") and left.isdigit():
            return f"sh{left}"
        if right == "sz" and left.isdigit():
            return f"sz{left}"
        if right == "bj" and left.isdigit():
            return f"bj{left}"

    # 已有 sh / sz / bj 前缀
    m = re.match(r"^(sh|sz|bj)(\d{6})$", raw)
    if m:
        return f"{m.group(1)}{m.group(2)}"

    # 纯6位数字自动推断市场
    if re.match(r"^\d{6}$", raw):
        if raw.startswith(("6", "5", "900")):
            return f"sh{raw}"
        if raw.startswith(("0", "3", "1", "200")):
            return f"sz{raw}"
        if raw.startswith(("4", "8", "92")):
            return f"bj{raw}"

    return raw


def normalize_fund_code(code: str) -> str:
    """
    将场外基金代码统一为6位数字（如 '000001.OF' -> '000001'）
    """
    if not code:
        return ""
    raw = code.strip().upper()
    if raw.endswith(".OF"):
        raw = raw[:-3]
    return raw.strip()


def normalize_asset_code(asset_type: str, code: str) -> str:
    """根据资产类型（stock / fund）标准化代码"""
    if asset_type == "stock":
        return normalize_stock_code(code)
    if asset_type == "fund":
        return normalize_fund_code(code)
    return (code or "").strip()


def classify_asset_code(asset_type: str, code: str | None) -> tuple[str | None, str | None]:
    """Return a validated canonical code or an audit reason without changing legacy readers."""
    if asset_type not in {"stock", "fund"}:
        return None, "invalid_asset_type"
    if not isinstance(code, str) or not code.strip():
        return None, "invalid_code"
    normalized = normalize_asset_code(asset_type, code)
    pattern = r"(?:sh|sz|bj)[0-9]{6}" if asset_type == "stock" else r"[0-9]{6}"
    if re.fullmatch(pattern, normalized):
        return normalized, None
    if asset_type == "stock" and re.fullmatch(r"[0-9]{6}", code.strip()):
        return None, "market_undetermined"
    return None, "invalid_code"
