# helpers/printer_drivers.py
"""Драйверы принтеров — единая точка расширения типов принтеров.

Каждый тип принтера описывается классом-драйвером, который инкапсулирует
всё поведение, специфичное для этого типа:

  * запрос статуса (status / status_on_socket);
  * очистка очереди (clear_queue) и перезапуск (restart);
  * особенности отправки этикеток (пачками с отдельным подключением или
    непрерывно по постоянному соединению) и контроль буфера принтера;
  * контроль очереди по пробегу (актуально для аппликаторов TSC).

Чтобы добавить новый тип принтера, достаточно реализовать подкласс
PrinterDriver и зарегистрировать его через @register_driver — валидация
типов, списки в интерфейсе, статусы и логика очереди печати подхватят
его автоматически (см. README, раздел «Типы принтеров»).
"""
import logging
import re
import socket
import time
from abc import ABC

from config import (
    ConfigError,
    printer_dpi,
    tsc_mileage_per_label,
)

from helpers.printers import (
    _parse_tsc_status,
    _parse_zebra_hs,
    _read_zebra_hs_response,
    check_printer_status,      # Zebra ~HS
    check_printer_status_tsc,  # TSC <ESC>!S / <ESC>!?
    check_tsc_mileage,
    send_printer_command,
)

logger = logging.getLogger(__name__)


class PrinterDriver(ABC):
    """Базовый класс драйвера принтера.

    Атрибуты-флаги определяют поведение очереди печати:
      * batch_send     — отправка этикеток пачками: каждая пачка своим
                         TCP-подключением. Для TSC/PEX это требование
                         (принтер принимает одно соединение одновременно),
                         для ZPL — ограничение очереди (не «заливать»
                         медленный принтер больше, чем на buffer_limit
                         этикеток «впереди» реальной печати);
      * mileage_gate   — перед пачкой ждать, пока принтер напечатает часть
                         ранее отправленных этикеток (контроль по пробегу);
      * buffer_control — контроль очереди принтера: 'formats' — по числу
                         форматов в буфере (~HS), 'full_flag' — только по
                         флагу переполнения, None — без контроля.
    """

    # Уникальный ключ типа (значение printer_type в БД).
    key: str = ''
    # Человекочитаемое название для интерфейса.
    label: str = ''
    # Краткое описание (подсказка в форме добавления принтера).
    description: str = ''

    # Поведение очереди печати.
    batch_send: bool = False
    # При batch_send=True: держать одно TCP-подключение на всё задание
    # (пачки нужны только для гейта/коммита прогресса), а не открывать
    # новое соединение на каждую пачку. Для Zebra это устраняет гонку
    # между потоком этикеток и отдельными подключениями ~HS.
    persistent_batch_send: bool = False
    mileage_gate: bool = False
    buffer_control: str = 'formats'

    # Команды протокола (байты).
    status_cmd: bytes = b'~HS\r\n'
    clear_cmd: bytes = b'~JA'
    restart_cmd: bytes = b'~JR'

    # ── Статус ──────────────────────────────────────────────────────────

    def status(self, ip: str, port: int = 9100, timeout: float = 3.0) -> dict:
        """Статус принтера (отдельное подключение)."""
        return check_printer_status(ip, port, timeout)

    def status_on_socket(self, sock, timeout: float = 1.0) -> dict:
        """Статус по уже открытому сокету (во время печати)."""
        try:
            original_timeout = sock.gettimeout()
        except (AttributeError, OSError):
            original_timeout = None
        try:
            # Перед новым ~HS сбрасываем возможный «хвост» предыдущего ответа
            # (например, если прошлый опрос не дождался третьей строки):
            # иначе он будет принят за начало нового статуса.
            try:
                sock.settimeout(0.0)
                while sock.recv(4096):
                    pass
            except (BlockingIOError, socket.timeout, OSError):
                pass

            sock.settimeout(min(timeout, 2.0))
            sock.sendall(self.status_cmd)
            response = _read_zebra_hs_response(sock, timeout=timeout)
            return _parse_zebra_hs(response)
        except (socket.timeout, ConnectionResetError, ConnectionError, OSError) as e:
            return {'ok': False, 'error': str(e)}
        finally:
            try:
                sock.settimeout(original_timeout)
            except (AttributeError, OSError):
                pass

    # ── Управление ─────────────────────────────────────────────────────

    def clear_queue(self, ip: str, port: int = 9100) -> dict:
        """Очистить очередь печати принтера.

        После команды очистки принтеру нужно время на обработку — пауза
        0.5с перед возвратом гарантирует, что следующий запрос статуса
        не получит пустой ответ.
        """
        result = send_printer_command(ip, port, self.clear_cmd)
        if result.get('success'):
            time.sleep(0.5)
        return result

    def restart(self, ip: str, port: int = 9100) -> dict:
        """Перезапустить принтер."""
        return send_printer_command(ip, port, self.restart_cmd)

    # ── Параметры печати и пауза (страница «Контроль принтеров») ────────
    # Диапазоны значений для формы управления (валидируются драйвером).
    contrast_min: int = 0
    contrast_max: int = 30
    speed_min: int = 1
    speed_max: int = 14

    def set_contrast(self, ip: str, port: int = 9100, value: int = None) -> dict:
        """Установить контраст (плотность) печати."""
        return {
            'success': False,
            'error': 'Установка контраста не поддерживается для этого типа принтера',
        }

    def set_speed(self, ip: str, port: int = 9100, value: int = None) -> dict:
        """Установить скорость печати (дюймов в секунду)."""
        return {
            'success': False,
            'error': 'Установка скорости не поддерживается для этого типа принтера',
        }

    def pause(self, ip: str, port: int = 9100) -> dict:
        """Поставить принтер на паузу."""
        return {
            'success': False,
            'error': 'Пауза не поддерживается для этого типа принтера',
        }

    def resume(self, ip: str, port: int = 9100) -> dict:
        """Снять принтер с паузы."""
        return {
            'success': False,
            'error': 'Возобновление не поддерживается для этого типа принтера',
        }

    # ── Контроль очереди (аппликаторы) ─────────────────────────────────

    def mileage(self, ip: str, port: int = 9100, timeout: float = 1.5):
        """Пробег печати для контроля очереди; None — не поддерживается."""
        return None

    def label_length_inches(self, code: str):
        """Длина этикетки в дюймах из шаблона; None — вычислить нельзя."""
        return None


class ZebraDriver(PrinterDriver):
    """Принтеры Zebra (ZPL) с контролем буфера по ~HS.

    Этикетки отправляются пачками по batch_size, но по ОДНОМУ постоянному
    TCP-подключению на задание: гейт по числу форматов в буфере (~HS eee)
    не позволяет «заливать» очередь медленного принтера больше, чем на
    buffer_limit этикеток «впереди» печати. Запрос статуса идёт по тому же
    соединению сразу после завершённых форматов — это упорядоченный барьер,
    без гонки с параллельными подключениями (~HS и данных).
    """

    key = 'zebra'
    label = 'Zebra'
    description = 'ZPL-принтеры Zebra (ZT/ZX и др.) — контроль буфера по ~HS, постоянное соединение'

    batch_send = True
    persistent_batch_send = True

    # ── Параметры печати и пауза (команды SGD, работают по TCP 9100) ─────

    def set_contrast(self, ip: str, port: int = 9100, value: int = None) -> dict:
        value = int(value)
        if not (self.contrast_min <= value <= self.contrast_max):
            return {
                'success': False,
                'error': f'Контраст должен быть от {self.contrast_min} до {self.contrast_max}',
            }
        return send_printer_command(
            ip, port, f'~SD{value}"\r\n'.encode())

    def set_speed(self, ip: str, port: int = 9100, value: int = None) -> dict:
        value = int(value)
        if not (self.speed_min <= value <= self.speed_max):
            return {
                'success': False,
                'error': f'Скорость должна быть от {self.speed_min} до {self.speed_max} дюймов/с',
            }
        return send_printer_command(
            ip, port, f'^PR{value},{value}"\r\n'.encode())

    def pause(self, ip: str, port: int = 9100) -> dict:
        return send_printer_command(ip, port, b'~JP\r\n')

    def resume(self, ip: str, port: int = 9100) -> dict:
        return send_printer_command(ip, port, b'~PS\r\n')


class TscDriver(PrinterDriver):
    """Аппликаторы TSC (PEX-2340 и др.).

    Принимают только одно TCP-подключение одновременно, поэтому этикетки
    отправляются пачками (каждая пачка — своё подключение), а очередь
    контролируется по пробегу печати.
    """

    key = 'tsc'
    label = 'TSC'
    description = 'Аппликаторы TSC (PEX и др.) — пачечная отправка, контроль по пробегу'

    batch_send = True
    mileage_gate = True
    buffer_control = 'full_flag'

    status_cmd = b'\x1b!S'
    clear_cmd = b'\x1b!.'
    restart_cmd = b'\x1b!C'

    # Диапазоны параметров печати TSPL2 (DENSITY 0-15, SPEED 1-6).
    contrast_min: int = 0
    contrast_max: int = 15
    speed_min: int = 1
    speed_max: int = 6

    def set_contrast(self, ip: str, port: int = 9100, value: int = None) -> dict:
        value = int(value)
        if not (self.contrast_min <= value <= self.contrast_max):
            return {
                'success': False,
                'error': f'Контраст должен быть от {self.contrast_min} до {self.contrast_max}',
            }
        # Команда TSPL2 DENSITY; для конкретной модели может потребоваться
        # уточнение (например, через панель принтера).
        return send_printer_command(ip, port, f'DENSITY {value}\r\n'.encode())

    def set_speed(self, ip: str, port: int = 9100, value: int = None) -> dict:
        value = int(value)
        if not (self.speed_min <= value <= self.speed_max):
            return {
                'success': False,
                'error': f'Скорость должна быть от {self.speed_min} до {self.speed_max} дюймов/с',
            }
        return send_printer_command(ip, port, f'SPEED {value}\r\n'.encode())

    def pause(self, ip: str, port: int = 9100) -> dict:
        return send_printer_command(ip, port, b'PAUSE\r\n')

    def resume(self, ip: str, port: int = 9100) -> dict:
        return send_printer_command(ip, port, b'RESUME\r\n')

    def status(self, ip: str, port: int = 9100, timeout: float = 3.0) -> dict:
        return check_printer_status_tsc(ip, port, timeout)

    def status_on_socket(self, sock, timeout: float = 1.0) -> dict:
        try:
            original_timeout = sock.gettimeout()
        except (AttributeError, OSError):
            original_timeout = None
        try:
            sock.settimeout(min(timeout, 2.0))
            sock.sendall(b'\x1b!S')
            data = sock.recv(32)
            return _parse_tsc_status(data)
        except (socket.timeout, ConnectionResetError, ConnectionError, OSError) as e:
            return {'ok': False, 'error': str(e)}
        finally:
            try:
                sock.settimeout(original_timeout)
            except (AttributeError, OSError):
                pass

    def mileage(self, ip: str, port: int = 9100, timeout: float = 1.5):
        return check_tsc_mileage(ip, port, timeout)

    def label_length_inches(self, code: str):
        """Длина этикетки в дюймах: из ^LL (точек) и плотности TSC_DPI.

        Приоритет: TSC_MILEAGE_PER_LABEL (дюймы на этикетку), затем расчёт
        из шаблона. Вернёт None, если вычислить нельзя (гейт отключится).
        """
        try:
            override = tsc_mileage_per_label()
        except ConfigError as e:
            logger.warning('%s — игнорирую', e)
            override = None
        if override:
            return override
        m = re.search(r'\^LL(\d+)', code or '')
        if not m:
            return None
        dpi = printer_dpi('tsc')
        return int(m.group(1)) / dpi


class GenericZplDriver(ZebraDriver):
    """ZPL-совместимые принтеры других производителей.

    Пример третьего типа: поведение как у Zebra (непрерывная отправка,
    контроль буфера по ~HS), но собственный ключ в реестре — подходит для
    Honeywell, Datamax, Argox и т.п., работающих на языке ZPL.
    """

    key = 'zpl'
    label = 'ZPL-совместимый'
    description = 'ZPL-принтеры Honeywell, Datamax, Argox и др.'


# ── Реестр драйверов ────────────────────────────────────────────────────────

_DRIVERS: dict[str, PrinterDriver] = {}
_ORDER: list[str] = []


def register_driver(driver: PrinterDriver) -> PrinterDriver:
    """Зарегистрировать драйвер в реестре (ключ приводится к нижнему регистру)."""
    key = (driver.key or '').strip().lower()
    if not key:
        raise ValueError('Ключ драйвера не может быть пустым')
    _DRIVERS[key] = driver
    if key not in _ORDER:
        _ORDER.append(key)
    return driver


def get_printer_driver(printer_type) -> PrinterDriver | None:
    """Драйвер по типу принтера; None для неизвестного типа."""
    return _DRIVERS.get((printer_type or '').strip().lower())


def get_driver_or_default(printer_type) -> PrinterDriver:
    """Драйвер по типу; для неизвестного типа — Zebra (поведение по умолчанию)."""
    return get_printer_driver(printer_type) or _DRIVERS['zebra']


def printer_types() -> list[dict]:
    """Список поддерживаемых типов для валидации и интерфейса."""
    return [
        {
            'key': _DRIVERS[k].key,
            'label': _DRIVERS[k].label,
            'description': _DRIVERS[k].description,
        }
        for k in _ORDER
    ]


def printer_type_label(printer_type) -> str:
    """Человекочитаемое название типа для отображения."""
    driver = get_printer_driver(printer_type)
    return driver.label if driver else (printer_type or '—')


# Регистрация встроенных драйверов. Новый тип = новый подкласс + register_driver().
register_driver(ZebraDriver())
register_driver(TscDriver())
register_driver(GenericZplDriver())
