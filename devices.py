# devices.py - Оптимизирана версия с кеширане и watchdog
import logging
import time
import inspect
import threading
from queue import Queue
import config
from utils.cache import DataCache

try:
    # pymodbus 3.x
    from pymodbus.client.tcp import ModbusTcpClient
    from pymodbus.client.serial import ModbusSerialClient
except ImportError:
    # fallback (по-стари версии)
    try:
        from pymodbus.client import ModbusTcpClient, ModbusSerialClient
    except ImportError:
        ModbusTcpClient = None
        ModbusSerialClient = None

logger = logging.getLogger(__name__)
# Silence noisy pymodbus internal logs (timeouts/retries)
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)


class ModbusWatchdog:
    """Watchdog за мониторинг на Modbus връзките."""
    
    def __init__(self, check_interval=5.0, max_failures=3):
        self.check_interval = check_interval
        self.max_failures = max_failures
        self.cooldown_base = float(getattr(config, "MODBUS_OFFLINE_COOLDOWN", 3.0))
        self.next_allowed = {}
        self.failure_count = {}
        self.last_check = {}
        self.running = False
        self.thread = None
    
    def start(self):
        """Стартира watchdog нишката."""
        if self.running:
            return
        
        self.running = True
        self.thread = threading.Thread(target=self._watchdog_loop, daemon=True)
        self.thread.start()
        logger.info("Modbus watchdog стартиран")
    
    def stop(self):
        """Спира watchdog нишката."""
        self.running = False
        if self.thread:
            self.thread.join(timeout=2.0)
            logger.info("Modbus watchdog спрян")
    
    def _watchdog_loop(self):
        """Основен цикъл на watchdog."""
        while self.running:
            time.sleep(self.check_interval)
            # В реална имплементация тук ще се проверяват връзките
            # и ще се опитва да се възстанови при проблеми
    

    def should_skip(self, device_name: str) -> bool:
        """Връща True ако устройството е в OFFLINE cooldown и не трябва да се правят заявки."""
        t = self.next_allowed.get(device_name)
        return t is not None and time.time() < t

    def report_failure(self, device_name):
        """Докладва грешка от устройство."""
        if device_name not in self.failure_count:
            self.failure_count[device_name] = 0

        self.failure_count[device_name] += 1
        self.last_check[device_name] = time.time()

        if self.failure_count[device_name] >= self.max_failures:
            logger.warning(
                f"Устройство {device_name} има {self.failure_count[device_name]} грешки"
            )
            # OFFLINE cooldown (backoff)
            extra = self.failure_count[device_name] - self.max_failures
            cooldown = min(30.0, self.cooldown_base * (2 ** max(0, extra)))
            self.next_allowed[device_name] = time.time() + cooldown

    def report_success(self, device_name):
        """Докладва успешна операция."""
        if self.failure_count.get(device_name, 0) > 0:
            self.failure_count[device_name] = 0
            logger.info(f"Устройство {device_name} възстановено")
            self.next_allowed.pop(device_name, None)


# Глобален watchdog инстанс
_modbus_watchdog = ModbusWatchdog()


# ------------------------------
# Помощни функции
_LAST_ERR_LOG = {}


def _bounded_modbus_timeout(raw_timeout, *, default=0.45, min_s=0.3, max_s=0.7) -> float:
    """Clamp timeout so connect/read/write calls stay within responsive bounds."""
    try:
        t = float(raw_timeout)
    except Exception:
        t = float(default)
    if t < min_s:
        return float(min_s)
    if t > max_s:
        return float(max_s)
    return float(t)


def _modbus_ctor_params():
    """Return ModbusTcpClient ctor parameter names across pymodbus variants."""
    try:
        return set(inspect.signature(ModbusTcpClient).parameters.keys())
    except Exception:
        try:
            return set(inspect.signature(ModbusTcpClient.__init__).parameters.keys())
        except Exception:
            return set()


def _mk_modbus_tcp_client(*, host, port, timeout_cfg, retries):
    """Create pymodbus TCP client with bounded timeout.

    NOTE: For pymodbus 2.x/3.x `ModbusTcpClient(..., timeout=...)` controls socket timeout.
    Some variants don't accept `retries`, so we pass it only if supported.
    """
    timeout = _bounded_modbus_timeout(timeout_cfg)
    ctor_params = _modbus_ctor_params()
    kwargs = {"port": port, "timeout": timeout}
    if "retries" in ctor_params:
        kwargs["retries"] = retries
    try:
        return ModbusTcpClient(host=host, **kwargs)
    except TypeError:
        # compatibility fallback for variants expecting positional host
        return ModbusTcpClient(host, **kwargs)

# ------------------------------
def _retry(fn, retries=None, delay=0.2, device_name="Unknown", *args, **kwargs):
    """Лек generic retry за модбус повиквания."""
    r = getattr(config, "MODBUS_RETRIES", 2) if retries is None else retries
    last = None
    
    for attempt in range(max(1, r + 1)):
        # ако е офлайн – не блокираме
        if _modbus_watchdog.should_skip(device_name):
            # Device is in OFFLINE cooldown; skip without raising to avoid GUI/log spam
            return None
        try:
            result = fn(*args, **kwargs)
            _modbus_watchdog.report_success(device_name)
            return result
        except Exception as e:
            last = e
            _modbus_watchdog.report_failure(device_name)
            # rate-limit (еднаква грешка за същото устройство)
            key = (device_name, str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logging.warning(
                    "Modbus call failed for %s (attempt %s/%s): %s",
                    device_name, attempt + 1, r + 1, e
                )
            if attempt < r:
                time.sleep(delay * (attempt + 1))
    
    raise last if last else RuntimeError(f"Modbus call failed for {device_name}")


def _choose_dev_kw(method_name: str, client_obj):
    """
    В pymodbus 3.x (вкл. 3.11.4) device id обикновено е keyword-only `device_id=`.
    Не подаваме на сляпо `slave=`/`unit=` защото в някои инсталации това гърми.

    Връщаме първия наличен параметър от signature в този приоритет:
    device_id, unit_id, slave_id, unit, slave
    """
    try:
        meth = getattr(client_obj, method_name)
        params = inspect.signature(meth).parameters
        for key in ("device_id", "unit_id", "slave_id", "unit", "slave"):
            if key in params:
                return key
    except Exception:
        pass
    return None


def _normalize_args_kwargs_for_signature(meth, args, kwargs):
    """
    Превръща подадените позиционни аргументи в keyword аргументи,
    когато target методът има keyword-only параметри (типично за pymodbus 3.x).

    Идея: минаваме по параметрите (без self) и "разпределяме" args:
    - за POSITIONAL* параметри -> оставяме позиционно
    - за KEYWORD_ONLY -> прехвърляме следващия позиционен аргумент към kwargs[param.name]
    """
    try:
        sig = inspect.signature(meth)
        params = [p for p in sig.parameters.values() if p.name != "self"]
    except Exception:
        return list(args), dict(kwargs)

    new_args = []
    new_kwargs = dict(kwargs)
    i = 0

    # ако има *args приемаме, че всичко след това може да е позиционно
    has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)

    for p in params:
        if i >= len(args):
            break

        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            new_args.append(args[i]); i += 1
            continue

        if p.kind == inspect.Parameter.KEYWORD_ONLY:
            if p.name not in new_kwargs:
                new_kwargs[p.name] = args[i]; i += 1
            continue

        if p.kind == inspect.Parameter.VAR_POSITIONAL:
            new_args.extend(args[i:]); i = len(args)
            break

    # ако са останали позиционни аргументи:
    if i < len(args):
        if has_var_pos:
            new_args.extend(args[i:])
        else:
            # оставяме ги — ще гръмне с четливо TypeError, който ще хванем по-горе
            new_args.extend(args[i:])

    return new_args, new_kwargs


def _mb_call(client_obj, method_name: str, *args, dev_id: int | None = None, **kwargs):
    """
    Единствената точка за Modbus викания (VFD + Relay).

    - Не подаваме сляпо `slave=`/`unit=`.
    - Откриваме реалния параметър от signature (най-често `device_id` в pymodbus 3.11.4).
    - Преобразуваме позиционните args към keyword-only параметри (count/value), когато е нужно.

    Това премахва:
      - unexpected keyword 'slave'
      - takes 2 positional arguments but 3 were given
    """
    if client_obj is None:
        raise ConnectionError("Modbus client is None (device offline)")

    meth = getattr(client_obj, method_name)

    # добавяме device id само ако signature го приема
    if dev_id is not None:
        kw = _choose_dev_kw(method_name, client_obj)
        if kw and kw not in kwargs:
            kwargs[kw] = dev_id

    # нормализиране на args/kwargs спрямо signature (pymodbus 3.x keyword-only)
    n_args, n_kwargs = _normalize_args_kwargs_for_signature(meth, args, kwargs)

    return meth(*n_args, **n_kwargs)

def _vfd_kwargs(self_like, method_name: str, dev_id: int) -> dict:
    """Дефанзивно извлича активния client и връща подходящия keyword."""
    cli = None
    if hasattr(self_like, "client") and self_like.client is not None:
        cli = self_like.client
    elif hasattr(self_like, "_client"):
        try:
            cli = self_like._client(next(iter(getattr(self_like, "clients", {}))))
        except Exception:
            cli = None
    
    if cli is not None:
        key = _choose_dev_kw(method_name, cli)
        if key:
            return {key: dev_id}

    # fallback: предпочитаме slave, защото при много инсталации `unit` хвърля TypeError
    return {"slave": dev_id}


# ------------------------------
# WaveshareRelay (Modbus TCP) - Оптимизиран
# ------------------------------
class WaveshareRelay:
    """Управление на Waveshare реле (Modbus TCP) с кеширане."""
    
    def __init__(self, ip=None, host=None, port=502, unit=1, demo_mode=False):
        self.host = ip or host or config.RELAY_IP
        self.port = int(port)
        self.unit = int(unit)
        self.demo_mode = bool(demo_mode)
        
        # Кеш за състоянията
        self.cache = DataCache(ttl=0.5, max_size=50)
        self._coils_cache = {}   # за демо режим
        self._kw_cache = {}
        
        # Health monitoring
        self.connection_errors = 0
        self.last_success = time.time()
        self.reconnect_attempts = 0
        self.max_reconnect_attempts = 5

        # Backoff когато устройството липсва (предпазва UI от блокиране и "log storm")
        self._offline_until = 0.0
        self._last_connect_attempt = 0.0
        self._reconnect_cooldown_s = 3.0
        
        # Async операции
        self.write_queue = Queue()
        self._start_write_worker()
        
        if self.demo_mode:
            self.client = None
            logger.info(f"[DEMO] Relay инициализиран на {self.host}:{self.port}")
        else:
            if ModbusTcpClient is None:
                raise RuntimeError("pymodbus не е инсталиран")
            
            self.client = _mk_modbus_tcp_client(
                host=self.host,
                port=self.port,
                timeout_cfg=getattr(config, "MODBUS_TIMEOUT", 0.5),
                retries=getattr(config, "MODBUS_RETRIES", 0),
            )
            self.connect()
    
    def _start_write_worker(self):
        """Стартира работник за асинхронни записи."""
        def worker():
            while True:
                try:
                    address, value, kwargs = self.write_queue.get()
                    if address is None:  # Сигнал за спиране
                        break
                    
                    self._write_coil_sync(address, value, **kwargs)
                    self.write_queue.task_done()
                except Exception as e:
                    logger.error(f"Грешка в write worker: {e}")
        
        self.write_thread = threading.Thread(target=worker, daemon=True)
        self.write_thread.start()
    
    def connect(self) -> bool:
        """Свързва се с устройството."""
        if self.demo_mode:
            return True

        # anti-storm: не правим connect 20 пъти в секунда когато устройството липсва
        now = time.time()
        self._last_connect_attempt = now
        if now < self._offline_until:
            return False

        try:
            connected = bool(self.client.connect())
            if connected:
                logger.info(f"Relay свързан успешно: {self.host}:{self.port}")
                self.connection_errors = 0
                self.reconnect_attempts = 0
                self._offline_until = 0.0
            else:
                # backoff при неуспешна връзка
                self._offline_until = now + self._reconnect_cooldown_s
            return connected
        except Exception as e:
            self.connection_errors += 1
            self._offline_until = now + self._reconnect_cooldown_s
            logger.error(f"Грешка при свързване с relay: {e}")
            return False

    def _ensure_connected(self) -> bool:
        """Бърза проверка/връзка без да блокира излишно UI."""
        if self.demo_mode:
            return True
        now = time.time()
        if now < self._offline_until:
            return False
        # ако вече има активна връзка
        try:
            if hasattr(self.client, "connected") and self.client.connected:
                return True
        except Exception:
            pass
        # иначе пробваме connect (1 опит)
        return self.connect()
    
    def is_connected(self) -> bool:
        """Проверява дали връзката е активна.

        Забележка: при pymodbus атрибутът `connected` често е False преди реална заявка.
        Затова правим лек health-check: ensure connect + read coil 0.
        """
        if self.demo_mode:
            return True

        try:
            # 1) Бърза проверка за отворен сокет (ако е налична)
            if hasattr(self.client, "is_socket_open") and callable(getattr(self.client, "is_socket_open")):
                if self.client.is_socket_open():
                    # допълнителен твърд тест
                    return self.read_coil(0) is not None

            # 2) Някои версии имат connected като property или метод
            if hasattr(self.client, "connected"):
                c = getattr(self.client, "connected")
                try:
                    if callable(c):
                        if c():
                            return self.read_coil(0) is not None
                    else:
                        if bool(c):
                            return self.read_coil(0) is not None
                except Exception:
                    pass

            # 3) Опит за connect + тестова заявка
            try:
                self.connect()
            except Exception:
                pass

            return self.read_coil(0) is not None
        except Exception:
            return False

    def health_check(self) -> dict:
        """Връща информация за здравословното състояние."""
        return {
            'connected': self.is_connected(),
            'connection_errors': self.connection_errors,
            'last_success': time.time() - self.last_success,
            'reconnect_attempts': self.reconnect_attempts,
            'demo_mode': self.demo_mode
        }
    
    def _kw(self, method_name: str, dev_id: int) -> dict:
        """Избира правилния keyword за pymodbus."""
        key = self._kw_cache.get(method_name)
        if key is None:
            # pragmatic default: предпочитаме slave (при много инсталации `unit` хвърля TypeError)
            key = _choose_dev_kw(method_name, self.client) if self.client else "slave"
            self._kw_cache[method_name] = key
        return {key: int(dev_id)} if key else {}
    
    # ---------- READ ----------
    def read_coils(self, address, count=1, use_cache=True, **kwargs):
        """Чете множество coils с опция за кеширане."""
        address = int(address)
        count = int(count)
        dev_id = int(kwargs.get("unit", kwargs.get("slave", self.unit)))
        
        # Проверка в кеша
        cache_key = f"relay_{dev_id}_coils_{address}_{count}"
        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        
        if self.demo_mode:
            # DEMO: връщаме от кеш
            result = [bool(self._coils_cache.get(address + i, False)) 
                     for i in range(count)]
            self.cache.set(cache_key, result)
            return result

        # Ако устройството липсва - не опитваме да четем постоянно (backoff)
        if not self._ensure_connected():
            return None
        
        try:
            rr = _mb_call(self.client, "read_coils", address, count, dev_id=dev_id)
            if rr and hasattr(rr, "bits"):
                result = rr.bits[:count]
                self.cache.set(cache_key, result)
                self.last_success = time.time()
                return result
        except Exception as e:
            logger.error(f"Грешка при четене на coils {address}-{address+count}: {e}")
        
        return None
    
    def read_coil(self, address, use_cache=True, **kwargs):
        """Чете единичен coil."""
        rr = self.read_coils(address, 1, use_cache, **kwargs)
        if rr is None:
            return None
        return bool(rr[0]) if rr else False
    
    # ---------- WRITE ----------
    def write_coil(self, address, value, async_write=False, **kwargs):
        """Записва coil, с опция за асинхронен запис."""
        if async_write:
            # Добавяме в опашката за асинхронен запис
            self.write_queue.put((address, value, kwargs))
            return True
        
        return self._write_coil_sync(address, value, **kwargs)
    
    def _write_coil_sync(self, address, value, **kwargs):
        """Синхронен запис на coil."""
        address = int(address)
        value = bool(value)
        dev_id = int(kwargs.get("unit", kwargs.get("slave", self.unit)))
        
        # Инвалидираме кеша за този адрес
        cache_prefix = f"relay_{dev_id}_coils_{address}"
        self.cache.clear()  # Опростено инвалидиране
        
        if self.demo_mode:
            # DEMO: запис в кеш (логването се прави на по-високо ниво,
            # за да няма дублирани записи в лога)
            self._coils_cache[address] = value
            return True

        if not self._ensure_connected():
            # Не блокираме UI/нишки с дълги connect опити
            return False
        
        try:
            rq = _mb_call(self.client, "write_coil", address, value, dev_id=dev_id)
            success = bool(rq)
            if success:
                self.last_success = time.time()
            return success
        except Exception as e:
            logger.error(f"Грешка при запис на coil {address}: {e}")
            return False
    
    def close(self):
        """Затваря връзката и спира работниците."""
        # Сигнал за спиране на write worker
        self.write_queue.put((None, None, None))
        
        if not self.demo_mode and self.client:
            try:
                self.client.close()
                logger.info("Relay връзката е затворена.")
            except Exception as e:
                logger.error(f"Грешка при затваряне на relay връзка: {e}")


# ------------------------------
# VFDMultiEthernet - Оптимизиран
# ------------------------------
class VFDMultiEthernet:
    """Управление на множество VFD през Ethernet с кеширане и health checks."""
    
    # Константи за регистри
    REGISTER_CONTROL = 0x2000
    REGISTER_FREQUENCY = 0x1000
    REG_OUTPUT_CURRENT = 0x7004
    STOP = 6
    FORWARD_OPERATION = 1
    REVERSE_OPERATION = 2
    MAX_FREQ = config.VFD_MAX_FREQUENCY
    
    def __init__(self, demo_mode=False):
        self.demo_mode = demo_mode
        self.clients = {}           # name -> ModbusTcpClient
        self.last_freq_set = {}     # name -> last Hz
        self.direction = {}         # name -> -1/0/1
        self.current = {}           # name -> A (демо)
        self.freq = {}              # name -> Hz (демо)
        self.last_update = {}       # name -> timestamp
        # Rate limit за set_freq (избягва спам по Modbus)
        self.last_cmd_time = {}     # name -> last set_freq timestamp

        # Reconnect/backoff когато VFD липсва (пази UI и логовете)
        self._offline_until = {}          # name -> timestamp
        self._last_connect_attempt = {}   # name -> timestamp
        self._reconnect_cooldown_s = 3.0
        
        # Кеширане
        self.cache = DataCache(ttl=0.8, max_size=100)
        
        # Health monitoring
        self.health_status = {}
        self.batch_reader = None
        
        # Стартираме watchdog
        global _modbus_watchdog
        _modbus_watchdog.start()
        
        vfd_ips = getattr(config, "VFD_IPS", {})
        self.vfd_ip = dict(vfd_ips)
        
        for name, ip in vfd_ips.items():
            if not demo_mode:
                if ModbusTcpClient is None:
                    raise RuntimeError("pymodbus не е инсталиран")
                
                try:
                    cli = _mk_modbus_tcp_client(
                        host=ip,
                        port=getattr(config, "MODBUS_PORT", 502),
                        timeout_cfg=getattr(config, "MODBUS_TIMEOUT", 0.8),
                        retries=getattr(config, "MODBUS_RETRIES", 0),
                    )
                    
                    if cli.connect():
                        self.clients[name] = cli
                        self.health_status[name] = "connected"
                        logger.info(f"VFD {name} свързан успешно: {ip}")
                    else:
                        self.health_status[name] = "disconnected"
                        logger.warning(f"VFD {name} не може да се свърже: {ip}")
                
                except Exception as e:
                    logger.error(f"Грешка при свързване с VFD {name}: {e}")
                    self.health_status[name] = "error"
            
            # Инициализираме състоянията
            self.last_freq_set[name] = 0.0
            self.direction[name] = 0
            self.current[name] = 0.0
            self.freq[name] = 0.0
            self.last_update[name] = time.time()
    
    def _comm_enabled(self) -> bool:
        return getattr(config, "VFD_COMM_ENABLED", True)
    
    def _get_name(self, slave: int) -> str:
        mapping = getattr(config, "VFD_INDEX_TO_KEY", {})
        return mapping.get(int(slave), f"VFD{slave}")

    def is_online(self, slave: int) -> bool:
        """Бърза проверка дали VFD е online (има валиден Modbus client).

        ВАЖНО: може да тригерира reconnect опит според backoff/cooldown логиката.
        """
        if self.demo_mode:
            return True
        name = self._get_name(slave)
        return self._client(name) is not None
    
    def _client(self, name: str):
        if self.demo_mode:
            return None

        cli = self.clients.get(name)
        # Ако има отворен сокет - ОК
        if cli is not None and getattr(cli, "is_socket_open", lambda: False)():
            return cli

        # Backoff ако устройството е OFFLINE
        now = time.time()
        if now < float(self._offline_until.get(name, 0.0)):
            return None

        # Ограничаваме опитите за connect
        last = float(self._last_connect_attempt.get(name, 0.0))
        if now - last < self._reconnect_cooldown_s:
            return None
        self._last_connect_attempt[name] = now

        ip = self.vfd_ip.get(name)
        if not ip:
            return None

        try:
            new_cli = _mk_modbus_tcp_client(
                host=ip,
                port=getattr(config, "VFD_PORT", 502),
                timeout_cfg=getattr(config, "VFD_TIMEOUT", 0.5),
                retries=getattr(config, "VFD_RETRIES", 0),
            )
            if new_cli.connect():
                self.clients[name] = new_cli
                self.health_status[name] = "connected"
                return new_cli
            else:
                self.health_status[name] = "disconnected"
                self._offline_until[name] = now + self._reconnect_cooldown_s
                return None
        except Exception:
            self.health_status[name] = "error"
            self._offline_until[name] = now + self._reconnect_cooldown_s
            return None
    
    def is_connected(self) -> bool:
        """Проверява дали всички връзки са активни."""
        if self.demo_mode:
            return True
        
        connected_clients = [
            c for c in self.clients.values() 
            if c and c.is_socket_open()
        ]
        
        all_connected = len(connected_clients) == len(self.clients)
        
        if not all_connected:
            # Проверяваме кои не са свързани
            disconnected = [
                name for name, client in self.clients.items()
                if not (client and client.is_socket_open())
            ]
            if disconnected:
                logger.warning(f"Несвързани VFD устройства: {disconnected}")
        
        return all_connected
    
    def health_check(self) -> dict:
        """Връща информация за здравословното състояние на всички VFD."""
        status = {}
        
        for name in self.clients.keys():
            if self.demo_mode:
                status[name] = {
                    'status': 'demo',
                    'last_update': self.last_update.get(name, 0),
                    'frequency': self.freq.get(name, 0),
                    'current': self.current.get(name, 0)
                }
            else:
                client = self.clients.get(name)
                if client and client.is_socket_open():
                    status[name] = {
                        'status': 'connected',
                        'last_update': self.last_update.get(name, 0),
                        'ip': client.comm_params.host
                    }
                else:
                    status[name] = {
                        'status': 'disconnected',
                        'last_update': self.last_update.get(name, 0)
                    }
        
        return status
    
    def _validate_frequency(self, slave: int, hz: float) -> float:
        """Валидира честотата."""
        if hz < 0:
            raise ValueError(f"Честотата не може да бъде отрицателна: {hz}")
        
        max_map = getattr(config, 'VFD_MAX_FREQUENCY_BY_SLAVE', {})
        max_freq = float(max_map.get(int(slave), getattr(config, 'VFD_MAX_FREQUENCY', 50.0)))
        if hz > max_freq:
            logger.warning(f"Честотата {hz} Hz надвишава максимума {max_freq} Hz за VFD{slave}")
            hz = max_freq
        
        return hz
    
    def _validate_current(self, current: float) -> bool:
        """Проверява дали тока не надвишава прага."""
        threshold = getattr(config, 'VFD_OVERLOAD_THRESHOLD', 12.0)
        if current > threshold:
            logger.error(f"ПРЕДУПРЕЖДЕНИЕ: Ток {current}A надвишава прага {threshold}A")
            return False
        return True
    
    # ---- команди ----
    def vfd_forward(self, slave: int) -> bool:
        """Стартира VFD в режим напред."""
        if not self._comm_enabled():
            return True
        
        name = self._get_name(slave)
        device_name = f"VFD{slave}"
        
        if self.demo_mode:
            self.direction[name] = 1
            self.freq[name] = abs(self.freq[name]) or 30.0
            logger.info(f"[DEMO] {device_name} напред")
            return True
        
        cli = self._client(name)
        if cli is None:
            # Offline guard + rate-limit, за да не flood-ва логовете при тест без устройства
            key = (device_name, 'vfd_forward', 'offline')
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.warning(f"{device_name} offline: пропускане на команда vfd_forward")
            return False

        def _call():
            return _mb_call(cli, "write_register", self.REGISTER_CONTROL, self.FORWARD_OPERATION, dev_id=slave)
        
        try:
            rq = _retry(_call, device_name=device_name)
            # PATCH5 safety: None (watchdog skip/cooldown) НЕ е успех
            if rq is None:
                key = (device_name, 'vfd_forward', 'none')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} не отговаря (Modbus None). Командата vfd_forward НЕ е изпълнена."
                    )
                return False

            success = not (hasattr(rq, "isError") and rq.isError())
            if not success:
                key = (device_name, 'vfd_forward', 'isError')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} Modbus грешка при vfd_forward. Командата НЕ е изпълнена."
                    )
                return False

            if success:
                self.direction[name] = 1
                self.last_update[name] = time.time()
            return success
        except Exception as e:
            # rate-limit, за да не убие GUI/log файла при offline/проблемни устройства
            key = (device_name, 'vfd_forward', str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.error(f"Грешка при forward на {device_name}: {e}")
            return False
    
    def vfd_reverse(self, slave: int) -> bool:
        """Стартира VFD в режим реверс."""
        if not self._comm_enabled():
            return True
        
        name = self._get_name(slave)
        device_name = f"VFD{slave}"
        
        if self.demo_mode:
            self.direction[name] = -1
            self.freq[name] = abs(self.freq[name]) or 30.0
            logger.info(f"[DEMO] {device_name} реверс")
            return True
        
        cli = self._client(name)
        if cli is None:
            # Offline guard + rate-limit, за да не flood-ва логовете при тест без устройства
            key = (device_name, 'vfd_reverse', 'offline')
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.warning(f"{device_name} offline: пропускане на команда vfd_reverse")
            return False

        def _call():
            return _mb_call(cli, "write_register", self.REGISTER_CONTROL, self.REVERSE_OPERATION, dev_id=slave)
        
        try:
            rq = _retry(_call, device_name=device_name)
            # PATCH5 safety: None (watchdog skip/cooldown) НЕ е успех
            if rq is None:
                key = (device_name, 'vfd_reverse', 'none')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} не отговаря (Modbus None). Командата vfd_reverse НЕ е изпълнена."
                    )
                return False

            success = not (hasattr(rq, "isError") and rq.isError())
            if not success:
                key = (device_name, 'vfd_reverse', 'isError')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} Modbus грешка при vfd_reverse. Командата НЕ е изпълнена."
                    )
                return False

            if success:
                self.direction[name] = -1
                self.last_update[name] = time.time()
            return success
        except Exception as e:
            # rate-limit, за да не убие GUI/log файла при offline/проблемни устройства
            key = (device_name, 'vfd_reverse', str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.error(f"Грешка при reverse на {device_name}: {e}")
            return False
    
    def vfd_stop(self, slave: int) -> bool:
        """Спира VFD."""
        if not self._comm_enabled():
            return True
        
        name = self._get_name(slave)
        device_name = f"VFD{slave}"
        
        if self.demo_mode:
            self.direction[name] = 0
            self.freq[name] = 0.0
            logger.info(f"[DEMO] {device_name} стоп")
            return True
        
        cli = self._client(name)
        if cli is None:
            # Offline guard + rate-limit, за да не flood-ва логовете при тест без устройства
            key = (device_name, 'vfd_stop', 'offline')
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.warning(f"{device_name} offline: пропускане на команда vfd_stop")
            return False

        def _call():
            return _mb_call(cli, "write_register", self.REGISTER_CONTROL, self.STOP, dev_id=slave)
        
        try:
            rq = _retry(_call, device_name=device_name)
            # PATCH5 safety: None (watchdog skip/cooldown) НЕ е успех
            if rq is None:
                key = (device_name, 'vfd_stop', 'none')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} не отговаря (Modbus None). Командата vfd_stop НЕ е изпълнена."
                    )
                return False

            success = not (hasattr(rq, "isError") and rq.isError())
            if not success:
                key = (device_name, 'vfd_stop', 'isError')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} Modbus грешка при vfd_stop. Командата НЕ е изпълнена."
                    )
                return False

            # success
            self.direction[name] = 0
            self.last_update[name] = time.time()
            # Инвалидираме кеша
            self.cache.clear()
            return True
        except Exception as e:
            # rate-limit, за да не убие GUI/log файла при offline/проблемни устройства
            key = (device_name, 'vfd_stop', str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.error(f"Грешка при stop на {device_name}: {e}")
            return False
    
    def vfd_set_freq(self, slave: int, hz: float) -> bool:
        """Задава честота на VFD."""
        if not self._comm_enabled():
            return True
        
        name = self._get_name(slave)
        device_name = f"VFD{slave}"
        
        # Валидация
        try:
            hz = self._validate_frequency(slave, hz)
        except ValueError as e:
            logger.error(f"Невалидна честота за {device_name}: {e}")
            return False
        

        # Rate-limit: ако честотата е почти същата и е скоро, не пращаме команда
        deadband = float(getattr(config, "VFD_SET_DEADBAND_HZ", 0.1))
        cooldown = float(getattr(config, "VFD_SET_COOLDOWN_S", 0.5))
        last_hz = float(self.last_freq_set.get(name, -9999.0))
        now = time.time()
        last_t = float(self.last_cmd_time.get(name, 0.0))
        if abs(hz - last_hz) < deadband and (now - last_t) < cooldown:
            return True

        self.last_freq_set[name] = hz
        
        if self.demo_mode:
            self.freq[name] = hz * (1 if self.direction[name] >= 0 else -1)
            logger.info(f"[DEMO] {device_name} задаване на честота {hz} Hz")
            return True
        
        # Пресмятане на raw стойност
        hz = max(0.0, min(hz, self.MAX_FREQ))
        raw = int(hz / self.MAX_FREQ * 10000)
        
        cli = self._client(name)
        if cli is None:
            # Offline guard + rate-limit, за да не flood-ва логовете при тест без устройства
            key = (device_name, 'vfd_set_freq', 'offline')
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.warning(f"{device_name} offline: пропускане на команда vfd_set_freq")
            return False

        def _call():
            return _mb_call(cli, "write_register", self.REGISTER_FREQUENCY, raw, dev_id=slave)
        
        try:
            rq = _retry(_call, device_name=device_name)
            # PATCH5 safety: None (watchdog skip/cooldown) НЕ е успех
            if rq is None:
                key = (device_name, 'vfd_set_freq', 'none')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} не отговаря (Modbus None). Командата vfd_set_freq НЕ е изпълнена."
                    )
                return False

            success = not (hasattr(rq, "isError") and rq.isError())
            if not success:
                key = (device_name, 'vfd_set_freq', 'isError')
                now = time.time()
                last_t = _LAST_ERR_LOG.get(key, 0)
                if now - last_t > 2.0:
                    _LAST_ERR_LOG[key] = now
                    logger.error(
                        f"КРИТИЧНО: {device_name} Modbus грешка при vfd_set_freq. Командата НЕ е изпълнена."
                    )
                return False

            # success
            self.last_update[name] = time.time()
            # Инвалидираме кеша за честота
            cache_key = f"{name}_freq"
            self.cache.set(cache_key, hz)
            return True
        except Exception as e:
            # rate-limit, за да не убие GUI/log файла при offline/проблемни устройства
            key = (device_name, 'vfd_set_freq', str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.error(f"Грешка при задаване на честота за {device_name}: {e}")
            return False
    
    # ---- четене ----
    def vfd_read_freq(self, slave: int, use_cache=True) -> float:
        """Чете текущата честота на VFD."""
        if not self._comm_enabled():
            return 0.0
        
        name = self._get_name(slave)
        
        # Проверка в кеша
        cache_key = f"{name}_freq"
        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        
        if self.demo_mode:
            freq = self.freq.get(name, 0.0)
            self.cache.set(cache_key, freq)
            return freq
        
        # В реална ситуация, SU800 често връща последно зададената честота
        # а не моментално измерената. Затова използваме last_freq_set
        freq = self.last_freq_set.get(name, 0.0)
        self.cache.set(cache_key, freq)
        return freq
    
    def vfd_read_current(self, slave: int, use_cache=True) -> float:
        """Чете текущия ток на VFD."""
        if not self._comm_enabled():
            return 0.0
        
        name = self._get_name(slave)
        device_name = f"VFD{slave}"
        
        # Проверка в кеша
        cache_key = f"{name}_current"
        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        
        if self.demo_mode:
            current = self.current.get(name, 0.0)
            # Имитираме някакъв ток
            if self.direction.get(name, 0) != 0:
                current = 1.2 + (slave * 0.1)
            self.cache.set(cache_key, current)
            return current

        # Ако устройството вече е в поредица от грешки – не го „спамим“ всяка итерация.
        # Това силно намалява лаг/задържане на GUI при липсващи VFD-та зад конвертори.
        cooldown = float(getattr(config, "MODBUS_DEVICE_COOLDOWN", 2.0))
        last_fail_ts = _modbus_watchdog.last_check.get(device_name, 0.0)
        fail_cnt = _modbus_watchdog.failure_count.get(device_name, 0)
        if fail_cnt >= _modbus_watchdog.max_failures and (time.time() - last_fail_ts) < cooldown:
            return float(self.cache.get(cache_key) or 0.0)
        
        cli = self._client(name)
        if cli is None:
            return float(self.cache.get(cache_key) or 0.0)

        def _call():
            return _mb_call(cli, "read_holding_registers", self.REG_OUTPUT_CURRENT, 1, dev_id=slave)
        
        try:
            rr = _retry(_call, device_name=device_name)
            if rr and not rr.isError():
                current = rr.registers[0] / 100.0
                self.cache.set(cache_key, current)
                self.last_update[name] = time.time()
                
                # Проверка за претоварване
                self._validate_current(current)
                
                return current
        except Exception as e:
            # rate-limit, за да няма log storm при OFFLINE устройства
            key = (device_name, "read_current", str(e))
            now = time.time()
            last_t = _LAST_ERR_LOG.get(key, 0)
            if now - last_t > 2.0:
                _LAST_ERR_LOG[key] = now
                logger.error(f"Грешка при четене на ток за {device_name}: {e}")
        
        return 0.0
    
    def read_all_currents(self) -> dict:
        """Чете токовете на всички VFD с една заявка (ако поддържано)."""
        currents = {}
        for slave in range(1, 6):
            currents[slave] = self.vfd_read_current(slave)
        return currents
    
    def read_all_frequencies(self) -> dict:
        """Чете честотите на всички VFD."""
        freqs = {}
        for slave in range(1, 6):
            freqs[slave] = self.vfd_read_freq(slave)
        return freqs
    
    def close(self):
        """Затваря всички връзки."""
        if not self.demo_mode:
            for name, cli in self.clients.items():
                try:
                    cli.close()
                    logger.info(f"VFD {name} връзката е затворена.")
                except Exception as e:
                    logger.error(f"Грешка при затваряне на VFD {name} връзка: {e}")
        
        # Спираме watchdog
        global _modbus_watchdog
        _modbus_watchdog.stop()