"""Decimal 辅助：Decimal 定标工具：发生任何舍入即抛错（UNNECESSARY 语义）。

Python 的 decimal 没有 ROUND_UNNECESSARY 常量，其含义是：
"若能精确表示为目标刻度则原样返回，否则抛异常"。这里通过 localcontext 开启
Inexact / Rounded 陷阱模拟——一旦 quantize 发生任何舍入即抛错。
"""
from decimal import Decimal, Inexact, Rounded, localcontext

Q1 = Decimal("0.1")   # 保留 1 位小数
Q0 = Decimal("1")     # 保留 0 位小数
Q10 = Decimal("0.0000000001")  # 保留 10 位小数


def set_scale(value: Decimal, quantum: Decimal = Q1) -> Decimal:
    """等价 setScale(scale, RoundingMode.UNNECESSARY)：不精确则抛 Inexact/Rounded。"""
    with localcontext() as ctx:
        ctx.traps[Inexact] = True
        ctx.traps[Rounded] = True
        return value.quantize(quantum)
