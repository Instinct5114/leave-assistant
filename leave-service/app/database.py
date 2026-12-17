"""数据库引擎与会话工厂。

数据库引擎与连接池配置（最大连接数 20）。
所有业务 SQL 保持原生写法，以 100% 对齐 MyBatis-Plus / JdbcTemplate 的行为
（尤其是 SELECT ... FOR UPDATE 行锁、INSERT IGNORE、聚合统计 SQL）。
"""
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .config import settings

# 对应 jdbc url 里的 serverTimezone=Asia/Shanghai：
# 让 CURRENT_TIMESTAMP 默认值落库为北京时间，与北京时间对齐
engine = create_engine(
    settings.database_url,
    pool_size=20,
    max_overflow=0,
    pool_timeout=10,
    pool_pre_ping=True,
    connect_args={"init_command": "SET time_zone = '+08:00'"},
    future=True,
)

# 每个请求/工作单元一个 Session；autoflush=False 贴近 MyBatis 的手动 flush 语义
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@contextmanager
def unit_of_work():
    """事务边界：块内所有操作共享一个连接/事务，
    正常退出 commit，异常 rollback，finally 关闭连接。

    - 只读路由：commit 无副作用。
    - submit/review：块内多步写操作原子提交；抛 ApiException 时整体回滚
      （与 TransactionTemplate.execute 抛异常回滚一致）。
    """
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn
        trans.commit()
    except Exception:
        trans.rollback()
        raise
    finally:
        conn.close()
