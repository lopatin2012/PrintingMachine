# services/print_queue.py
import asyncio
import logging
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import AsyncGenerator, Callable, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import (
    TSC_CLEAR_SETTLE,
    TSC_MILEAGE_POLL,
    TSC_MILEAGE_TIMEOUT,
    TSC_SEND_TIMEOUT,
)
from helpers.printer_drivers import get_driver_or_default
from helpers.printers import (
    check_printer_status_async,
    check_printer_status_on_socket,
    clear_printer_queue_async,
    recover_partial_format_async,
    replace_cyrillic_in_zpl,
    send_zpl_safely,
    substitute_placeholders,
)
from models import PrintJob
from services.datamatrix_file import (
    CodesFileError,
    LabelLayout,
    LabelLayoutError,
    build_label_zpl,
    find_unencodable_code,
)
from services.datamatrix_renderer import replace_datamatrix_with_graphics
from services.print_task_payload import (
    TaskPayloadError,
    deserialize_task_payload,
)

logger = logging.getLogger(__name__)


def rasterize_datamatrix(zpl: str) -> str:
    """Отрисовать DataMatrix-поля (``^BX``) растром ``^GF`` при печати.

    Превью этикеток уже подменяет ``^BX`` на ``^GF`` (наш рендерер ECC200),
    а печать отдавала ``^BX`` на кодирование самому принтеру. У Zebra
    кодирование поля зависит от параметров ``^BX`` (escape-символ quality 200,
    GS1-разделители ``\\x1d`` и т.п.) и изредка даёт пустой символ — на
    этикетке, где, кроме DataMatrix, ничего нет, это выглядит как полностью
    пустой стикер. Поэтому печатаем тот же растром, что и превью.

    Если DataMatrix-полей нет (или символ не закодирован) — возвращает ZPL
    без изменений. Ошибки рендера не должны прерывать печать.
    """
    try:
        rasterized, replaced = replace_datamatrix_with_graphics(zpl)
    except Exception as e:  # pragma: no cover - защита от неожиданного сбоя
        logger.warning('Не удалось отрисовать DataMatrix растром, шлём ^BX как есть: %s', e)
        return zpl
    return rasterized if replaced else zpl


# Прогресс (printed_count) фиксируется в БД ПЕРЕД отправкой пачки с запасом
# вперёд (i + batch_size): при обрыве/рестарте остаток пачки пропускается
# (сдвиг вперёд), а не печатается повторно — дубли кодов DataMatrix
# недопустимы. Для непрерывных драйверов резерв — одна этикетка.
# Сколько раз подряд ждать недоступный принтер, прежде чем сдаться.
MAX_UNREACHABLE_WAITS = 60
# Сколько сетевых сбоев подряд при печати допускаем (переподключение), затем отказ.
MAX_RECONNECT_ATTEMPTS = 10

# --- Контроль буфера принтера (запас этикеток в очереди принтера) ---
# Принцип (как с VideoJet: держим запас ~60, проверяем каждую секунду):
# НЕ ждём полного осушения буфера. Как только уровень достигает максимума —
# приостанавливаем отправку, ждём снижения до целевого уровня и продолжаем.
# Так принтер никогда не остаётся без этикеток и при этом не «захлёбывается»
# командами (что лишает его реакции на отмену печати).
BUFFER_CHECK_INTERVAL = 1.0  # как часто проверять уровень буфера, секунд
BUFFER_MAX_LEVEL = 100  # Zebra: форматов в буфере (~HS eee), при которых стоп
BUFFER_TARGET_LEVEL = 60  # Zebra: запас, при котором возобновляем отправку
# Сколько секунд ждать снижения буфера до целевого уровня, прежде чем сдаться.
BUFFER_WAIT_MAX_SECONDS = 60

# TSC (PEX-2340): принтер принимает ТОЛЬКО ОДНО TCP-подключение одновременно
# (проверено эмпирически) — постоянное соединение задания «блокирует» статус
# для страницы контроля. Поэтому TSC отправляет ПАЧКАМИ по task.batch_size,
# каждая пачка — своё подключение (подключился → отправил → закрыл). Между
# пачками принтер свободен: статус работает, очередь может расти без
# блокировок (проверено: 100 этикеток в очереди, статус отвечает).
#
# Контроль очереди — по НАШЕМУ счётчику отправленных и пробегу ~!@ (через
# свежее подключение, между пачками): не отправляем больше task.buffer_limit
# этикеток «впереди» реальной печати. Принтер печатает по сигналам датчика
# линии; остановилась линия — очередь держится на buffer_limit и задание ждёт.
# Таймаут отправки одной этикетки. 4с было слишком мало: при подтормаживании
# принтера отправка большого ^GFA могла оборваться посреди формата, оставляя
# в принтере partial format и пустой/сдвинутый стикер. 15с не влияет на
# нормальную печать, но даёт запас на досылку под backpressure.
# TSC_SEND_TIMEOUT / TSC_MILEAGE_TIMEOUT / TSC_MILEAGE_POLL /
# TSC_CLEAR_SETTLE — из config.py.
# Предупреждение, если печать не идёт дольше (и TSC-гейт по пробегу,
# и ZPL-гейт по форматам в буфере).
PRINT_STALL_WARN_SECONDS = 60
# Пауза после очистки очереди перед запросом базового пробега: принтеру нужно
# время обработать <ESC>!.; слишком малая пауза (0.3с) давала сбои — 1с надёжно
# (TSC_CLEAR_SETTLE в config.py).

# Длина этикетки в дюймах для контроля очереди по пробегу вычисляет драйвер
# TSC (TscDriver.label_length_inches: ^LL + TSC_DPI / TSC_MILEAGE_PER_LABEL).


@dataclass
class PrintTask:
    job_id: UUID
    zpl_code: str
    printer_ip: str
    printer_port: int
    marking_date: any
    expiration_date: any
    batch_number: str
    first_box: int
    boxes_count: int
    gtin: str = ''
    gtin_unit: str = ''
    article: str = ''
    printer_type: str = 'zebra'
    # Контроль очереди принтера (настраивается в карточке принтера):
    # buffer_limit — макс. этикеток «в полёте» без подтверждения статуса,
    # batch_size — пачка отправки между проверками статуса.
    buffer_limit: int = 25
    batch_size: int = 5
    uip_include_batch: bool = True
    # Коды DataMatrix из внешнего сервиса (для шаблонов с is_print_gtin_unit):
    # по одному коду на коробку; подставляются в плейсхолдер {datamatrix}.
    datamatrix_codes: list = field(default_factory=list)
    # Печать из файла: готовые коды по одному на этикетку. Если список задан,
    # шаблон и подстановка плейсхолдеров не используются — ZPL каждой этикетки
    # строится из кода и раскладки label_layout.
    file_codes: list = field(default_factory=list)
    label_layout: Optional[LabelLayout] = None
    retries: int = 0
    max_retries: int = 10
    # Флаг отмены задания оператором (не зависит от числа повторов).
    cancelled: bool = False
    created_at: datetime = field(default_factory=datetime.now)
    printed_count: int = field(default=0, init=False, repr=False)
    # База пробега ~!@ в начале задания (для контроля очереди аппликатора).
    tsc_mileage_start: int = field(default=0, init=False, repr=False)


def build_box_zpl(task: PrintTask, index: int, prepared_code: str) -> str:
    """ZPL одной этикетки задания.

    Для задания из файла берётся код по индексу и строится готовая этикетка с
    растровым DataMatrix. Пустой или не кодируемый код — ошибка: лучше
    остановить задание, чем напечатать пустой стикер. Для обычных шаблонов
    поведение прежнее — подстановка плейсхолдеров и растеризация ``^BX``.
    """
    if task.file_codes:
        if task.label_layout is None:
            raise RuntimeError('Для задания из файла не задана раскладка этикетки')
        if not (0 <= index < len(task.file_codes)):
            raise RuntimeError(
                f'Нет DataMatrix-кода для этикетки №{index + 1} — печать остановлена, чтобы не печатать пустые стикеры'
            )
        try:
            zpl, _geometry = build_label_zpl(task.file_codes[index], task.label_layout)
        except (CodesFileError, LabelLayoutError) as e:
            raise RuntimeError(f'DataMatrix для этикетки №{index + 1} не создан: {e}') from e
        except Exception as e:  # noqa: BLE001 - любой сбой рендера не должен дать пустой стикер
            raise RuntimeError(f'DataMatrix для этикетки №{index + 1} не закодирован: {e}') from e
        if '^GFA,' not in zpl:
            raise RuntimeError(f'Этикетка №{index + 1} получилась пустой — печать остановлена')
        return zpl

    box_zpl = substitute_placeholders(
        prepared_code,
        batch_number=task.batch_number,
        marking_date=task.marking_date,
        expiration_date=task.expiration_date,
        current_box=task.first_box + index,
        gtin=task.gtin,
        gtin_unit=task.gtin_unit,
        article=task.article,
        uip_include_batch=task.uip_include_batch,
        datamatrix=(task.datamatrix_codes[index] if index < len(task.datamatrix_codes) else ''),
        mark_uip=True,
    )
    # DataMatrix печатаем растром (^GF) нашим рендерером, а не отдаём ^BX на
    # кодирование принтеру: у Zebra редкие поля кодируются пустыми
    # (escape/GS качество 200), а на стикере, кроме DM, ничего нет — получается
    # полностью пустая этикетка.
    return rasterize_datamatrix(box_zpl)


class PrinterQueue:
    """Асинхронная очередь печати: отдельный воркер на каждый принтер.

    Воркер и его очередь создаются автоматически при постановке первого
    задания на принтер (``ip:port``) — добавлять принтер и перезапускать
    сервис не нужно. Задания на один принтер выполняются строго
    последовательно (одна очередь + один воркер), на разные принтеры —
    параллельно.
    """

    def __init__(
        self,
        db_getter: Callable[[], AsyncGenerator[AsyncSession, None]],
    ):
        self.db_getter = db_getter
        self._running = False
        # Очередь и воркер на каждый принтер (ключ — "ip:port").
        self._queues: dict[str, asyncio.Queue[PrintTask]] = {}
        self._workers: dict[str, asyncio.Task] = {}
        # Все задания в памяти: и ожидающие в очереди, и выполняющиеся.
        self._active_tasks: dict[str, PrintTask] = {}
        # Задание, которое воркер принтера обрабатывает прямо сейчас.
        self._current_tasks: dict[str, PrintTask] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @staticmethod
    def _printer_key(printer_ip: str, printer_port: int) -> str:
        return f"{printer_ip}:{printer_port}"

    async def start(self):
        if self._running:
            return
        self._running = True
        logger.info("Очередь печати запущена: воркер на каждый принтер создаётся автоматически при постановке задания")

    async def stop(self):
        self._running = False

        for w in self._workers.values():
            w.cancel()
        if self._workers:
            await asyncio.gather(*self._workers.values(), return_exceptions=True)
        self._workers.clear()
        self._queues.clear()
        logger.info("Очередь печати остановлена")

    async def recover_pending(self) -> int:
        """Поднять прерванные задания (pending/processing) после рестарта.

        Параметры PrintTask лежат в ``PrintJob.task_payload``; прогресс
        (``printed_count``) уже в БД и сохраняется при восстановлении. Задания
        без payload (старые записи до появления колонки) или с повреждённым
        payload помечаются failed, чтобы не висели вечно.
        """
        db, gen = await self._get_db()
        restored: list[PrintTask] = []
        try:
            result = await db.execute(
                select(PrintJob).where(PrintJob.status.in_(('pending', 'processing'))).order_by(PrintJob.created_at)
            )
            jobs = result.scalars().all()
            for job in jobs:
                if not job.task_payload:
                    message = 'Не удалось восстановить задание после перезапуска: нет сохранённых параметров'
                    job.status = 'failed'
                    job.error_message = message
                    logger.warning('Задание %s: %s', job.id, message)
                    continue
                try:
                    task = deserialize_task_payload(job.task_payload)
                except TaskPayloadError as e:
                    message = f'Не удалось восстановить задание после перезапуска: {e}'
                    job.status = 'failed'
                    job.error_message = message[:500]
                    logger.error('Задание %s: %s', job.id, message)
                    continue
                task.printed_count = int(job.printed_count or 0)
                restored.append(task)
            await db.commit()
        finally:
            await self._close_db(db, gen)

        for task in restored:
            await self.enqueue(task)
        if restored:
            logger.info(
                'Восстановлено заданий после перезапуска: %d',
                len(restored),
            )
        return len(restored)

    async def enqueue(self, task: PrintTask):
        self._active_tasks[str(task.job_id)] = task
        key = self._printer_key(task.printer_ip, task.printer_port)
        queue = self._queues.get(key)
        if queue is None:
            queue = asyncio.Queue()
            self._queues[key] = queue
        await queue.put(task)
        self._ensure_worker(key)
        logger.info(
            "Задание %s добавлено в очередь принтера %s (размер: %d)",
            task.job_id,
            key,
            queue.qsize(),
        )

    def _ensure_worker(self, key: str):
        """Создать воркер принтера, если его ещё нет (или он завершился)."""
        worker = self._workers.get(key)
        if worker is None or worker.done():
            self._workers[key] = asyncio.create_task(self._worker(key))
            logger.info("Запущен воркер очереди для принтера %s", key)

    async def cancel_task(self, job_id: UUID) -> bool:
        """Пометить задание как отменённое.

        Если задание сейчас печатается — дополнительно очищаем очередь
        принтера. Для задания, которое только ждёт в очереди, принтер не
        трогаем (иначе можно стереть этикетки идущего перед ним задания):
        воркер сам пропустит отменённое задание, когда до него дойдёт.
        """
        task = self._active_tasks.get(str(job_id))
        if not task:
            return False
        task.cancelled = True
        # Совместимость со старой проверкой флага отмены.
        task.max_retries = -1
        key = self._printer_key(task.printer_ip, task.printer_port)
        if self._current_tasks.get(key) is task:
            await self._cancel_printer_queue(task.printer_ip, task.printer_port, task.printer_type)
        logger.info("Задание %s помечено как отменённое", job_id)
        return True

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _cancel_printer_queue(self, printer_ip: str, printer_port: int, printer_type: str = 'zebra') -> bool:
        """Очистить очередь принтера (Zebra ~JA / TSC CLS).

        Выполняется в отдельном потоке — сетевой вызов не должен блокировать
        event loop (вызывается из веб-роутера отмены задания).
        """
        result = await clear_printer_queue_async(printer_ip, printer_port, printer_type)
        if result.get('success'):
            logger.info("Очередь принтера %s:%d очищена", printer_ip, printer_port)
        else:
            logger.warning(
                "Не удалось очистить очередь принтера %s:%d: %s",
                printer_ip,
                printer_port,
                result.get('error'),
            )
        return result.get('success', False)

    def _is_cancelled(self, task: PrintTask) -> bool:
        return getattr(task, 'cancelled', False) or task.max_retries < 0

    async def _get_db(self) -> tuple[AsyncSession, any]:
        gen = self.db_getter()
        db: AsyncSession = await gen.__anext__()
        return db, gen

    @staticmethod
    async def _close_db(db: AsyncSession, gen):
        await db.close()
        await gen.aclose()

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------

    async def _worker(self, key: str):
        """Воркер одного принтера: последовательно обрабатывает его очередь."""
        queue = self._queues[key]
        name = f"printer-worker[{key}]"
        while self._running or not queue.empty():
            try:
                task = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue

            db, gen = None, None
            requeued = False
            self._current_tasks[key] = task
            try:
                db, gen = await self._get_db()
                await self._process_task(task, db)
            except asyncio.CancelledError:
                queue.put_nowait(task)
                requeued = True
                raise
            except Exception as e:
                logger.exception("Ошибка в воркере %s при обработке %s: %s", name, task.job_id, e)
                if self._is_cancelled(task):
                    # Отменённое задание не должно становиться failed.
                    await self._mark_job_cancelled_isolated(task.job_id, task.printed_count)
                elif task.retries < task.max_retries:
                    task.retries += 1
                    task.created_at = datetime.now()
                    await queue.put(task)
                    requeued = True
                    logger.warning(
                        "Задание %s возвращено в очередь (попытка %d)",
                        task.job_id,
                        task.retries,
                    )
                else:
                    await self._mark_job_failed(task.job_id, str(e), task.printed_count)
            finally:
                if self._current_tasks.get(key) is task:
                    self._current_tasks.pop(key, None)
                if db is not None:
                    await self._close_db(db, gen)
                # Задание, возвращённое в очередь на повтор, остаётся
                # отслеживаемым: иначе его нельзя будет отменить.
                if not requeued:
                    self._active_tasks.pop(str(task.job_id), None)
                queue.task_done()

    # ------------------------------------------------------------------
    # Core task processing
    # ------------------------------------------------------------------

    async def _process_task(self, task: PrintTask, db: AsyncSession):
        job_id_str = str(task.job_id)
        printer_addr = f"{task.printer_ip}:{task.printer_port}"

        job = await db.get(PrintJob, task.job_id)
        if not job:
            logger.error("Задание %s не найдено в БД", job_id_str)
            return

        # Отменённое задание (пока ждало в очереди или было возвращено на
        # повтор) нельзя снова переводить в processing.
        if self._is_cancelled(task):
            await self._mark_job_cancelled(task.job_id, db, task.printed_count)
            return

        job.status = 'processing'
        job.printed_count = task.printed_count
        await db.commit()

        prepared_code = replace_cyrillic_in_zpl(task.zpl_code)

        # Задание из файла: до отправки первой этикетки проверяем, что каждый
        # код реально кодируется в DataMatrix. Иначе часть этикеток уже ушла
        # бы на печать, а затем пошли бы пустые стикеры. Проверка тяжёлая —
        # выполняем её в отдельном потоке, чтобы не блокировать event loop.
        if task.file_codes:
            if len(task.file_codes) < task.boxes_count:
                message = (
                    f'В задании {task.boxes_count} этикеток, а кодов в файле — '
                    f'{len(task.file_codes)}. Печать отменена, пустые стикеры '
                    f'не печатаются.'
                )
                job.status = 'failed'
                job.error_message = message[:500]
                job.printed_count = 0
                job.task_payload = None
                await db.commit()
                logger.error('Задание %s: %s', job_id_str, message)
                return
            problem = await asyncio.to_thread(find_unencodable_code, task.file_codes, task.label_layout)
            if problem:
                index, reason = problem
                message = (
                    f'Код №{index + 1} из файла не кодируется в DataMatrix '
                    f'({reason}). Печать отменена — пустые стикеры не печатаются.'
                )
                job.status = 'failed'
                job.error_message = message[:500]
                job.printed_count = 0
                job.task_payload = None
                await db.commit()
                logger.error('Задание %s: %s', job_id_str, message)
                return

        # Печать, устойчивая к нестабильной сети:
        #  - принтер недоступен — ждём с растущим backoff (не «убиваем» задание
        #    через пару секунд), затем продолжаем;
        #  - обрыв при печати — создаём новое подключение и продолжаем со
        #    следующего неотправленного резерва: прогресс коммитится ДО
        #    отправки пачки с запасом вперёд, поэтому остаток пачки
        #    пропускается и не дублируется.
        unreachable_waits = 0
        reconnect_count = 0
        partial_recoveries = 0

        while True:
            if self._is_cancelled(task):
                await self._mark_job_cancelled(task.job_id, db, task.printed_count)
                return

            status = await check_printer_status_async(
                task.printer_ip, task.printer_port, task.printer_type, timeout=2.0
            )

            if not status.get('ok'):
                # Принтер/сеть недоступны — ждём, не расходуя попыток печати.
                reconnect_count = 0
                unreachable_waits += 1
                if unreachable_waits > MAX_UNREACHABLE_WAITS:
                    raise RuntimeError(
                        f"Принтер {printer_addr} недоступен слишком долго "
                        f"(ждём более {MAX_UNREACHABLE_WAITS} интервалов)"
                    )
                wait = min(2 ** (unreachable_waits - 1), 30)
                logger.warning(
                    "Принтер %s недоступен, повтор через %dс (ожидание %d)...",
                    printer_addr,
                    wait,
                    unreachable_waits,
                )
                await asyncio.sleep(wait)
                continue

            unreachable_waits = 0

            if status.get('paused'):
                await self._wait_for_unpause(task, db, printer_addr)
                if self._is_cancelled(task):
                    return
                continue

            if status.get('partial_format'):
                # Предыдущая отправка оборвалась посреди ZPL-формата (^GFA):
                # принтер ждёт продолжение поля. Закрываем «висящий» формат,
                # иначе следующие этикетки будут съедены парсером как данные
                # и напечатаются пустые/съехавшие стикеры.
                partial_recoveries += 1
                if partial_recoveries > 3:
                    raise RuntimeError(
                        f"Принтер {printer_addr} остаётся в состоянии "
                        f"незавершённого формата (partial format) — печать "
                        f"остановлена, нужна перезагрузка/проверка принтера"
                    )
                logger.warning(
                    "Принтер %s: обнаружен незавершённый формат (partial format), "
                    "пересинхронизирую поток (попытка %d)...",
                    printer_addr,
                    partial_recoveries,
                )
                recovery = await recover_partial_format_async(
                    task.printer_ip,
                    task.printer_port,
                )
                if recovery.get('success'):
                    logger.info(
                        "Принтер %s: пересинхронизация формата отправлена",
                        printer_addr,
                    )
                await asyncio.sleep(0.2)
                continue
            partial_recoveries = 0

            try:
                await self._print_boxes(task, db, prepared_code, task.printed_count)
                return

            except (socket.timeout, OSError, ConnectionError) as e:
                # Обрыв соединения при печати — переподключаемся и продолжаем.
                reconnect_count += 1
                if self._is_cancelled(task):
                    await self._mark_job_cancelled(task.job_id, db, task.printed_count)
                    return
                if reconnect_count > MAX_RECONNECT_ATTEMPTS:
                    raise RuntimeError(
                        f"Задание {job_id_str}: {MAX_RECONNECT_ATTEMPTS + 1} сетевых сбоев подряд, печать прервана"
                    ) from e
                wait = min(2**reconnect_count, 30)
                logger.warning(
                    "Сетевая ошибка при печати %s (повтор %d): %s. "
                    "Продолжаем со следующей этикетки (недоотправленная "
                    "пропущена, без повтора — чтобы избежать дубля); "
                    "новое подключение через %dс...",
                    job_id_str,
                    reconnect_count,
                    e,
                    wait,
                )
                await asyncio.sleep(wait)

    async def _wait_for_unpause(self, task: PrintTask, db: AsyncSession, printer_addr: str):
        """Ждать снятия паузы (до 4 часов)."""
        logger.info("Принтер %s на паузе, ожидание снятия...", printer_addr)
        for _ in range(7200):
            if self._is_cancelled(task):
                await self._mark_job_cancelled(task.job_id, db, task.printed_count)
                return
            await asyncio.sleep(2.0)
            status = await check_printer_status_async(
                task.printer_ip, task.printer_port, task.printer_type, timeout=1.0
            )
            if status.get('ok') and not status.get('paused'):
                logger.info("Принтер %s возобновил работу", printer_addr)
                return
        raise TimeoutError(f"Принтер {printer_addr} не вышел из паузы за 4 часа")

    async def _print_boxes(
        self,
        task: PrintTask,
        db: AsyncSession,
        prepared_code: str,
        start_index: int,
    ):
        """Отправить ящики на принтер, начиная с start_index."""
        # Задание загружаем один раз — в цикле обновляем только printed_count.
        job = await db.get(PrintJob, task.job_id)
        if not job:
            logger.error("Задание %s не найдено в БД при печати", task.job_id)
            return

        # Поведение, специфичное для типа принтера, определяется драйвером
        # (helpers/printer_drivers.py):
        #   * batch_send     — пачечная отправка: каждая пачка своим
        #                      TCP-подключением. Для TSC это требование
        #                      (одно соединение одновременно), для ZPL —
        #                      ограничение очереди (не «заливать» медленный
        #                      принтер больше, чем на buffer_limit этикеток);
        #   * mileage_gate   — контроль очереди по пробегу (аппликаторы TSC);
        #   * buffer_control — контроль очереди по числу форматов (~HS, ZPL)
        #                      или флагу переполнения (TSC).
        driver = get_driver_or_default(task.printer_type)
        batch_mode = driver.batch_send

        # Очистка очереди принтера (команда из драйвера) — только при начале
        # задания (start_index == 0). При переподключении после сетевого сбоя
        # печать продолжается БЕЗ очистки, иначе теряются уже отправленные,
        # но ещё не напечатанные этикетки.

        # Сеть — блокирующие операции выполняем в отдельном потоке, чтобы
        # длительный connect/отправка не «замораживали» event loop (веб).
        # Пачечные драйверы (TSC, ZPL) каждую пачку отправляют СВОИМ
        # подключением — между пачками принтер свободен и отвечает на запросы
        # статуса/пробега. Непрерывные драйверы (если появятся) держат
        # постоянное соединение.
        persistent_batch = batch_mode and driver.persistent_batch_send
        sock = None
        if not batch_mode:
            sock = await asyncio.to_thread(
                socket.create_connection,
                (task.printer_ip, task.printer_port),
                10,
            )
        try:
            if start_index == 0:
                if batch_mode:
                    # Очистка очереди отдельным коротким подключением.
                    await clear_printer_queue_async(task.printer_ip, task.printer_port, task.printer_type)
                    # Даём принтеру обработать очистку (0.3с мало — 1с надёжно).
                    await asyncio.sleep(TSC_CLEAR_SETTLE)
                    # База пробега — свежее подключение работает.
                    if driver.mileage_gate:
                        for _attempt in range(3):
                            task.tsc_mileage_start = (
                                await asyncio.to_thread(
                                    driver.mileage, task.printer_ip, task.printer_port, TSC_MILEAGE_TIMEOUT
                                )
                                or 0
                            )
                            if task.tsc_mileage_start:
                                break
                            await asyncio.sleep(1)
                        if not task.tsc_mileage_start:
                            logger.warning(
                                "%s %s:%d: не удалось получить базовый пробег — контроль очереди по пробегу отключён",
                                driver.label,
                                task.printer_ip,
                                task.printer_port,
                            )
                else:
                    await asyncio.to_thread(sock.sendall, driver.clear_cmd)
            else:
                logger.info(
                    "Задание %s: докачка с коробки %d без очистки очереди принтера",
                    task.job_id,
                    task.first_box + start_index,
                )

            if persistent_batch:
                # Zebra: одно постоянное подключение на всё задание. Пачки
                # остаются логическими (гейт/статус/коммит прогресса), но
                # данные и ~HS идут по одному TCP-потоку — исключаем гонку
                # между отправкой ^GFA и отдельными подключениями статуса.
                sock = await asyncio.to_thread(
                    socket.create_connection,
                    (task.printer_ip, task.printer_port),
                    10,
                )
                sock.settimeout(TSC_SEND_TIMEOUT)

            last_buffer_check = time.monotonic() - BUFFER_CHECK_INTERVAL
            batch_conn = None
            labels_in_batch = 0
            label_inches = None
            if driver.mileage_gate:
                label_inches = driver.label_length_inches(prepared_code)
                if label_inches is None:
                    logger.warning(
                        "%s %s:%d: не удалось вычислить длину этикетки (нет ^LL / "
                        "TSC_MILEAGE_PER_LABEL) — гейт очереди отключён",
                        driver.label,
                        task.printer_ip,
                        task.printer_port,
                    )

            for i in range(start_index, task.boxes_count):
                if self._is_cancelled(task):
                    await self._mark_job_cancelled(task.job_id, db, task.printed_count)
                    return

                if batch_mode:
                    if persistent_batch:
                        if labels_in_batch == 0:
                            # Начало логической пачки: гейт очереди по ~HS
                            # на том же рабочем сокете (упорядоченный барьер
                            # после уже отправленных полных форматов).
                            await self._wait_for_batch_gate(task, i, driver, label_inches, sock=sock)
                            # Резервируем прогресс на всю пачку ОДНИМ коммитом:
                            # при обрыве остаток пачки пропускается (без дублей).
                            await self._reserve_progress(task, job, db, i + task.batch_size)
                    elif batch_conn is None:
                        # Начало новой пачки. Гейт очереди выполняется ТОЛЬКО
                        # здесь — когда соединение принтера закрыто (опрос
                        # статуса/пробега возможен только между пачками).
                        # Не отправляем больше buffer_limit этикеток «впереди»
                        # реальной печати: TSC — по пробегу (~!@),
                        # ZPL — по числу форматов в буфере (~HS eee).
                        await self._wait_for_batch_gate(task, i, driver, label_inches)
                        # Пачка: своё подключение на batch_size этикеток.
                        batch_conn = await asyncio.to_thread(
                            socket.create_connection, (task.printer_ip, task.printer_port), 10
                        )
                        batch_conn.settimeout(TSC_SEND_TIMEOUT)
                        labels_in_batch = 0
                        await self._reserve_progress(task, job, db, i + task.batch_size)
                else:
                    # Непрерывный режим (драйверы без batch_send): контроль
                    # буфера по числу форматов (~HS eee) раз в секунду.
                    now = time.monotonic()
                    if now - last_buffer_check >= BUFFER_CHECK_INTERVAL:
                        last_buffer_check = now
                        await self._control_printer_buffer(task, sock)
                    # Для непрерывных драйверов резервируем одну этикетку.
                    await self._reserve_progress(task, job, db, i + 1)

                box_zpl = build_box_zpl(task, i, prepared_code)
                label_bytes = box_zpl.encode('utf-8')

                send_sock = sock if (not batch_mode or persistent_batch) else batch_conn
                await asyncio.to_thread(send_zpl_safely, send_sock, label_bytes)

                if batch_mode:
                    labels_in_batch += 1
                    if labels_in_batch >= max(1, task.batch_size):
                        if persistent_batch:
                            # Пачка отправлена, соединение НЕ закрываем: сразу
                            # проверяем статус/partial format по тому же
                            # сокету, чтобы ~HS шёл строго после ^XZ.
                            labels_in_batch = 0
                            if not await self._try_printer_status(task, sock):
                                await self._wait_for_printer_status(task, sock)
                        else:
                            # Пачка отправлена — закрываем соединение (принтер свободен).
                            await asyncio.to_thread(batch_conn.close)
                            batch_conn = None
                            # Между пачками: пауза/ошибка принтера (свежее подключение
                            # работает, принтер свободен).
                            if not await self._try_printer_status(task, None):
                                await self._wait_for_printer_status(task, None)

                if not batch_mode:
                    await asyncio.sleep(0.1)

            if persistent_batch and sock is not None and labels_in_batch:
                # Хвост последней неполной пачки: убеждаемся, что принтер
                # разобрал все форматы и не остался в partial format.
                if not await self._try_printer_status(task, sock):
                    await self._wait_for_printer_status(task, sock)
        finally:
            if sock is not None:
                await asyncio.to_thread(sock.close)
            if batch_conn is not None:
                await asyncio.to_thread(batch_conn.close)

        # Между последней проверкой в цикле и завершением задание могли
        # успеть отменить — не перезаписываем cancelled на completed.
        if self._is_cancelled(task):
            await self._mark_job_cancelled(task.job_id, db, task.printed_count)
            return

        job.status = 'completed'
        job.completed_at = datetime.now()
        job.printed_count = task.boxes_count
        job.task_payload = None
        await db.commit()
        logger.info("Задание %s успешно завершено", task.job_id)

    async def _reserve_progress(
        self,
        task: PrintTask,
        job: PrintJob,
        db: AsyncSession,
        count: int,
    ) -> None:
        """Зафиксировать прогресс с запасом вперёд (at-most-once).

        Вызывается перед отправкой пачки: ``printed_count`` сразу становится
        равным концу резерва (не больше ``boxes_count``) и коммитится один раз
        на пачку. Если отправка оборвётся, остаток резерва будет пропущен при
        повторном подключении/рестарте — дублей этикеток и кодов DataMatrix не
        возникает. Для непрерывных драйверов резерв равен одной этикетке.
        """
        reserved = min(count, task.boxes_count)
        if reserved <= task.printed_count:
            return
        task.printed_count = reserved
        job.printed_count = reserved
        await db.commit()

    async def _query_status(self, task: PrintTask, sock, timeout: float = 1.0) -> dict:
        """Статус принтера: по рабочему сокету (во время печати) или через
        отдельное подключение (до/после печати). Не блокирует event loop."""
        if sock is not None:
            return await asyncio.to_thread(check_printer_status_on_socket, sock, task.printer_type, timeout)
        return await check_printer_status_async(task.printer_ip, task.printer_port, task.printer_type, timeout=timeout)

    async def _try_printer_status(self, task: PrintTask, sock) -> bool:
        """Один запрос статуса: True — принтер доступен (буфер в норме).

        Пауза останавливает печать (ConnectionError -> внешний цикл ждёт
        снятия паузы); ошибка принтера/недоступность — False (не шлём).
        Незавершённый формат (partial format) — ConnectionError: внешний
        цикл пересинхронизирует поток и продолжит с сохранённого счётчика.
        """
        status = await self._query_status(task, sock, timeout=2.0)
        if not status.get('ok'):
            return False
        if status.get('paused'):
            raise ConnectionError("Принтер перешёл в паузу во время печати")
        if status.get('partial_format'):
            raise ConnectionError("Принтер сообщает о незавершённом формате (partial format)")
        if status.get('error_flag'):
            return False
        return True

    async def _wait_for_printer_status(self, task: PrintTask, sock):
        """Ждать, пока принтер снова подтвердит доступность (очередь
        освободилась — допечатал). При остановке линии ждём без ошибок."""
        printer_addr = f"{task.printer_ip}:{task.printer_port}"
        warned = False
        while True:
            if self._is_cancelled(task):
                raise ConnectionError("Задание отменено при ожидании принтера")
            try:
                if await self._try_printer_status(task, sock):
                    return
            except ConnectionError:
                raise
            if not warned:
                warned = True
                logger.warning(
                    "Принтер %s не подтверждает статус (очередь принтера заполнена) — "
                    "отправка приостановлена, ждём освобождения",
                    printer_addr,
                )
            await asyncio.sleep(1.0)

    async def _wait_for_label_consumption(self, task: PrintTask, i: int, label_inches: float):
        """Аппликатор TSC: гейт очереди по пробегу ~!@ (в начале пачки).

        Перед отправкой пачки из task.batch_size этикеток ждём, пока очередь
        принтера (отправлено − напечатано по пробегу) после пачки не превысит
        task.buffer_limit. Принтер печатает по сигналам датчика линии;
        остановилась линия — ждём.

        Пробег запрашивается СВЕЖИМ подключением (между пачками принтер
        свободен; внутри пачки соединение занято и запросы не работают —
        поэтому метод вызывается только при batch_conn is None).
        """
        printer_addr = f"{task.printer_ip}:{task.printer_port}"
        driver = get_driver_or_default(task.printer_type)
        batch_size = max(1, task.batch_size)
        required_printed = max(0, i + batch_size - max(1, task.buffer_limit))
        stall_warned = False
        stall_since = time.monotonic()

        while True:
            if self._is_cancelled(task):
                raise ConnectionError("Задание отменено при ожидании печати аппликатора")

            m = await asyncio.to_thread(driver.mileage, task.printer_ip, task.printer_port, TSC_MILEAGE_TIMEOUT)
            if m is None:
                # Пробег не узнать (принтер занят) — ждём и пробуем снова.
                # Статус-гейт между пачками остановит при реальном зависании.
                await asyncio.sleep(TSC_MILEAGE_POLL)
                continue

            printed = (m - (task.tsc_mileage_start or m)) / label_inches
            if printed >= required_printed:
                return

            if not stall_warned and time.monotonic() - stall_since > PRINT_STALL_WARN_SECONDS:
                stall_warned = True
                logger.warning(
                    "Принтер %s (аппликатор) не печатает уже %dс — очередь заполнена "
                    "(отправлено %d, напечатано ~%d). Жду сигнала датчика линии",
                    printer_addr,
                    PRINT_STALL_WARN_SECONDS,
                    i,
                    int(printed),
                )
            await asyncio.sleep(TSC_MILEAGE_POLL)

    async def _wait_for_batch_gate(self, task: PrintTask, i: int, driver, label_inches, sock=None):
        """Гейт очереди перед пачкой: не отправлять больше buffer_limit
        этикеток «впереди» реальной печати.

        Метод зависит от возможностей драйвера:
          * mileage_gate        (TSC) — контроль по пробегу печати (~!@);
          * buffer_control == 'formats' (ZPL/Zebra) — по числу форматов
            в буфере принтера (~HS eee).

        sock — рабочее постоянное подключение (Zebra); если None, статус
        запрашивается свежим подключением (TSC, между пачками).
        """
        if driver.mileage_gate:
            if label_inches and task.tsc_mileage_start:
                await self._wait_for_label_consumption(task, i, label_inches)
        elif driver.buffer_control == 'formats':
            await self._wait_for_formats_consumption(task, i, sock=sock)

    async def _wait_for_formats_consumption(self, task: PrintTask, i: int, sock=None):
        """ZPL/Zebra: гейт очереди по числу форматов в буфере (~HS eee).

        Перед отправкой пачки ждём, пока «впереди» реальной печати останется
        не больше buffer_limit − batch_size форматов — тогда после отправки
        пачки в очереди принтера будет не больше buffer_limit этикеток.
        Принтер может печатать медленно: ждём столько, сколько нужно, и не
        «заливаем» его очередями (как TSC по пробегу — здесь по ~HS).

        Дополнительно ждём, если выставлен флаг buffer_full (~HS f=1), даже
        когда счётчик форматов ещё ниже лимита: приёмный буфер переполнен.
        partial_format (h=1) — признак оборванного формата: прерываем печать
        ошибкой, чтобы внешний цикл пересинхронизировал поток.

        При sock=None уровень запрашивается СВЕЖИМ подключением (TSC, между
        пачками). Для Zebra передаётся постоянное подключение задания —
        ~HS идёт по тому же TCP-потоку после завершённых ^XZ.
        """
        printer_addr = f"{task.printer_ip}:{task.printer_port}"
        batch_size = max(1, task.batch_size)
        buffer_limit = max(1, task.buffer_limit)
        max_ahead = max(0, buffer_limit - batch_size)
        stall_warned = False
        stall_since = time.monotonic()
        unreachable_checks = 0

        while True:
            if self._is_cancelled(task):
                raise ConnectionError("Задание отменено при ожидании печати")

            status = await self._query_status(
                task,
                sock,
                timeout=2.0 if sock is not None else 1.0,
            )
            if not status.get('ok'):
                # Принтер/сеть недоступны — ждём и пробуем снова, но не
                # бесконечно: внешний цикл переподключения/ожидания должен
                # получить управление (иначе задание «висит» вечно).
                unreachable_checks += 1
                if unreachable_checks > MAX_UNREACHABLE_WAITS:
                    raise ConnectionError(
                        f"Не удалось получить статус принтера {printer_addr} "
                        f"(подряд {unreachable_checks} попыток): "
                        f"{status.get('error')}"
                    )
                await asyncio.sleep(BUFFER_CHECK_INTERVAL)
                continue
            unreachable_checks = 0
            if status.get('paused'):
                raise ConnectionError("Принтер перешёл в паузу во время печати")
            if status.get('partial_format'):
                raise ConnectionError("Принтер сообщает о незавершённом формате (partial format)")

            level_raw = status.get('formats_in_buffer', '0')
            buffer_full = bool(status.get('buffer_full'))
            if level_raw in ('?', '', None):
                # Уровень неизвестен: если переполнения нет — гейт отключается
                # (печатаем пачками без ограничения, как раньше), иначе ждём.
                if not buffer_full:
                    return
                level = None
            else:
                level = int(level_raw)
                if level <= max_ahead and not buffer_full:
                    return

            if not stall_warned and time.monotonic() - stall_since > PRINT_STALL_WARN_SECONDS:
                stall_warned = True
                logger.warning(
                    "Принтер %s не печатает уже %dс — в очереди принтера %s этикеток "
                    "(лимит %d, buffer_full=%s). Жду освобождения (принтер может "
                    "печатать медленно)",
                    printer_addr,
                    PRINT_STALL_WARN_SECONDS,
                    level if level is not None else level_raw,
                    buffer_limit,
                    buffer_full,
                )
            await asyncio.sleep(BUFFER_CHECK_INTERVAL)

    async def _control_printer_buffer(self, task: PrintTask, sock=None):
        """Проверка статуса принтера и поддержание запаса в его буфере.

        Zebra — уровень форматов в буфере (~HS eee): стоп при
        BUFFER_MAX_LEVEL (или флаге переполнения), продолжение — когда
        уровень ниже BUFFER_TARGET_LEVEL.

        TSC во время печати запросы не обрабатывает (см. константы TSC_*) —
        контроль для него темповая отправка в _print_boxes, сюда не заходит.

        При печати (sock передан) статус запрашивается ПО ТОМУ ЖЕ СОКЕТУ.
        """
        printer_addr = f"{task.printer_ip}:{task.printer_port}"

        status = await self._query_status(task, sock, timeout=1.0)

        if not status.get('ok'):
            # Сбой статуса не останавливает печать (следующая отправка сама
            # выявит обрыв). Логируем только при смене ошибки, чтобы не
            # засорять консоль одинаковыми сообщениями каждую секунду.
            error = status.get('error') or 'Unknown'
            if getattr(task, '_last_buffer_error', None) != error:
                logger.warning(
                    "Не удалось получить статус принтера %s при контроле буфера: %s",
                    printer_addr,
                    error,
                )
                task._last_buffer_error = error
            return
        task._last_buffer_error = None

        if status.get('paused'):
            raise ConnectionError("Принтер перешёл в паузу во время печати")
        if status.get('partial_format'):
            raise ConnectionError("Принтер сообщает о незавершённом формате (partial format)")

        # Общий путь: флаг переполнения / количество форматов (Zebra).
        level_raw = status.get('formats_in_buffer', '0')
        level = int(level_raw) if level_raw not in ('?', '', None) else 0
        too_full = bool(status.get('buffer_full')) or (level >= BUFFER_MAX_LEVEL and level > 0)
        if not too_full:
            return

        logger.warning(
            "Буфер принтера %s заполнен (форматов: %s, флаг full: %s). "
            "Ждём снижения до %d, чтобы оставить запас этикеток...",
            printer_addr,
            level_raw,
            status.get('buffer_full'),
            BUFFER_TARGET_LEVEL,
        )
        await self._wait_for_buffer_reserve(task, printer_addr, sock)

    async def _wait_for_buffer_reserve(self, task: PrintTask, printer_addr: str, sock=None):
        """Ждать, пока буфер принтера снизится до целевого уровня запаса.

        Возобновляем отправку, не дожидаясь полного осушения:
          Zebra — уровень форматов упал ниже BUFFER_TARGET_LEVEL;
          TSC   — флаг переполнения снят.
        """
        for _ in range(int(BUFFER_WAIT_MAX_SECONDS / BUFFER_CHECK_INTERVAL)):
            if self._is_cancelled(task):
                raise ConnectionError("Задание отменено при ожидании освобождения буфера")
            await asyncio.sleep(BUFFER_CHECK_INTERVAL)

            status = await self._query_status(task, sock, timeout=1.0)
            if not status.get('ok'):
                # Сбой сети при ожидании — пусть внешний цикл переподключения
                # разберётся с соединением.
                raise ConnectionError(f"Не удалось получить статус принтера {printer_addr}: {status.get('error')}")
            if status.get('paused'):
                raise ConnectionError("Принтер перешёл в паузу во время печати")
            if status.get('partial_format'):
                raise ConnectionError("Принтер сообщает о незавершённом формате (partial format)")

            if status.get('buffer_full'):
                continue  # буфер всё ещё заполнен

            if get_driver_or_default(task.printer_type).buffer_control == 'full_flag':
                logger.info("Буфер принтера %s освободился, продолжаем", printer_addr)
                return

            level_raw = status.get('formats_in_buffer', '0')
            level = int(level_raw) if level_raw not in ('?', '', None) else 0
            if level < BUFFER_TARGET_LEVEL:
                logger.info(
                    "Буфер принтера %s: осталось %d форматов, продолжаем",
                    printer_addr,
                    level,
                )
                return

        raise ConnectionError(
            f"Буфер принтера {printer_addr} не снижается до целевого уровня "
            f"({BUFFER_TARGET_LEVEL}) за {BUFFER_WAIT_MAX_SECONDS}с"
        )

    # ------------------------------------------------------------------
    # DB status helpers
    # ------------------------------------------------------------------

    async def _mark_job_cancelled_isolated(self, job_id: UUID, printed_count: int = 0):
        """Отметить задание отменённым в отдельной сессии (если своей нет)."""
        try:
            db, gen = await self._get_db()
            try:
                await self._mark_job_cancelled(job_id, db, printed_count)
            finally:
                await self._close_db(db, gen)
        except Exception as e:
            logger.error("Не удалось обновить статус задания %s: %s", job_id, e)

    async def _mark_job_failed(self, job_id: UUID, error: str, printed_count: int = 0):
        try:
            db, gen = await self._get_db()
            job = await db.get(PrintJob, job_id)
            if job:
                job.status = 'failed'
                job.error_message = error[:500]
                job.printed_count = printed_count
                job.task_payload = None
                await db.commit()
            await self._close_db(db, gen)
        except Exception as e:
            logger.error("Не удалось обновить статус задания %s: %s", job_id, e)

    async def _mark_job_cancelled(self, job_id: UUID, db: AsyncSession, printed_count: int = 0):
        job = await db.get(PrintJob, job_id)
        if job:
            job.status = 'cancelled'
            job.error_message = 'Остановлено оператором'
            if printed_count:
                job.printed_count = printed_count
            job.task_payload = None
            await db.commit()
        logger.info("Задание %s отменено", job_id)
