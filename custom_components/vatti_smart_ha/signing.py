"""华帝云 API 请求签名。

sign = lower_hex_md5(base + SECRET)

base 拼接规则：
- 外层键按字典序排序
- 跳过空键、键为 "sign"、值为 null 或空字符串的项
- 标量值用 str() 渲染
- 嵌套对象按 Java HashMap 迭代序渲染（服务端按 HashMap 序还原后参与签名），
  嵌套数组保序

HashMap 迭代序说明：
  h = key 的 int32 Java String.hashCode
  hu = h 的无符号右移 16 位
  桶下标 = (h ^ hu) & (capacity - 1)
  桶从 0 到 capacity-1 依次输出，桶内保持插入序
  capacity 从 16 起步，元素数超过 0.75 * capacity 时翻倍
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

SECRET: str = "ImRL3iMesANyytkf8tSuZdDq0DrqL5"


def _java_hash(s: str) -> int:
    h = 0
    for c in s:
        h = (31 * h + ord(c)) & 0xFFFFFFFF
    return h


def _hashmap_order(mapping: dict[str, Any]) -> list[str]:
    keys = list(mapping.keys())
    if len(keys) <= 1:
        return keys
    cap = 16
    while len(keys) > (cap * 3) >> 2:
        cap <<= 1
    buckets: list[list[str]] = [[] for _ in range(cap)]
    for k in keys:
        h = _java_hash(k)
        idx = (h ^ (h >> 16)) & (cap - 1)
        buckets[idx].append(k)
    order: list[str] = []
    for bucket in buckets:
        order.extend(bucket)
    return order


def _fj_dump(v: Any) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if isinstance(v, list):
        return "[" + ",".join(_fj_dump(x) for x in v) + "]"
    if isinstance(v, dict):
        order = _hashmap_order(v)
        return "{" + ",".join(
            json.dumps(k, ensure_ascii=False) + ":" + _fj_dump(v[k]) for k in order
        ) + "}"
    return str(v)


def calc_sign(body: dict[str, Any], secret: str = SECRET) -> str:
    """按外层字典序拼接并计算 md5 签名。

    顶层标量与 Java String.valueOf 对齐：布尔输出 true/false，字符串
    原样不带引号；嵌套容器走 fastjson HashMap 序渲染。
    """
    parts: list[str] = []
    for k in sorted(body.keys()):
        v = body[k]
        if k == "sign" or k == "" or v is None or v == "":
            continue
        if isinstance(v, bool):
            sv = "true" if v else "false"
        elif isinstance(v, (dict, list)):
            sv = _fj_dump(v)
        else:
            sv = str(v)
        parts.append(f"{k}={sv}&")
    return hashlib.md5(("".join(parts) + secret).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# veetouch ecm 接口签名（App 能耗页 H5 拦截器同款算法，已用抓包逐条验证）
#
# sign = md5( canonical + "&" + ECM_SECRET )
# canonical：键排序 "k=v&" 连接后去掉结尾 &；跳过 null（空串不跳过）；
# 嵌套 dict 递归键排序后 JSON 序列化（无空格分隔）；数组序列化为
# "[元素,元素]"，元素各自 JSON 序列化。标量直取 str()。
# ---------------------------------------------------------------------------

ECM_SECRET: str = "5a026ec93de14f4186e0135a7c4722fc"


def _ecm_canonical(value: Any) -> Any:
    """对应 H5 的 A()：dict 递归键排序并剔除 null 值。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key in sorted(value.keys()):
            item = value[key]
            if item is None:
                continue
            out[key] = _ecm_canonical(item)
        return out
    return value


def _ecm_render(value: Any) -> str:
    """对应 H5 S() 的单值渲染：容器 JSON 序列化，标量直取文本。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return json.dumps(
            _ecm_canonical(value), separators=(",", ":"), ensure_ascii=False
        )
    if isinstance(value, list):
        items = [
            _ecm_render(item) if isinstance(item, (dict, list)) else item
            for item in value
        ]
        return "[" + ",".join(str(item) for item in items) + "]"
    return str(value)


def calc_ecm_sign(payload: dict[str, Any], secret: str = ECM_SECRET) -> str:
    """ecm 能耗统计接口签名。"""
    parts: list[str] = []
    for key in sorted(payload.keys()):
        if payload[key] is None:
            continue
        parts.append(f"{key}={_ecm_render(payload[key])}&")
    canonical = "".join(parts)[:-1]
    plain = canonical + "&" + secret
    return hashlib.md5(plain.encode("utf-8")).hexdigest()
