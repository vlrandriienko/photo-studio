"""Доповнює вихідну демонстраційну базу через бізнес-методи Studio."""

import argparse
import json
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from photostudio.employees.client import Client
from photostudio.orders.order import OrderStatus
from photostudio.storage import DATA_FILE, deserializeData, serializeData
from photostudio.studio import Studio


CLIENTS = (
    (7, "Олена", "Лисенко", "+380682395714"),
    (8, "Марко", "Дорошенко", "+380951746283"),
    (9, "Ірина", "Савчук", "+380731628594"),
    (10, "Тарас", "Гнатюк", "+380664305879"),
)

# Дні тому, клієнт, послуга, кількість, терміновість, результат.
ORDERS = (
    (13, 7, 1, 3, False, "issued"),
    (12, 8, 2, 3, False, "issued"),
    (11, 9, 3, 1, True, "issued"),
    (10, 10, 2, 2, False, "issued"),
    (9, 7, 1, 4, True, "issued"),
    (8, 8, 5, 5, False, "issued"),
    (7, 9, 2, 3, False, "issued"),
    (6, 10, 3, 2, False, "issued"),
    (5, 7, 2, 2, True, "issued"),
    (4, 8, 1, 3, False, "issued"),
    (4, 9, 1, 4, False, "accepted"),
    (3, 9, 2, 4, False, "issued"),
    (2, 10, 5, 8, True, "issued"),
    (2, 7, 3, 1, False, "ready"),
    (1, 8, 1, 2, False, "paid"),
    (1, 9, 4, 1, True, "ready"),
    (1, 10, 1, 4, False, "in_progress"),
    (1, 7, 5, 6, False, "in_progress"),
    (0, 8, 2, 6, False, "awaiting"),
    (0, 10, 3, 1, True, "accepted"),
)


class DemoDateTime(datetime):
    current = None

    @classmethod
    def now(cls):
        return cls.current


def require(result, orderId, action):
    if not result:
        raise ValueError(f"Замовлення {orderId}. Не вдалося виконати дію «{action}».")


def usageOperationId(orderId, position):
    return uuid5(NAMESPACE_URL, f"urn:photo-studio:stock-usage:{orderId}:{position}").hex


def addOrders(studio, today):
    acceptors = (2, 3)
    photographers = (4, 5, 6)
    # Демонстраційні дати задаємо під час викликів бізнес-методів, щоб звіти мали історію.
    with ExitStack() as clock:
        for module in ("orders.order", "orders.payment", "orders.notification", "inventory.material_usage"):
            clock.enter_context(patch(f"photostudio.{module}.datetime", DemoDateTime))

        for index, (daysAgo, clientId, serviceId, quantity, urgent, result) in enumerate(ORDERS):
            createdAt = DemoDateTime.combine(today - timedelta(days=daysAgo), time(9))
            DemoDateTime.current = createdAt
            acceptor = acceptors[index % len(acceptors)]
            photographer = photographers[index % len(photographers)]
            deadline = createdAt + timedelta(days=1 if urgent else 2)
            order = studio.createOrder(acceptor, clientId, serviceId, quantity, deadline, urgent)
            if result == "accepted":
                continue

            DemoDateTime.current = createdAt + timedelta(hours=1)
            started = studio.startOrder(photographer, order.orderId)
            if result == "awaiting":
                require(
                    not started and order.getStatus() == OrderStatus.awaitingMaterials,
                    order.orderId,
                    "очікувати матеріали",
                )
                continue
            require(started, order.orderId, "почати виконання")

            requirements = studio.storage["materialRequirements"][order.orderId]
            if result == "in_progress":
                material, required = requirements[0]
                requirements = [(material, required / 2)]
            for position, (material, used) in enumerate(requirements, start=1):
                DemoDateTime.current += timedelta(minutes=10)
                operationId = usageOperationId(order.orderId, position)
                require(
                    studio.registerMaterialUsage(photographer, order.orderId, material.materialId, used, operationId),
                    order.orderId,
                    "списати матеріал",
                )
            if result == "in_progress":
                continue

            DemoDateTime.current = createdAt + timedelta(hours=3)
            require(studio.completeOrder(photographer, order.orderId), order.orderId, "завершити замовлення")
            if result in ("issued", "paid"):
                DemoDateTime.current = createdAt + timedelta(hours=4)
                method = "картка" if index % 2 == 0 else "готівка"
                require(
                    studio.recordPayment(acceptor, order.orderId, order.getTotalPrice(), method),
                    order.orderId,
                    "прийняти оплату",
                )
            if result == "issued":
                require(studio.issueOrder(acceptor, order.orderId), order.orderId, "видати замовлення")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATA_FILE, help="шлях до локальної або окремої демонстраційної БД")
    args = parser.parse_args()
    studio = Studio(args.database)
    try:
        original = json.loads(DATA_FILE.with_suffix(".json").read_text(encoding="utf-8"))
        if args.database.exists():
            studio.load()
            if usageOperationId("ORD011", 1) in studio.storage["usageOperations"]:
                print("Демонстраційні дані вже додано.")
                return
            if serializeData(studio.storage, studio.materialNorms) != original:
                raise ValueError("База містить зміни. Вкажіть новий файл через --database.")
        else:
            studio.storage, studio.materialNorms = deserializeData(original)

        for client in CLIENTS:
            studio.addClient(Client(*client))
        addOrders(studio, date.today())
        studio.save()
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Помилка. {error}\n")
    print(f"Додано {len(CLIENTS)} клієнтів і {len(ORDERS)} замовлень. База: {args.database}")


if __name__ == "__main__":
    main()
