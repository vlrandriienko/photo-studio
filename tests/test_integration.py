from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
from shutil import copyfile
import sqlite3

import pytest

import main
import photostudio.studio as studio_module
from photostudio.employees.administrator import Administrator
from photostudio.employees.client import Client
from photostudio.employees.photographer import Photographer
from photostudio.employees.receptionist import Receptionist
from photostudio.inventory.material_usage import MaterialUsage
from photostudio.inventory.photo_material import PhotoMaterial
from photostudio.orders.order import OrderStatus
from photostudio.orders.service import Service
from photostudio.storage import SaveError, loadData, serializeData
from photostudio.studio import Studio


@pytest.fixture
def studio(tmp_path):
    studio = Studio(tmp_path / "studio_data.sqlite3")
    studio.addEmployee(Receptionist(1, "Олена Приймальник", "reception", "1234", "0501111111", studio.storage))
    studio.addEmployee(Photographer(2, "Петро Фотограф", "photo", "1234", "0502222222", studio.storage))
    studio.addEmployee(Administrator(3, "Ірина Адміністратор", "admin", "1234", "0503333333", studio.storage))

    studio.addClient(Client(1, "Анна", "Клименко", "0671111111"))
    studio.addClient(Client(2, "Богдан", "Шевченко", "0672222222"))

    studio.addService(Service(1, "Друк фото", "10.00", "шт.", requiresMaterials=True))
    studio.addService(Service(2, "Реставрація фото", "200.00", "шт.", requiresMaterials=True))

    studio.addMaterial(PhotoMaterial(1, "Фотопапір", 100, "шт.", 10))
    studio.addMaterial(PhotoMaterial(2, "Чернила", 80, "мл.", 10))

    studio.setMaterialNorm(1, 1, 2)
    studio.setMaterialNorm(1, 2, 1)
    studio.setMaterialNorm(2, 1, 1)
    studio.setMaterialNorm(2, 2, 3)
    return studio


def create_test_order(studio, *, client_id=1, service_id=1, quantity=3, urgent=False, deadline=None):
    if deadline is None:
        deadline = datetime(2030, 1, 1, 12)
    return studio.createOrder(1, client_id, service_id, quantity, deadline, urgent)


def start_and_finish_order(studio, order, operation_prefix="integration"):
    assert studio.startOrder(2, order.orderId) is True
    for material, required_quantity in studio.storage["materialRequirements"][order.orderId]:
        operation_id = f"{operation_prefix}-{order.orderId}-{material.materialId}"
        assert studio.registerMaterialUsage(
            2, order.orderId, material.materialId, required_quantity, operation_id
        ) is True
    assert studio.completeOrder(2, order.orderId) is True
    return order


def test_client_menu_uses_id_and_shows_only_own_data(studio, tmp_path, monkeypatch, capsys):
    first = create_test_order(studio)
    second = create_test_order(studio)
    foreign = create_test_order(studio, client_id=2)
    start_and_finish_order(studio, second, "client-own")
    start_and_finish_order(studio, foreign, "client-foreign")

    database = tmp_path / "studio_data.sqlite3"
    legacy = database.with_suffix(".json")
    data_with_password = serializeData(studio.storage, studio.materialNorms)
    data_with_password['clients'][0]['passwordHash'] = 'old-hash'
    legacy.write_text(json.dumps(data_with_password), encoding='utf-8')
    monkeypatch.setattr(studio_module, 'DATA_FILE', database)

    answers = iter([
        '2', '0',                            # Назад із введення ID
        '2', '99',                           # Невідомий клієнт
        '1', 'reception', '0',               # Назад із введення пароля працівника
        '1', 'reception', '1234',
        '1', 'Скасований', '0',              # Скасування реєстрації
        '1', 'Іван', 'Бондар', '0501112233',  # Реєстрація без пароля
        '0',                                 # Повернення до головного меню
        '2', '1', '1', '0',                  # Сповіщення та повернення в меню клієнта
        '2', '9', '2', '0', '0',             # Статус, список замовлень, меню клієнта
        '0',                                 # Повернення до головного меню
        '2', '3', '2', '0', '0',             # Клієнт без замовлень
        '0',
    ])

    def enter_answer(prompt):
        answer = next(answers)
        print(f'{prompt}{answer}')
        return answer

    monkeypatch.setattr('builtins.input', enter_answer)

    main.main()

    output = capsys.readouterr().out
    assert '1. Вхід працівника' in output
    assert '2. Вхід клієнта' in output
    assert output.count('Клієнта не знайдено.') == 1
    assert output.count('========== КЛІЄНТ ==========') == 5
    assert output.count('Ваші замовлення:') == 3
    assert f'1. {first.orderId} |' in output
    assert f'2. {second.orderId} |' in output
    assert '0. Повернутися назад\nНомер у списку: ' in output
    assert '0. Повернутися назад\nПароль: ' in output
    assert 'У вас ще немає замовлень.\n0. Повернутися назад\n' in output
    assert 'Оберіть замовлення зі списку.' in output
    assert f'Статус замовлення {second.orderId}: {OrderStatus.ready.value}' in output
    assert f'Статус замовлення {first.orderId}:' not in output
    assert foreign.orderId not in output
    own_notice = studio.storage['notifications'][0]
    assert own_notice.messageText in output
    assert studio.storage['notifications'][1].messageText not in output

    restored, _ = loadData(database)
    assert [client.firstName for client in restored['clients']] == ['Анна', 'Богдан', 'Іван']
    with closing(sqlite3.connect(database)) as connection:
        assert [column[1] for column in connection.execute('PRAGMA table_info(clients)')] == [
            'client_id', 'first_name', 'last_name', 'phone',
        ]
    assert json.loads(legacy.read_text(encoding='utf-8')) == data_with_password


def test_admin_can_cancel_form_and_enter_zero_stock(studio, monkeypatch, capsys):
    answers = iter([
        '2', 'Скасований матеріал', '1', 'шт.', '0',
        '2', 'Новий матеріал', '0.0', 'шт.', '0.0',
        '1', '0',
        '0',
    ])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    monkeypatch.setattr(studio, 'save', lambda: None)

    main.administrator_menu(studio, studio.getEmployee(3))

    assert [material.name for material in studio.storage['materials']] == [
        'Фотопапір', 'Чернила', 'Новий матеріал',
    ]
    material = studio.getMaterial(3)
    assert material.getStockQuantity() == material.minStock == 0
    assert '0. Повернутися назад' in capsys.readouterr().out


def test_full_order_workflow(studio):
    order = create_test_order(studio, urgent=True)

    assert order.getStatus() == OrderStatus.accepted
    assert order.getTotalPrice() == Decimal("37.50")
    assert studio.getClient(1).getOrders() == [order]
    assert studio.storage["orders"] == [order]

    assert studio.startOrder(2, order.orderId) is True
    assert order.getStatus() == OrderStatus.inProgress
    assert studio.registerMaterialUsage(2, order.orderId, 1, 6, "full-paper") is True
    assert studio.registerMaterialUsage(2, order.orderId, 2, 3, "full-ink") is True
    assert studio.getMaterial(1).getStockQuantity() == Decimal("94")
    assert studio.getMaterial(2).getStockQuantity() == Decimal("77")

    assert studio.completeOrder(2, order.orderId) is True
    assert order.getStatus() == OrderStatus.ready
    assert order.completedAt is not None
    assert len(studio.storage["usages"]) == 2

    notification = studio.storage["notifications"][0]
    assert notification.clientId == 1
    assert notification.orderId == order.orderId
    assert notification.getStatus() is True

    assert studio.recordPayment(1, order.orderId, "37.50", "Картка") is True
    assert len(studio.storage["payments"]) == 1
    assert studio.issueOrder(1, order.orderId) is True
    assert order.getStatus() == OrderStatus.issued

    report = studio.generateDailyReport(3, order.completedAt.date())
    assert report.completedOrders == 1
    assert report.totalRevenue == Decimal("37.50")
    assert report.materialSummary == {"Фотопапір": Decimal("6"), "Чернила": Decimal("3")}


def test_material_shortage_and_replenishment(studio):
    order = create_test_order(studio, quantity=60)

    assert studio.startOrder(2, order.orderId) is False
    assert order.getStatus() == OrderStatus.awaitingMaterials
    assert studio.getMaterial(1).getStockQuantity() == Decimal("100")
    assert studio.getMaterial(2).getStockQuantity() == Decimal("80")
    assert len(studio.storage["usages"]) == 0

    assert studio.replenishMaterial(3, 1, 30) is True
    assert studio.replenishMaterial(3, 2, 10) is True
    assert studio.startOrder(2, order.orderId) is True
    assert order.getStatus() == OrderStatus.inProgress

    assert studio.registerMaterialUsage(2, order.orderId, 1, 120, "shortage-paper") is True
    assert studio.registerMaterialUsage(2, order.orderId, 2, 60, "shortage-ink") is True
    assert studio.completeOrder(2, order.orderId) is True
    assert order.getStatus() == OrderStatus.ready
    assert studio.getMaterial(1).getStockQuantity() == Decimal("10")
    assert studio.getMaterial(2).getStockQuantity() == Decimal("30")
    assert len(studio.storage["usages"]) == 2


def test_notification_integration(studio):
    order = create_test_order(studio, client_id=2)

    assert studio.startOrder(2, order.orderId) is True
    assert studio.completeOrder(2, order.orderId) is False
    assert studio.storage["notifications"] == []

    assert studio.registerMaterialUsage(2, order.orderId, 1, 6, "notify-paper") is True
    assert studio.registerMaterialUsage(2, order.orderId, 2, 3, "notify-ink") is True
    assert studio.completeOrder(2, order.orderId) is True

    assert len(studio.storage["notifications"]) == 1
    notification = studio.storage["notifications"][0]
    assert notification.orderId == order.orderId
    assert notification.clientId == 2
    assert notification.getStatus() is True
    assert order.orderId in notification.messageText
    assert studio.completeOrder(2, order.orderId) is False
    assert len(studio.storage["notifications"]) == 1


def test_payment_and_issue_integration(studio):
    order = create_test_order(studio)

    assert studio.recordPayment(1, order.orderId, "30.00", "Готівка") is False
    assert studio.issueOrder(1, order.orderId) is False
    assert studio.storage["payments"] == []

    start_and_finish_order(studio, order)

    assert studio.recordPayment(1, order.orderId, "29.99", "Готівка") is False
    assert studio.issueOrder(1, order.orderId) is False
    assert studio.recordPayment(1, order.orderId, "30.00", "Картка") is True
    assert studio.recordPayment(1, order.orderId, "30.00", "Картка") is False
    assert len(studio.storage["payments"]) == 1

    assert studio.issueOrder(1, order.orderId) is True
    assert studio.issueOrder(1, order.orderId) is False
    assert order.getStatus() == OrderStatus.issued


def test_daily_report_integration(studio):
    previous_day = datetime(2030, 11, 25, 10)
    report_day = datetime(2030, 11, 26, 10)

    first = create_test_order(studio, client_id=1, quantity=2)
    start_and_finish_order(studio, first, "report-first")
    assert studio.recordPayment(1, first.orderId, "20.00", "Картка") is True

    second = create_test_order(
        studio,
        client_id=2,
        service_id=2,
        quantity=1,
        deadline=report_day,
    )
    start_and_finish_order(studio, second, "report-second")
    assert studio.recordPayment(1, second.orderId, "200.00", "Готівка") is True

    first_completed = previous_day.replace(hour=15)
    second_completed = report_day.replace(hour=15)
    first_payment = report_day.replace(hour=11)
    second_payment = report_day.replace(hour=16)

    first.__dict__["_Order__completedAt"] = first_completed
    second.__dict__["_Order__completedAt"] = second_completed
    studio.storage["payments"][0].__dict__["_Payment__paymentDate"] = first_payment
    studio.storage["payments"][1].__dict__["_Payment__paymentDate"] = second_payment

    for usage in studio.storage["usages"][:2]:
        usage.__dict__["_MaterialUsage__recordedAt"] = first_completed
    for usage in studio.storage["usages"][2:]:
        usage.__dict__["_MaterialUsage__recordedAt"] = second_completed

    previous_day_report = studio.generateDailyReport(3, previous_day.date())
    assert previous_day_report.completedOrders == 1
    assert previous_day_report.totalRevenue == Decimal("0")
    assert previous_day_report.materialSummary == {
        "Фотопапір": Decimal("4"),
        "Чернила": Decimal("2"),
    }

    report_day_report = studio.generateDailyReport(3, report_day.date())
    assert report_day_report.completedOrders == 1
    assert report_day_report.totalRevenue == Decimal("220.00")
    assert report_day_report.materialSummary == {
        "Фотопапір": Decimal("1"),
        "Чернила": Decimal("3"),
    }


def test_save_load_integration(studio, tmp_path):
    order = create_test_order(studio, client_id=2, quantity=4)
    start_and_finish_order(studio, order, "save-load")
    assert studio.recordPayment(1, order.orderId, "40.00", "Картка") is True
    assert studio.issueOrder(1, order.orderId) is True

    data_file = tmp_path / "studio_data.sqlite3"
    studio.getService(1).updatePrice(Decimal("99.1234"))

    studio.save()
    assert data_file.exists()

    restored = Studio(data_file)
    restored.load()

    restored_order = restored.getOrder(order.orderId)
    assert restored_order is not None
    assert restored_order.getStatus() == OrderStatus.issued
    assert restored_order.quantity == 4
    assert restored_order.clientId == 2
    assert restored_order.photographerId == 2
    assert restored_order.getTotalPrice() == Decimal("40.00")
    assert restored_order.service is restored.getService(1)
    assert restored_order.service.getTariff() == Decimal("99.1234")

    assert len(restored.storage["clients"]) == 2
    assert len(restored.storage["orders"]) == 1
    assert len(restored.storage["materials"]) == 2
    assert len(restored.storage["payments"]) == 1
    assert len(restored.storage["usages"]) == 2
    assert restored_order in restored.getClient(2).getOrders()
    assert restored.materialNorms == studio.materialNorms
    restored_operations = {
        operation_id: (
            operation["order"].orderId,
            operation["material"].materialId,
            operation["quantity"],
        )
        for operation_id, operation in restored.storage["usageOperations"].items()
    }
    original_operations = {
        operation_id: (
            operation["order"].orderId,
            operation["material"].materialId,
            operation["quantity"],
        )
        for operation_id, operation in studio.storage["usageOperations"].items()
    }
    assert restored_operations == original_operations

    restored_payment = restored.storage["payments"][0]
    assert restored_payment.orderId == restored_order.orderId
    assert restored_payment.isPaid() is True
    assert restored.storage["usages"][0].order is restored_order

    stock_before_duplicate = restored.getMaterial(1).getStockQuantity()
    usage_count_before_duplicate = len(restored.storage["usages"])
    operation_count_before_duplicate = len(restored.storage["usageOperations"])
    assert restored.registerMaterialUsage(
        2,
        restored_order.orderId,
        1,
        8,
        "save-load-ORD001-1",
    ) is True
    assert restored.getMaterial(1).getStockQuantity() == stock_before_duplicate
    assert len(restored.storage["usages"]) == usage_count_before_duplicate
    assert len(restored.storage["usageOperations"]) == operation_count_before_duplicate


def test_imports_demo_data_only_once(tmp_path):
    source = Path(__file__).resolve().parents[1] / "data" / "studio_data.json"
    legacy = tmp_path / source.name
    copyfile(source, legacy)
    database = legacy.with_suffix(".sqlite3")
    expected = json.loads(legacy.read_text(encoding="utf-8"))

    studio = Studio(database)
    studio.load()
    assert serializeData(studio.storage, studio.materialNorms) == expected
    assert studio.generateOrderId() == "ORD011"
    assert MaterialUsage._next_usage_id == max(usage["usageId"] for usage in expected["usages"]) + 1
    assert studio.materialNorms[4] == {}
    assert studio.storage["materialRequirements"]["ORD006"] == []
    assert legacy.read_bytes() == source.read_bytes()

    studio.getMaterial(1).replenish(1)
    studio.save()
    restored, _ = loadData(database)
    assert restored["materials"][0].getStockQuantity() == studio.getMaterial(1).getStockQuantity()
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    database.write_bytes(b"damaged database")
    with pytest.raises(RuntimeError, match="Не вдалося завантажити дані"):
        loadData(database)
    assert database.read_bytes() == b"damaged database"


def test_failed_import_leaves_no_database(studio, tmp_path):
    create_test_order(studio)
    data = serializeData(studio.storage, studio.materialNorms)
    data["orders"][0]["createdAt"] = "invalid timestamp"
    legacy = tmp_path / "studio_data.json"
    legacy.write_text(json.dumps(data), encoding="utf-8")
    database = legacy.with_suffix(".sqlite3")

    with pytest.raises(RuntimeError, match="Не вдалося завантажити дані"):
        loadData(database)

    assert list(tmp_path.iterdir()) == [legacy]
    assert json.loads(legacy.read_text(encoding="utf-8")) == data


def test_preserves_empty_missing_and_repeated_requirements(studio, tmp_path):
    empty = create_test_order(studio)
    missing = create_test_order(studio)
    repeated = create_test_order(studio)
    paper = studio.getMaterial(1)
    studio.materialNorms[1] = {}
    del studio.materialNorms[2]
    studio.storage["materialRequirements"][empty.orderId] = []
    del studio.storage["materialRequirements"][missing.orderId]
    studio.storage["materialRequirements"][repeated.orderId] = [(paper, Decimal("4.00001")), (paper, Decimal("2"))]
    studio.save()

    restored = Studio(tmp_path / "studio_data.sqlite3")
    restored.load()
    assert restored.materialNorms == {1: {}}
    requirements = restored.storage["materialRequirements"]
    assert requirements[empty.orderId] == []
    assert missing.orderId not in requirements
    assert requirements[repeated.orderId] == [
        (restored.getMaterial(1), Decimal("4.00001")),
        (restored.getMaterial(1), Decimal("2")),
    ]


def test_rolls_back_snapshot_if_a_foreign_key_fails(studio, tmp_path):
    order = create_test_order(studio)
    studio.save()
    database = tmp_path / "studio_data.sqlite3"
    original = serializeData(studio.storage, studio.materialNorms)
    studio.getMaterial(1).replenish(50)
    studio.storage["usageOperations"]["invalid"] = {
        "order": order,
        "material": PhotoMaterial(99, "Відсутній матеріал", 0, "шт."),
        "quantity": Decimal("1"),
    }

    with pytest.raises(SaveError) as error:
        studio.save()
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert error.value.__cause__.sqlite_errorname == "SQLITE_CONSTRAINT_FOREIGNKEY"
    assert serializeData(*loadData(database)) == original


def test_console_recovers_saved_state_after_write_error(studio, tmp_path, monkeypatch, capsys):
    studio.save()
    database = tmp_path / "studio_data.sqlite3"
    monkeypatch.setattr(studio_module, "DATA_FILE", database)
    save_data = studio_module.saveData

    def fail_once(storage, norms, path):
        monkeypatch.setattr(studio_module, "saveData", save_data)
        raise SaveError("Тестова помилка запису")

    monkeypatch.setattr(studio_module, "saveData", fail_once)
    answers = iter(["1", "reception", "1234", "1", "Новий", "Клієнт", "0501234567", "0"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    main.main()

    output = capsys.readouterr().out
    assert "Тестова помилка запису" in output
    assert "Відновлено останній збережений стан." in output
    assert "Клієнта зареєстровано" not in output
    restored, _ = loadData(database)
    assert [client.clientId for client in restored["clients"]] == [1, 2]
