"""时间戳格式化：全局时间序列化约定。

datetime 序列化为 "yyyy-MM-dd'T'HH:mm:ss+08:00"，
date 序列化为 "yyyy-MM-dd"。
进程默认时区统一为 Asia/Shanghai，naive 时间按北京时间解释。
"""
from datetime import date, datetime, timedelta, timezone

CN_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def now_local() -> datetime:
    """返回北京时间的无时区墙上时间。"""
    return datetime.now(CN_TZ).replace(tzinfo=None)


def format_datetime(dt: datetime | None) -> str | None:
    """时间戳 -> yyyy-MM-ddTHH:mm:ss+08:00（真实 offset，非硬编码字面量）。

    库内存的是北京墙上时间（naive），此处补上 CN_TZ 后由 isoformat 输出真实
    +08:00 offset；若传入已是 aware 则按其真实 offset 输出。
    容器时区在 Dockerfile 中通过 ENV TZ=Asia/Shanghai 固定。
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt.isoformat(timespec="seconds")  # 例：2026-10-14T09:30:00+08:00


def format_date(d: date | None) -> str | None:
    """LocalDate -> yyyy-MM-dd。"""
    return None if d is None else d.strftime("%Y-%m-%d")
