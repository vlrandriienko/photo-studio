from hashlib import pbkdf2_hmac
from hmac import compare_digest
from re import fullmatch
from secrets import token_bytes
from typing import Any, List


PASSWORD_ITERATIONS = 600_000


class Client:
    def __init__(self, clientId: int, firstName: str, lastName: str, phone: str, *,
                 passwordHash: str | None = None):
        if type(clientId) is not int or clientId <= 0:
            raise ValueError("Ідентифікатор клієнта має бути додатним цілим числом.")
        for field in (firstName, lastName, phone):
            if not isinstance(field, str) or not field.strip():
                raise ValueError("Дані клієнта мають бути непорожніми рядками.")

        self.__clientId = clientId
        self.__firstName = firstName.strip()
        self.__lastName = lastName.strip()
        self.__phone = phone.strip()
        self.__orders: List[Any] = []
        if passwordHash is not None and (
            not isinstance(passwordHash, str)
            or fullmatch(r'[0-9a-f]{32}:[0-9a-f]{64}', passwordHash) is None
        ):
            raise ValueError("Некоректний хеш пароля клієнта.")
        self.__passwordHash = passwordHash

    @property
    def clientId(self) -> int:
        return self.__clientId

    @property
    def firstName(self) -> str:
        return self.__firstName

    @property
    def lastName(self) -> str:
        return self.__lastName

    @property
    def phone(self) -> str:
        return self.__phone

    def getPasswordHash(self) -> str | None:
        return self.__passwordHash

    def setPassword(self, password: str | None) -> None:
        if password is None:
            self.__passwordHash = None
            return
        if not isinstance(password, str) or not password.strip() or len(password) < 4:
            raise ValueError("Пароль клієнта має містити щонайменше 4 символи.")
        salt = token_bytes(16)
        digest = pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PASSWORD_ITERATIONS)
        self.__passwordHash = f'{salt.hex()}:{digest.hex()}'

    def verifyPassword(self, password: str) -> bool:
        if self.__passwordHash is None or not isinstance(password, str):
            return False
        salt, expected = self.__passwordHash.split(':')
        digest = pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), PASSWORD_ITERATIONS)
        return compare_digest(digest.hex(), expected)

    def addOrder(self, order: Any) -> bool:
        if order is None or order in self.__orders:
            return False
        self.__orders.append(order)
        return True

    def getOrders(self) -> List[Any]:
        return list(self.__orders)

    def getOrderStatus(self, order: Any) -> Any:
        if order not in self.__orders:
            return None
        return order.getStatus()
