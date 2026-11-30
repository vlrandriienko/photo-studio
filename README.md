# Photostudio Management System

Система управління роботою фотостудії.


## Структура проекту
photo-studio/

    photostudio/
        employees/
            employee.py           # Аня
            receptionist.py       # Аня
            photographer.py       # Аня
            administrator.py      # Аня
            client.py             # Віталіна

        orders/
            order.py              # Юля
            service.py            # Юля
            payment.py            # Юля
            notification.py       # Юля
        inventory/
            photo_material.py     # Віталіна
            material_usage.py     # Віталіна
            daily_report.py       # Віталіна
        studio.py                  # Лєра
        storage.py                 # Лєра
    tests/
        test_employees.py         # Аня
        test_orders.py            # Юля
        test_inventory.py         # Віталіна
        test_integration.py       # Лєра
        test_smoke.py             # Лєра
        test_load_stress.py       # Віталіна
        test_paths.py             # Юля
    main.py                       # Лєра
    seed_demo.py                  # розширення демонстраційних даних
    data/
        studio_data.json          # вихідні дані для одноразового імпорту
        studio_data.sqlite3       # локальна база SQLite
    requirements.txt
    README.md
    .gitignore

## Запуск програми

Проєкт використовує Python 3.11.9 і SQLite 3.45.1 через стандартний модуль `sqlite3`.

```sh
python main.py
```

Програма зберігає дані в `data/studio_data.sqlite3`. Під час першого запуску вона автоматично створює базу та імпортує `data/studio_data.json`, якщо робочої бази ще немає. Початковий JSON залишається вихідною копією. Якщо обидва файли відсутні, програма починає з порожнього стану й створює базу під час першого збереження.

Відкрийте `data/studio_data.sqlite3` у DB Browser for SQLite через **Open Database**. Вкладка **Database Structure** показує таблиці й ключі, **Browse Data** дає змогу переглядати дані, а **Execute SQL** — виконувати запити. Запускайте один екземпляр консолі. Під час його роботи переглядайте базу в DB Browser, а для редагування спочатку закрийте консоль.

## Дані для демонстрації

Із закритою консоллю виконайте команду з кореня проєкту.

```sh
python seed_demo.py
python main.py
```

Скрипт доповнює вихідну демонстраційну базу до 10 клієнтів і 30 замовлень. Дати нових замовлень охоплюють поточний день і 13 попередніх. Повторний запуск пропускає вже доданий набір. Для окремої копії, яку можна відкрити в DB Browser, використайте `python seed_demo.py --database demo.sqlite3`. База зі сторонніми змінами захищена від перезапису.

## Запуск тестів

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```
