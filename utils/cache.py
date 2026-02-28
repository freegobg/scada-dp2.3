import time
import threading
from collections import OrderedDict
from datetime import datetime, timedelta
import logging

logger = logging.getLogger(__name__)


class DataCache:
    """Клас за кеширане на Modbus данни с ограничен живот."""
    
    def __init__(self, ttl=1.0, max_size=100):
        """
        Инициализира кеш.
        
        Args:
            ttl: Време на живот на записите в секунди
            max_size: Максимален брой записи в кеша
        """
        self.cache = OrderedDict()
        self.ttl = ttl
        self.max_size = max_size
        self.lock = threading.RLock()
        self.hits = 0
        self.misses = 0
    
    def get(self, key):
        """
        Взема стойност от кеша.
        
        Returns:
            Стойност или None ако няма в кеша или е изтекла
        """
        with self.lock:
            if key in self.cache:
                value, timestamp = self.cache[key]
                if time.time() - timestamp < self.ttl:
                    self.hits += 1
                    # Преместваме на края (LRU)
                    self.cache.move_to_end(key)
                    return value
        
        self.misses += 1
        return None
    
    def set(self, key, value):
        """Задава стойност в кеша."""
        with self.lock:
            # Ако достигнем максимума, премахваме най-стария
            if len(self.cache) >= self.max_size and key not in self.cache:
                self.cache.popitem(last=False)
            
            self.cache[key] = (value, time.time())
    
    def clear(self):
        """Изчиства кеша."""
        with self.lock:
            self.cache.clear()
    
    def cleanup(self):
        """Премахва изтеклите записи от кеша."""
        with self.lock:
            current_time = time.time()
            expired_keys = [
                key for key, (_, timestamp) in self.cache.items()
                if current_time - timestamp >= self.ttl
            ]
            for key in expired_keys:
                del self.cache[key]
            
            if expired_keys:
                logger.debug(f"Премахнати {len(expired_keys)} изтекли записи от кеша")
    
    def get_stats(self):
        """Връща статистика за кеша."""
        with self.lock:
            total = self.hits + self.misses
            hit_rate = (self.hits / total * 100) if total > 0 else 0
            return {
                'size': len(self.cache),
                'hits': self.hits,
                'misses': self.misses,
                'hit_rate': f"{hit_rate:.1f}%",
                'ttl': self.ttl
            }


class BatchModbusReader:
    """Клас за batch четения на Modbus данни."""
    
    def __init__(self, device, batch_size=5):
        self.device = device
        self.batch_size = batch_size
        self.read_queue = []
        self.lock = threading.Lock()
    
    def add_read_request(self, slave, register, count=1, callback=None):
        """Добавя заявка за четене."""
        with self.lock:
            self.read_queue.append({
                'slave': slave,
                'register': register,
                'count': count,
                'callback': callback
            })
    
    def process_batch(self):
        """Обработва всички заявки в опашката на партиди."""
        with self.lock:
            if not self.read_queue:
                return
            
            # Групиране по slave
            grouped = {}
            for req in self.read_queue:
                slave = req['slave']
                if slave not in grouped:
                    grouped[slave] = []
                grouped[slave].append(req)
            
            # Изчистваме опашката
            self.read_queue.clear()
        
        # Обработваме всяка група
        for slave, requests in grouped.items():
            self._process_slave_batch(slave, requests)
    
    def _process_slave_batch(self, slave, requests):
        """Обработва партида заявки за един slave."""
        # В реална имплементация тук ще се използва Modbus функция за multiple registers
        # Това е само примерна имплементация
        for req in requests:
            try:
                # Тук ще се извика реалното четене
                # За сега само имитираме
                if req['callback']:
                    req['callback'](None)
            except Exception as e:
                logger.error(f"Грешка при batch четене за slave {slave}: {e}")