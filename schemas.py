# schemas.py
import ipaddress
from datetime import date, datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from helpers.printer_drivers import get_printer_driver, printer_types

# ---------- Цех ----------


class WorkshopBase(BaseModel):
    """Базовая схема цеха"""

    name: str = Field(..., max_length=50, description='Наименование')


class WorkshopCreate(WorkshopBase):
    """Создание цеха"""

    pass


class WorkshopUpdate(BaseModel):
    """Обновление наименования"""

    name: Optional[str] = Field(None, max_length=50, description='Наименование')


class WorkshopInDBBase(WorkshopBase):
    """Схема с полями из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class WorkshopResponse(WorkshopInDBBase):
    """Схема ответа для цеха (без вложенных объектов)"""

    pass


# ---------- Линия ----------


class LineBase(BaseModel):
    """Базовая схема линии"""

    workshop_id: UUID = Field(..., description='UUID цеха')
    name: str = Field(..., max_length=50, description='Наименование')


class LineCreate(LineBase):
    """Создание линии"""

    pass


class LineUpdate(BaseModel):
    """Обновление линии"""

    workshop_id: Optional[UUID] = Field(None, description='UUID цеха')
    name: Optional[str] = Field(None, max_length=50, description='Наименование')


class LineInDBBase(LineBase):
    """Схема линии из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class LineResponse(LineInDBBase):
    """Линии с вложенным цехом"""

    workshop: Optional[WorkshopResponse] = Field(None, description='Цех линии')


# ---------- Принтер ----------
# Список поддерживаемых типов формируется из реестра драйверов
# (helpers/printer_drivers.py) — новый драйвер автоматически попадает сюда.
PRINTER_TYPES = tuple(t['key'] for t in printer_types())


class PrinterBase(BaseModel):
    """Базовая схема принтера"""

    line_id: UUID = Field(..., description='UUID линии')
    name: str = Field(..., max_length=50, description='Наименование')
    ip_address: str = Field(..., max_length=45, description='IP-адрес')
    port_address: int = Field(9100, ge=1, le=65535, description='Порт')
    printer_type: str = Field('zebra', description=f'Тип принтера ({"/".join(PRINTER_TYPES)})')
    buffer_limit: int = Field(25, ge=1, le=5000, description='Макс. этикеток в очереди принтера')
    batch_size: int = Field(5, ge=1, le=500, description='Отправка пачками по N этикеток')

    @field_validator('ip_address')
    @classmethod
    def validate_ip_address(cls, v: str):
        """Валидация IP-адреса"""
        try:
            ipaddress.ip_address(v)
        except ValueError:
            raise ValueError('Некорректный IP-адрес')
        return v

    @field_validator('printer_type')
    @classmethod
    def validate_printer_type(cls, v: str):
        """Валидация типа принтера по реестру драйверов"""
        v = (v or 'zebra').strip().lower()
        if get_printer_driver(v) is None:
            raise ValueError(f'Тип принтера должен быть одним из: {", ".join(PRINTER_TYPES)}')
        return v


class PrinterCreate(PrinterBase):
    """Добавление принтера"""

    pass


class PrinterUpdate(BaseModel):
    """Обновление принтера"""

    line_id: Optional[UUID] = Field(None, description='UUID линии')
    name: Optional[str] = Field(None, max_length=50, description='Наименование')
    ip_address: str = Field(None, description='IP-адрес')
    port_address: Optional[int] = Field(None, ge=1, le=65535, description='Порт')
    printer_type: Optional[str] = Field(None, description=f'Тип принтера ({"/".join(PRINTER_TYPES)})')
    buffer_limit: Optional[int] = Field(None, ge=1, le=5000, description='Макс. этикеток в очереди принтера')
    batch_size: Optional[int] = Field(None, ge=1, le=500, description='Отправка пачками по N этикеток')

    @field_validator('ip_address')
    @classmethod
    def validate_ip_address(cls, v: str):
        """Валидация IP-адреса"""
        try:
            ipaddress.ip_address(v)
        except ValueError:
            raise ValueError('Некорректный IP-адрес')
        return v

    @field_validator('printer_type')
    @classmethod
    def validate_printer_type(cls, v: str):
        """Валидация типа принтера по реестру драйверов"""
        if v is None:
            return v
        v = v.strip().lower()
        if get_printer_driver(v) is None:
            raise ValueError(f'Тип принтера должен быть одним из: {", ".join(PRINTER_TYPES)}')
        return v


class PrinterInDBBase(PrinterBase):
    """Схема принтера из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class PrinterResponse(PrinterInDBBase):
    """Ответ по принтеру с вложенной линией"""

    line: Optional[LineResponse] = Field(None, description='Линия принтера')


# ---------- Роль ----------


class RoleBase(BaseModel):
    """Базовая схема роли"""

    name: str = Field(..., max_length=50, description='Наименование')
    description: Optional[str] = Field(None, max_length=200, description='Описание')
    is_admin: bool = Field(False, description='Является админом')
    is_editor: bool = Field(False, description='Является редактором')


class RoleCreate(RoleBase):
    """Создание роли"""

    pass


class RoleUpdate(BaseModel):
    """Обновление роли"""

    name: Optional[str] = Field(None, max_length=50, description='Наименование')
    description: Optional[str] = Field(None, max_length=200, description='Описание')
    is_admin: Optional[bool] = Field(None, description='Является админом')
    is_editor: Optional[bool] = Field(None, description='Является редактором')


class RoleInDBBase(RoleBase):
    """Схема роли из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class RoleResponse(RoleInDBBase):
    """Ответ по роли"""

    pass


# ---------- Пользователь ----------


class UserBase(BaseModel):
    """Схема пользователя"""

    login: str = Field(..., max_length=100, description='Логин')
    email: Optional[str] = Field(None, max_length=100, description='E-mail')
    is_active: bool = Field(True, description='Активен')


class UserCreate(UserBase):
    """Создание пользователя"""

    password: str = Field(..., min_length=8, max_length=255, description='Пароль (минимум 8 символов)')
    role_id: UUID = Field(..., description='Роль')


class UserUpdate(BaseModel):
    """Обновление пользователя"""

    login: Optional[str] = Field(None, max_length=100, description='Логин')
    email: Optional[str] = Field(None, max_length=100, description='E-mail')
    password: Optional[str] = Field(None, max_length=255, description='Хэш пароля')
    role_id: Optional[UUID] = Field(None, description='Роль')
    is_active: Optional[bool] = Field(None, description='Активен')


class UserInDBBase(UserBase):
    """Схема пользователя из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')
    role_id: UUID = Field(..., description='Роль')
    password: str = Field(..., description='Хэш пароля')

    model_config = ConfigDict(from_attributes=True)


class UserResponse(UserInDBBase):
    """Ответ по пользователю"""

    role: Optional[RoleResponse] = Field(None, description='Роль')
    password: str = Field(..., exclude=True, description='Хэш пароля')

    model_config = ConfigDict(from_attributes=True)


# ---------- Продукт ----------


class ProductBase(BaseModel):
    """Схема продукта"""

    article: str = Field(..., max_length=50, description='Артикул (текущий код 1С)')
    name: str = Field(..., max_length=200, description='Наименование')
    gtin: str = Field(..., max_length=50, description='GTIN групповой упаковки')
    gtin_unit: Optional[str] = Field(None, max_length=50, description='GTIN единицы продукции (для УИП/DataMatrix)')
    external_uuid: Optional[str] = Field(
        None, max_length=100, description='UUID продукта во внешнем сервисе кодов (для DataMatrix)'
    )
    other_codes_1c: Optional[str] = Field(None, description='Другие коды 1C')
    date_expiration: int = Field(..., ge=0, description='Срок годности в днях')


class ProductCreate(ProductBase):
    """Создание продукта"""

    pass


class ProductUpdate(BaseModel):
    """Обновление продукта"""

    article: Optional[str] = Field(None, max_length=50, description='Артикул (текущий код 1С)')
    name: Optional[str] = Field(None, max_length=200, description='Наименование')
    gtin: Optional[str] = Field(None, max_length=50, description='GTIN групповой упаковки')
    gtin_unit: Optional[str] = Field(None, max_length=50, description='GTIN единицы продукции (для УИП/DataMatrix)')
    external_uuid: Optional[str] = Field(
        None, max_length=100, description='UUID продукта во внешнем сервисе кодов (для DataMatrix)'
    )
    other_codes_1c: Optional[str] = Field(None, description='Другие коды 1C')
    date_expiration: Optional[int] = Field(None, ge=0, description='Срок годности в днях')


class ProductInDBBase(ProductBase):
    """Схема продукта из БД"""

    id: UUID
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class ProductResponse(ProductInDBBase):
    """Ответ по продукту"""

    pass


# ---------- Код шаблона ----------

# Назначение шаблона: unit — потребительская упаковка, group — групповая упаковка/набор.
LABEL_TYPES = ('unit', 'group')


def normalize_label_type(value: Optional[str]) -> str:
    """Привести назначение шаблона к допустимому значению.

    Пустое значение — 'group' (прежнее поведение: шаблон групповой упаковки).
    """
    normalized = (value or '').strip().lower()
    if not normalized:
        return 'group'
    if normalized not in LABEL_TYPES:
        raise ValueError(f'Недопустимое назначение шаблона: {value}. Допустимо: {", ".join(LABEL_TYPES)}')
    return normalized


class CodeTemplateBase(BaseModel):
    """Схема кода шаблона"""

    product_id: UUID = Field(..., description='UUID продукта')
    printer_id: UUID = Field(..., description='UUID принтера')
    name: str = Field(..., max_length=200, description='Наименование')
    print_code: str = Field(..., description='Код шаблона')
    is_active: bool = Field(True, description='Активен')
    label_type: str = Field(
        'group', description='Назначение шаблона: unit — потребительская, group — групповая упаковка/набор'
    )

    @field_validator('label_type')
    @classmethod
    def validate_label_type(cls, v: Optional[str]):
        return normalize_label_type(v)


class CodeTemplateCreate(CodeTemplateBase):
    """Создание шаблона"""

    uip_include_batch: bool = Field(False, description='Включать партию в УИП')
    is_print_gtin_unit: bool = Field(False, description='Печатать DataMatrix-коды из внешнего сервиса')
    disable_dm_positioning: bool = Field(False, description='Выключить позиционирование DataMatrix в редакторе')


class CodeTemplateUpdate(BaseModel):
    product_id: Optional[UUID] = Field(None, description='UUID продукта')
    printer_id: Optional[UUID] = Field(None, description='UUID принтера')
    name: Optional[str] = Field(None, max_length=200, description='Наименование')
    print_code: Optional[str] = Field(None, description='Код шаблона')
    is_active: Optional[bool] = Field(None, description='Активен')
    uip_include_batch: Optional[bool] = Field(None, description='Включать партию в УИП')
    is_print_gtin_unit: Optional[bool] = Field(None, description='Печатать DataMatrix-коды из внешнего сервиса')
    label_type: Optional[str] = Field(
        None, description='Назначение шаблона: unit — потребительская, group — групповая упаковка/набор'
    )
    disable_dm_positioning: Optional[bool] = Field(
        None, description='Выключить позиционирование DataMatrix в редакторе'
    )

    @field_validator('label_type')
    @classmethod
    def validate_label_type(cls, v: Optional[str]):
        return None if v is None else normalize_label_type(v)


class CodeTemplateInDBBase(CodeTemplateBase):
    """Код шаблона из БД"""

    id: UUID
    uip_include_batch: bool = Field(False, description='Включать партию в УИП')
    is_print_gtin_unit: bool = Field(False, description='Печатать DataMatrix-коды из внешнего сервиса')
    disable_dm_positioning: bool = Field(False, description='Выключить позиционирование DataMatrix в редакторе')
    created_at: datetime = Field(..., description='Дата добавления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class CodeTemplateResponse(CodeTemplateInDBBase):
    """Ответ кода шаблона с вложенными объектами"""

    product: Optional[ProductResponse] = Field(None, description='Продукт шаблона')
    printer: Optional[PrinterResponse] = Field(None, description='Принтер шаблона')


# ---------- Пользователи цеха ----------


class WorkshopUserBase(BaseModel):
    """Схема пользователи цеха"""

    user_id: UUID = Field(..., description='UUID пользователя')
    workshop_id: UUID = Field(..., description='UUID цеха')
    line_id: Optional[UUID] = Field(None, description='UUID линии')
    role_in_workshop: str = Field('master', description='Роль в цеху: master, operator, supervisor')
    is_active: bool = Field(True, description='Активен ли доступ к цеху')
    comment: Optional[str] = Field(None, max_length=255, description='Комментарий')

    @field_validator('role_in_workshop')
    @classmethod
    def validate_role_in_workshop(cls, v: str):
        """Валидация роли"""
        allowed_roles = ['master', 'operator', 'supervisor']
        if v not in allowed_roles:
            raise ValueError(f'Роль должна быть одной из: {", ".join(allowed_roles)}')
        return v


class WorkshopUserCreate(WorkshopUserBase):
    pass


class WorkshopUserUpdate(BaseModel):
    user_id: Optional[UUID] = Field(None, description='UUID пользователя')
    workshop_id: Optional[UUID] = Field(None, description='UUID цеха')
    line_id: Optional[UUID] = Field(None, description='UUID линии')
    role_in_workshop: Optional[str] = Field(None, description='Роль в цехе')
    is_active: Optional[bool] = Field(None, description='Активен')
    comment: Optional[str] = Field(None, max_length=255, description='Комментарий')


class WorkshopUserInDBBase(WorkshopUserBase):
    id: UUID
    created_at: datetime = Field(..., description='Дата обновления')
    edited_at: datetime = Field(..., description='Дата редактирования')

    model_config = ConfigDict(from_attributes=True)


class WorkshopUserResponse(WorkshopUserInDBBase):
    user: Optional[UserResponse] = Field(None, description='Пользователь')
    workshop: Optional[WorkshopResponse] = Field(None, description='Цех')
    line: Optional[LineResponse] = Field(None, description='Линия')


# ---------- Задания на печать ----------


class PrintJobBase(BaseModel):
    """Базовая схема задания на печать"""

    user_id: UUID = Field(..., description='UUID пользователя')
    product_id: Optional[UUID] = Field(None, description='UUID продукта (не задаётся при печати DataMatrix из файла)')
    printer_id: UUID = Field(..., description='UUID принтера')
    template_id: Optional[UUID] = Field(None, description='UUID шаблона (не задаётся при печати DataMatrix из файла)')
    batch_number: str = Field(..., max_length=50, description='Номер партии')
    source_file: Optional[str] = Field(None, max_length=255, description='Имя файла при печати DataMatrix из файла')
    marking_date: date = Field(..., description='Дата маркировки')
    first_box: int = Field(..., ge=1, description='Номер первой коробки')
    last_box: int = Field(..., ge=1, description='Номер последней коробки')
    boxes_count: int = Field(..., ge=1, description='Количество коробок')
    status: str = Field(..., description='Статус задания')
    expiration_date: date = Field(..., description='Дата окончания срока годности')

    @field_validator('status')
    @classmethod
    def validate_status(cls, v: str):
        """Валидация роли"""
        allowed_status = ['pending', 'processing', 'pause', 'completed', 'failed', 'cancelled']
        if v not in allowed_status:
            raise ValueError(f'Статус задания должен быть одним из: {", ".join(allowed_status)}')
        return v


class PrintJobCreate(PrintJobBase):
    """Создание задания на печать"""

    pass


class PrintJobUpdate(BaseModel):
    """Обновление статуса задания"""

    status: Optional[str] = Field(None, description='Статус задания')
    error_message: Optional[str] = Field(None, description='Сообщение об ошибке')
    printed_count: Optional[int] = Field(None, description='Количество напечатанных этикеток')
    completed_at: Optional[datetime] = Field(None, description='Дата завершения')


class PrintJobInDBBase(PrintJobBase):
    """Схема задания из БД"""

    id: UUID
    status: str = Field(..., description='Статус задания')
    error_message: Optional[str] = Field(None, description='Сообщение об ошибке')
    printed_count: int = Field(0, description='Количество напечатанных этикеток')
    created_at: datetime = Field(..., description='Дата создания')
    updated_at: datetime = Field(..., description='Дата обновления')
    completed_at: Optional[datetime] = Field(None, description='Дата завершения')

    model_config = ConfigDict(from_attributes=True)


class PrintJobResponse(PrintJobInDBBase):
    """Ответ по заданию с вложенными объектами"""

    user: Optional[UserResponse] = Field(None, description='Пользователь')
    product: Optional[ProductResponse] = Field(None, description='Продукт')
    printer: Optional[PrinterResponse] = Field(None, description='Принтер')
    template: Optional[CodeTemplateResponse] = Field(None, description='Шаблон')
