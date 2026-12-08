"""Эксперимент: несколько реплик order-service читают одну outbox-таблицу (лабораторная №3, раздел 9).

N «реплик» OutboxRelay одновременно вызывают flush() на настоящем PostgreSQL; фальшивая шина
считает, сколько раз опубликовано каждое событие.
    с FOR UPDATE SKIP LOCKED (текущий код):   каждое событие ровно 1 раз
    --without-lock (как было в лабе 2):       каждое событие N раз (дубликаты)

Работает в отдельной схеме outbox_experiment, которую создаёт и удаляет сам, — данные заказов не трогает.
Запуск против PostgreSQL из Kubernetes (нужны зависимости из tests/requirements.txt и asyncpg):
    kubectl port-forward svc/postgres 5432:5432
    python scripts/experiment_outbox_replicas.py --url postgresql+asyncpg://orders:<ORDER_DB_PASSWORD>@localhost:5432/order_db
    python scripts/experiment_outbox_replicas.py --url ... --without-lock
"""

import argparse
import asyncio
import collections
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "order-service"))
sys.path.insert(0, str(ROOT / "libs" / "common"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.sql import Select  # noqa: E402

from app.models import OutboxEvent  # noqa: E402
from app.outbox import OutboxRelay  # noqa: E402
from common.db import Base, Database  # noqa: E402

SCHEMA = "outbox_experiment"


class CountingBus:
    """Вместо RabbitMQ: считает публикации каждого события."""

    def __init__(self, counter: collections.Counter):
        self.counter = counter

    async def is_connected(self) -> bool:
        return True

    async def publish(self, event_type: str, data: dict) -> None:
        await asyncio.sleep(0.01)  # публикация в брокер занимает время — окно для гонки
        self.counter[data["n"]] += 1


def make_db(url: str) -> Database:
    db = Database(url)
    # все таблицы моделей — в отдельной схеме, а не в public
    db.engine = db.engine.execution_options(schema_translate_map={None: SCHEMA})
    db.sessionmaker.configure(bind=db.engine)
    return db


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="postgresql+asyncpg://user:password@host:5432/db")
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--events", type=int, default=300)
    ap.add_argument("--without-lock", action="store_true", help="отключить FOR UPDATE SKIP LOCKED (поведение лабы 2)")
    args = ap.parse_args()
    if args.without_lock:
        Select.with_for_update = lambda self, **kw: self  # type: ignore[method-assign]

    admin = make_db(args.url)
    async with admin.engine.begin() as conn:
        await conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        await conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
        await conn.run_sync(Base.metadata.create_all, tables=[OutboxEvent.__table__])
    async with admin.sessionmaker() as session:
        session.add_all(OutboxEvent(event_type="order.created", payload={"n": i}) for i in range(args.events))
        await session.commit()

    counter: collections.Counter = collections.Counter()
    replicas = [OutboxRelay(make_db(args.url), CountingBus(counter), poll_seconds=1) for _ in range(args.replicas)]
    try:
        for round_no in range(1, 100):
            sent = await asyncio.gather(*(r.flush() for r in replicas))
            print(f"раунд {round_no}: отправили реплики {sent}")
            if not any(sent):
                break
    finally:
        for r in replicas:
            await r.db.close()
        async with admin.engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {SCHEMA} CASCADE"))
        await admin.close()

    duplicates = sum(1 for v in counter.values() if v > 1)
    mode = "без блокировки" if args.without_lock else "FOR UPDATE SKIP LOCKED"
    print(f"\n{mode}: реплик {args.replicas}, событий {args.events}, публикаций {sum(counter.values())}, "
          f"уникальных {len(counter)}, продублировано {duplicates}")


if __name__ == "__main__":
    asyncio.run(main())
