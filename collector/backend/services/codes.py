"""
证券与基金代码标准化工具
"""
import re

_MARKET_ALIASES = {"ss": "sh", "sh": "sh", "sz": "sz", "bj": "bj"}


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
    suffix = re.fullmatch(r"([0-9]{6})\.(sh|ss|sz|bj)", raw)
    if suffix:
        return _MARKET_ALIASES[suffix[2]] + suffix[1]

    # 已有 sh / sz / bj 前缀
    m = re.fullmatch(r"(sh|ss|sz|bj)([0-9]{6})", raw)
    if m:
        return _MARKET_ALIASES[m[1]] + m[2]

    # 纯6位数字自动推断市场
    if re.fullmatch(r"[0-9]{6}", raw):
        if raw.startswith(("6", "5", "900")):
            return f"sh{raw}"
        if raw.startswith(("0", "3", "1", "200")):
            return f"sz{raw}"
        if raw.startswith(("4", "8", "92")):
            return f"bj{raw}"

    return ""


def normalize_fund_code(code: str) -> str:
    """
    将场外基金代码统一为6位数字（如 '000001.OF' -> '000001'）
    """
    if not code:
        return ""
    raw = code.strip().upper()
    match = re.fullmatch(r"([0-9]{6})(?:\.OF)?", raw)
    return match[1] if match else ""


def normalize_asset_code(asset_type: str, code: str) -> str:
    """根据资产类型（stock / fund）标准化代码"""
    if asset_type == "stock":
        return normalize_stock_code(code)
    if asset_type == "fund":
        return normalize_fund_code(code)
    return ""


def require_asset_code(asset_type: str, code: str) -> str:
    normalized = normalize_asset_code(asset_type, code)
    if not normalized:
        raise ValueError("证券类型或代码无效")
    return normalized
