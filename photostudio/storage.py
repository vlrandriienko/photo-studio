import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import mkstemp

from photostudio.employees.administrator import Administrator
from photostudio.employees.client import Client
from photostudio.employees.photographer import Photographer
from photostudio.employees.receptionist import Receptionist
from photostudio.inventory.material_usage import MaterialUsage
from photostudio.inventory.photo_material import PhotoMaterial
from photostudio.orders.notification import Notification
from photostudio.orders.order import Order, OrderStatus
from photostudio.orders.payment import Payment
from photostudio.orders.service import Service


DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "studio_data.sqlite3"

EMPLOYEE_TYPES = {
    "Administrator": Administrator,
    "Photographer": Photographer,
    "Receptionist": Receptionist,
}

SCHEMA = """
CREATE TABLE employees (
    employee_id INTEGER PRIMARY KEY,
    role TEXT NOT NULL CHECK (role IN ('Administrator', 'Photographer', 'Receptionist')),
    full_name TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    phone TEXT NOT NULL
) STRICT;
CREATE TABLE clients (
    client_id INTEGER PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    phone TEXT NOT NULL
) STRICT;
CREATE TABLE services (
    service_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    base_tariff TEXT NOT NULL,
    measurement_unit TEXT NOT NULL,
    requires_materials INTEGER NOT NULL CHECK (requires_materials IN (0, 1))
) STRICT;
CREATE TABLE materials (
    material_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    stock_quantity TEXT NOT NULL,
    unit TEXT NOT NULL,
    min_stock TEXT NOT NULL
) STRICT;
CREATE TABLE orders (
    order_id TEXT NOT NULL PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(client_id),
    service_id INTEGER NOT NULL REFERENCES services(service_id),
    receptionist_id INTEGER NOT NULL REFERENCES employees(employee_id),
    photographer_id INTEGER REFERENCES employees(employee_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    is_urgent INTEGER NOT NULL CHECK (is_urgent IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('Прийнято', 'Очікує матеріали', 'В роботі', 'Готово', 'Видано')),
    created_at TEXT NOT NULL,
    desired_deadline TEXT NOT NULL,
    completed_at TEXT,
    unit_price TEXT NOT NULL,
    base_price TEXT NOT NULL,
    total_price TEXT NOT NULL
) STRICT;
CREATE TABLE payments (
    payment_id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL UNIQUE REFERENCES orders(order_id),
    amount TEXT NOT NULL,
    payment_date TEXT,
    payment_method TEXT NOT NULL,
    is_confirmed INTEGER NOT NULL CHECK (is_confirmed IN (0, 1))
) STRICT;
CREATE TABLE notifications (
    notification_id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    client_id INTEGER NOT NULL REFERENCES clients(client_id),
    message_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    is_sent INTEGER NOT NULL CHECK (is_sent IN (0, 1))
) STRICT;
CREATE TABLE material_usages (
    usage_id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    material_id INTEGER NOT NULL REFERENCES materials(material_id),
    quantity TEXT NOT NULL,
    recorded_at TEXT NOT NULL
) STRICT;
CREATE TABLE service_norm_sets (
    service_id INTEGER PRIMARY KEY REFERENCES services(service_id)
) STRICT;
CREATE TABLE service_material_norms (
    service_id INTEGER NOT NULL REFERENCES service_norm_sets(service_id),
    material_id INTEGER NOT NULL REFERENCES materials(material_id),
    quantity TEXT NOT NULL,
    PRIMARY KEY (service_id, material_id)
) STRICT;
CREATE TABLE order_requirement_sets (
    order_id TEXT NOT NULL PRIMARY KEY REFERENCES orders(order_id)
) STRICT;
CREATE TABLE order_material_requirements (
    order_id TEXT NOT NULL REFERENCES order_requirement_sets(order_id),
    position INTEGER NOT NULL CHECK (position >= 0),
    material_id INTEGER NOT NULL REFERENCES materials(material_id),
    quantity TEXT NOT NULL,
    PRIMARY KEY (order_id, position)
) STRICT;
CREATE TABLE usage_operations (
    operation_id TEXT NOT NULL PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    material_id INTEGER NOT NULL REFERENCES materials(material_id),
    quantity TEXT NOT NULL
) STRICT;
"""

# Порядок запису визначають залежності між таблицями.
TABLE_FIELDS = {
    "employees": ("employeeId", "role", "fullName", "login", "password", "phone"),
    "clients": ("clientId", "firstName", "lastName", "phone"),
    "services": ("serviceId", "name", "baseTariff", "measurementUnit", "requiresMaterials"),
    "materials": ("materialId", "name", "stockQuantity", "unit", "minStock"),
    "orders": (
        "orderId", "clientId", "serviceId", "receptionistId", "photographerId", "quantity",
        "isUrgent", "status", "createdAt", "desiredDeadline", "completedAt",
        "unitPrice", "basePrice", "totalPrice",
    ),
    "payments": ("paymentId", "orderId", "amount", "paymentDate", "paymentMethod", "isConfirmed"),
    "notifications": ("notificationId", "orderId", "clientId", "messageText", "createdAt", "isSent"),
    "material_usages": ("usageId", "orderId", "materialId", "quantity", "recordedAt"),
    "service_norm_sets": ("serviceId",),
    "service_material_norms": ("serviceId", "materialId", "quantity"),
    "order_requirement_sets": ("orderId",),
    "order_material_requirements": ("orderId", "position", "materialId", "quantity"),
    "usage_operations": ("operationId", "orderId", "materialId", "quantity"),
}
RECORD_TABLES = {
    **{name: name for name in ("employees", "clients", "services", "materials", "orders", "payments", "notifications")},
    "usages": "material_usages",
}
BOOLEAN_FIELDS = {"requiresMaterials", "isUrgent", "isConfirmed", "isSent"}


class SaveError(RuntimeError):
    pass


def serializeData(storage, materialNorms):
    employees = []
    for employee in storage["employees"]:
        employees.append({
            "employeeId": employee._employeeId,
            "role": type(employee).__name__,
            "fullName": employee._fullName,
            "login": employee.getLogin(),
            "password": employee.__dict__["_Employee__password"],
            "phone": employee._phone,
        })

    clients = [
        {
            "clientId": client.clientId,
            "firstName": client.firstName,
            "lastName": client.lastName,
            "phone": client.phone,
        }
        for client in storage["clients"]
    ]

    services = [
        {
            "serviceId": service.serviceId,
            "name": service.name,
            "baseTariff": str(service.getTariff()),
            "measurementUnit": service.measurementUnit,
            "requiresMaterials": service.requiresMaterials,
        }
        for service in storage["services"]
    ]

    materials = [
        {
            "materialId": material.materialId,
            "name": material.name,
            "stockQuantity": str(material.getStockQuantity()),
            "unit": material.unit,
            "minStock": str(material.minStock),
        }
        for material in storage["materials"]
    ]

    orders = []
    for order in storage["orders"]:
        orders.append({
            "orderId": order.orderId,
            "clientId": order.clientId,
            "serviceId": order.service.serviceId,
            "receptionistId": order.__dict__["_Order__receptionistId"],
            "photographerId": order.photographerId,
            "quantity": order.quantity,
            "isUrgent": order.isUrgent,
            "status": order.getStatus().value,
            "createdAt": order.createdAt.isoformat(),
            "desiredDeadline": order.desiredDeadline.isoformat(),
            "completedAt": order.completedAt.isoformat() if order.completedAt else None,
            "unitPrice": str(order.__dict__["_Order__unitPrice"]),
            "basePrice": str(order.__dict__["_Order__basePrice"]),
            "totalPrice": str(order.getTotalPrice()),
        })

    payments = [
        {
            "paymentId": payment.paymentId,
            "orderId": payment.orderId,
            "amount": str(payment.amount),
            "paymentDate": payment.paymentDate.isoformat() if payment.paymentDate else None,
            "paymentMethod": payment.paymentMethod,
            "isConfirmed": payment.isPaid(),
        }
        for payment in storage["payments"]
    ]

    notifications = [
        {
            "notificationId": notification.notificationId,
            "orderId": notification.orderId,
            "clientId": notification.clientId,
            "messageText": notification.messageText,
            "createdAt": notification.createdAt.isoformat(),
            "isSent": notification.getStatus(),
        }
        for notification in storage["notifications"]
    ]

    usages = [
        {
            "usageId": usage.usageId,
            "orderId": usage.order.orderId,
            "materialId": usage.material.materialId,
            "quantity": str(usage.quantity),
            "recordedAt": usage.recordedAt.isoformat(),
        }
        for usage in storage["usages"]
    ]

    serializedNorms = {
        str(serviceId): {
            str(materialId): str(quantity)
            for materialId, quantity in norms.items()
        }
        for serviceId, norms in materialNorms.items()
    }

    requirements = {
        orderId: [
            {
                "materialId": material.materialId,
                "quantity": str(quantity),
            }
            for material, quantity in items
        ]
        for orderId, items in storage["materialRequirements"].items()
    }

    operations = {
        operationId: {
            "orderId": operation["order"].orderId,
            "materialId": operation["material"].materialId,
            "quantity": str(operation["quantity"]),
        }
        for operationId, operation in storage["usageOperations"].items()
    }

    return {
        "employees": employees,
        "clients": clients,
        "services": services,
        "materials": materials,
        "orders": orders,
        "payments": payments,
        "notifications": notifications,
        "usages": usages,
        "materialNorms": serializedNorms,
        "materialRequirements": requirements,
        "usageOperations": operations,
    }


def deserializeData(data):
    requiredCollections = (
        "employees",
        "clients",
        "services",
        "materials",
        "orders",
        "payments",
        "notifications",
        "usages",
        "materialNorms",
        "materialRequirements",
        "usageOperations",
    )
    if not isinstance(data, dict):
        raise ValueError("Корінь JSON має бути об'єктом.")
    if any(key not in data for key in requiredCollections):
        raise ValueError("У JSON відсутня обов'язкова колекція.")

    storage = {
        "employees": [],
        "clients": [],
        "services": [],
        "orders": [],
        "materials": [],
        "payments": [],
        "notifications": [],
        "usages": [],
        "materialRequirements": {},
        "usageOperations": {},
    }

    def uniqueMap(items, idField, collectionName):
        result = {}
        for item in items:
            objectId = item[idField]
            if objectId in result:
                raise ValueError(f"Дубльований ID у колекції {collectionName}: {objectId}.")
            result[objectId] = item
        return result

    employeeRecords = uniqueMap(data["employees"], "employeeId", "employees")
    clientRecords = uniqueMap(data["clients"], "clientId", "clients")
    serviceRecords = uniqueMap(data["services"], "serviceId", "services")
    materialRecords = uniqueMap(data["materials"], "materialId", "materials")
    orderRecords = uniqueMap(data["orders"], "orderId", "orders")
    paymentRecords = uniqueMap(data["payments"], "paymentId", "payments")
    notificationRecords = uniqueMap(data["notifications"], "notificationId", "notifications")
    usageRecords = uniqueMap(data["usages"], "usageId", "usages")

    employees = {}
    for employeeId, record in employeeRecords.items():
        role = record["role"]
        if role not in EMPLOYEE_TYPES:
            raise ValueError(f"Невідома роль працівника: {role}.")
        employee = EMPLOYEE_TYPES[role](
            employeeId, record["fullName"], record["login"], record["password"], record["phone"], storage,
        )
        storage["employees"].append(employee)
        employees[employeeId] = employee

    clients = {}
    for clientId, record in clientRecords.items():
        client = Client(
            clientId=clientId,
            firstName=record["firstName"],
            lastName=record["lastName"],
            phone=record["phone"],
        )
        clients[clientId] = client
        storage["clients"].append(client)

    services = {}
    for serviceId, record in serviceRecords.items():
        service = Service(
            serviceId=serviceId,
            name=record["name"],
            baseTariff=Decimal(record["baseTariff"]),
            measurementUnit=record["measurementUnit"],
            requiresMaterials=record["requiresMaterials"],
        )
        services[serviceId] = service
        storage["services"].append(service)

    materials = {}
    for materialId, record in materialRecords.items():
        material = PhotoMaterial(
            materialId=materialId,
            name=record["name"],
            stockQuantity=Decimal(record["stockQuantity"]),
            unit=record["unit"],
            minStock=Decimal(record["minStock"]),
        )
        materials[materialId] = material
        storage["materials"].append(material)

    orders = {}
    for orderId, record in orderRecords.items():
        serviceId = record["serviceId"]
        if serviceId not in services:
            raise ValueError(f"Послугу {serviceId} для замовлення {orderId} не знайдено.")
        clientId = record["clientId"]
        if clientId not in clients:
            raise ValueError(f"Клієнта {clientId} для замовлення {orderId} не знайдено.")
        receptionistId = record["receptionistId"]
        if not isinstance(employees.get(receptionistId), Receptionist):
            raise ValueError(f"Некоректний приймальник замовлення {orderId}.")
        photographerId = record["photographerId"]
        if photographerId is not None and not isinstance(employees.get(photographerId), Photographer):
            raise ValueError(f"Некоректний фотограф замовлення {orderId}.")

        order = Order(
            orderId=orderId,
            service=services[serviceId],
            quantity=record["quantity"],
            desiredDeadline=datetime.fromisoformat(record["desiredDeadline"]),
            isUrgent=record["isUrgent"],
            clientId=clientId,
            receptionistId=receptionistId,
        )
        order.__dict__["_Order__createdAt"] = datetime.fromisoformat(record["createdAt"])
        order.__dict__["_Order__completedAt"] = (
            datetime.fromisoformat(record["completedAt"]) if record["completedAt"] else None
        )
        order.__dict__["_Order__photographerId"] = photographerId
        order.__dict__["_Order__unitPrice"] = Decimal(record["unitPrice"])
        order.__dict__["_Order__basePrice"] = Decimal(record["basePrice"])
        order.__dict__["_Order__totalPrice"] = Decimal(record["totalPrice"])
        try:
            order.__dict__["_Order__status"] = OrderStatus(record["status"])
        except ValueError as error:
            raise ValueError(f"Невідомий статус замовлення {orderId}.") from error

        clients[clientId].addOrder(order)
        orders[orderId] = order
        storage["orders"].append(order)

    for paymentId, record in paymentRecords.items():
        orderId = record["orderId"]
        if orderId not in orders:
            raise ValueError(f"Замовлення {orderId} для платежу {paymentId} не знайдено.")
        payment = Payment(
            paymentId=paymentId,
            orderId=orderId,
            amount=Decimal(record["amount"]),
            paymentMethod=record["paymentMethod"],
        )
        payment.__dict__["_Payment__paymentDate"] = (
            datetime.fromisoformat(record["paymentDate"]) if record["paymentDate"] else None
        )
        payment.__dict__["_Payment__isConfirmed"] = record["isConfirmed"]
        storage["payments"].append(payment)

    for notificationId, record in notificationRecords.items():
        orderId = record["orderId"]
        clientId = record["clientId"]
        if orderId not in orders or clientId not in clients or orders[orderId].clientId != clientId:
            raise ValueError(f"Некоректні зв'язки сповіщення {notificationId}.")
        notification = Notification(
            notificationId=notificationId,
            orderId=orderId,
            clientId=clientId,
            messageText=record["messageText"],
        )
        notification.__dict__["_Notification__createdAt"] = datetime.fromisoformat(
            record["createdAt"]
        )
        notification.__dict__["_Notification__isSent"] = record["isSent"]
        storage["notifications"].append(notification)

    for usageId, record in usageRecords.items():
        orderId = record["orderId"]
        materialId = record["materialId"]
        if orderId not in orders or materialId not in materials:
            raise ValueError(f"Некоректні зв'язки витрати матеріалу {usageId}.")
        storage["usages"].append(MaterialUsage(
            order=orders[orderId],
            material=materials[materialId],
            quantity=Decimal(record["quantity"]),
            usageId=usageId,
            recordedAt=datetime.fromisoformat(record["recordedAt"]),
        ))

    materialNorms = {}
    for serviceIdText, norms in data["materialNorms"].items():
        serviceId = int(serviceIdText)
        if serviceId not in services:
            raise ValueError(f"Послугу {serviceId} для нормативів не знайдено.")
        storageNorms = {}
        for materialId, quantity in norms.items():
            materialId = int(materialId)
            if materialId not in materials:
                raise ValueError(f"Матеріал {materialId} для нормативу не знайдено.")
            storageNorms[materialId] = Decimal(quantity)
        materialNorms[serviceId] = storageNorms

    for orderId, items in data["materialRequirements"].items():
        if orderId not in orders:
            raise ValueError(f"Замовлення {orderId} для нормативів не знайдено.")
        storage["materialRequirements"][orderId] = [
            (materials[item["materialId"]], Decimal(item["quantity"]))
            for item in items
            if item["materialId"] in materials
        ]
        if len(storage["materialRequirements"][orderId]) != len(items):
            raise ValueError(f"Матеріал для вимог замовлення {orderId} не знайдено.")

    for operationId, record in data["usageOperations"].items():
        orderId = record["orderId"]
        materialId = record["materialId"]
        if orderId not in orders or materialId not in materials:
            raise ValueError(f"Некоректні зв'язки операції списання {operationId}.")
        storage["usageOperations"][operationId] = {
            "order": orders[orderId],
            "material": materials[materialId],
            "quantity": Decimal(record["quantity"]),
        }

    MaterialUsage._next_usage_id = max(
        (usage.usageId for usage in storage["usages"]),
        default=0,
    ) + 1

    return storage, materialNorms


def _columnName(field):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", field).lower()


def _tableRows(data):
    for key in RECORD_TABLES:
        if not isinstance(data[key], list):
            raise ValueError(f"Очікується список записів у колекції {key}.")
    for key in ("materialNorms", "materialRequirements", "usageOperations"):
        if not isinstance(data[key], dict):
            raise ValueError(f"Очікується словник у колекції {key}.")

    rows = {
        table: [tuple(record[field] for field in TABLE_FIELDS[table]) for record in data[key]]
        for key, table in RECORD_TABLES.items()
    }
    norms = data["materialNorms"]
    rows["service_norm_sets"] = [(int(serviceId),) for serviceId in norms]
    rows["service_material_norms"] = [
        (int(serviceId), int(materialId), quantity)
        for serviceId, items in norms.items()
        for materialId, quantity in items.items()
    ]
    requirements = data["materialRequirements"]
    if any(not isinstance(items, list) for items in requirements.values()):
        raise ValueError("Потреби замовлення мають бути списком позицій.")
    rows["order_requirement_sets"] = [(orderId,) for orderId in requirements]
    rows["order_material_requirements"] = [
        (orderId, position, item["materialId"], item["quantity"])
        for orderId, items in requirements.items()
        for position, item in enumerate(items)
    ]
    rows["usage_operations"] = [
        (operationId, item["orderId"], item["materialId"], item["quantity"])
        for operationId, item in data["usageOperations"].items()
    ]
    return rows


def _validateRows(rows):
    decimalFields = {"amount", "baseTariff", "stockQuantity", "minStock", "unitPrice", "basePrice", "totalPrice"}
    nullableFields = {"photographerId", "completedAt", "paymentDate"}
    roles = {row[0]: row[1] for row in rows["employees"]}
    orderClients = {row[0]: row[1] for row in rows["orders"]}

    for table, fields in TABLE_FIELDS.items():
        for row in rows[table]:
            for field, value in zip(fields, row):
                if value is None and field in nullableFields:
                    continue
                if field in BOOLEAN_FIELDS:
                    expectedType = bool
                elif field.endswith("Id") and field not in ("orderId", "operationId"):
                    expectedType = int
                elif field == "position" or (table == "orders" and field == "quantity"):
                    expectedType = int
                else:
                    expectedType = str
                if type(value) is not expectedType:
                    raise ValueError(f"Некоректний тип поля {table}.{field}.")
                if field.endswith("Id") and (value <= 0 if expectedType is int else not value.strip()):
                    raise ValueError(f"Некоректний ідентифікатор у {table}.{field}.")
                if field in decimalFields or (field == "quantity" and table != "orders"):
                    quantity = Decimal(value)
                    allowsZero = field in {"stockQuantity", "minStock", "basePrice", "totalPrice"}
                    if not quantity.is_finite() or quantity < 0 or (not allowsZero and quantity == 0):
                        raise ValueError(f"Некоректне десяткове значення у {table}.{field}.")

    for orderId, _, _, receptionistId, photographerId, *_ in rows["orders"]:
        if roles.get(receptionistId) != "Receptionist":
            raise ValueError(f"Некоректний приймальник замовлення {orderId}.")
        if photographerId is not None and roles.get(photographerId) != "Photographer":
            raise ValueError(f"Некоректний фотограф замовлення {orderId}.")
    for _, orderId, clientId, *_ in rows["notifications"]:
        if orderClients.get(orderId) != clientId:
            raise ValueError(f"Некоректний отримувач сповіщення замовлення {orderId}.")


def _readData(connection):
    records = {}
    for table, fields in TABLE_FIELDS.items():
        columns = ", ".join(map(_columnName, fields))
        order = "order_id, position" if table == "order_material_requirements" else "rowid"
        records[table] = [
            {field: bool(value) if field in BOOLEAN_FIELDS else value for field, value in zip(fields, row)}
            for row in connection.execute(f"SELECT {columns} FROM {table} ORDER BY {order}")
        ]

    data = {key: records[table] for key, table in RECORD_TABLES.items()}
    norms = {str(row["serviceId"]): {} for row in records["service_norm_sets"]}
    for row in records["service_material_norms"]:
        norms[str(row["serviceId"])][str(row["materialId"])] = row["quantity"]
    data["materialNorms"] = norms

    requirements = {row["orderId"]: [] for row in records["order_requirement_sets"]}
    for row in records["order_material_requirements"]:
        requirements[row["orderId"]].append({"materialId": row["materialId"], "quantity": row["quantity"]})
    data["materialRequirements"] = requirements
    data["usageOperations"] = {row.pop("operationId"): row for row in records["usage_operations"]}
    return data


@contextmanager
def _connect(path, mode):
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


def _writeRows(connection, rows):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for table in reversed(TABLE_FIELDS):
            connection.execute(f"DELETE FROM {table}")
        for table, fields in TABLE_FIELDS.items():
            columns = ", ".join(map(_columnName, fields))
            placeholders = ", ".join("?" for _ in fields)
            connection.executemany(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", rows[table])


def _loadDatabase(path):
    with _connect(path, "ro") as connection, connection:
        connection.execute("BEGIN")
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Перевірка цілісності SQLite виявила помилки.")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("У базі даних є порушення зовнішніх ключів.")
        data = _readData(connection)
        _validateRows(_tableRows(data))
        return deserializeData(data)


def _createDatabase(path, rows, verifyImport=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = mkstemp(prefix=f"{path.name}.migration-", suffix=".tmp", dir=path.parent)
    temporaryPath = Path(name)
    try:
        os.close(descriptor)
        with _connect(temporaryPath, "rw") as connection:
            connection.executescript(SCHEMA)
            _writeRows(connection, rows)
        if verifyImport:
            restored = _loadDatabase(temporaryPath)
            restoredRows = _tableRows(serializeData(*restored))
            if any(set(rows[table]) != set(restoredRows[table]) for table in TABLE_FIELDS):
                raise ValueError("Імпортовані дані відрізняються від початкового JSON.")
        # Файл публікується атомарно, а наявна робоча база захищена від заміни.
        os.link(temporaryPath, path)
    finally:
        temporaryPath.unlink(missing_ok=True)


def _uniqueJsonObject(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON містить повторюваний ключ.")
        result[key] = value
    return result


def saveData(storage, materialNorms, filePath=DATA_FILE):
    path = Path(filePath)
    try:
        rows = _tableRows(serializeData(storage, materialNorms))
        _validateRows(rows)
        if path.exists():
            with _connect(path, "rw") as connection:
                _writeRows(connection, rows)
        else:
            _createDatabase(path, rows)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, InvalidOperation) as error:
        raise SaveError(f"Не вдалося зберегти дані: {error}") from error


def loadData(filePath=DATA_FILE):
    path = Path(filePath)
    try:
        if not path.exists():
            legacyPath = path.with_suffix(".json")
            if not legacyPath.exists():
                return None
            with legacyPath.open("r", encoding="utf-8") as file:
                data = json.load(file, object_pairs_hook=_uniqueJsonObject)
            if not isinstance(data, dict):
                raise ValueError("Корінь JSON має бути об'єктом.")
            rows = _tableRows(data)
            _validateRows(rows)
            try:
                _createDatabase(path, rows, verifyImport=True)
            except FileExistsError:
                # Інший запуск уже створив робочу базу.
                pass
        return _loadDatabase(path)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError, InvalidOperation) as error:
        raise RuntimeError(f"Не вдалося завантажити дані: {error}") from error
