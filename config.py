import os
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

import tkinter as tk
from collections import OrderedDict

# ================================
# DEVICE (ETHERNET / MODBUS TCP)
# ================================
RELAY_IP = os.getenv('RELAY_IP', '192.168.1.200')

VFD_IPS = {
    'VFD1': os.getenv('VFD1_IP', '192.168.1.201'),   # Захранващ шнек
    'VFD2': os.getenv('VFD2_IP', '192.168.1.202'),   # Зареждащ шнек на лющачките
    'VFD3': os.getenv('VFD3_IP', '192.168.1.203'),   # Лющачка 1
    'VFD4': os.getenv('VFD4_IP', '192.168.1.204'),   # Лющачка 2
    'VFD5': os.getenv('VFD5_IP', '192.168.1.205'),   # Paddy separator
}

MODBUS_PORT = 502
MODBUS_TIMEOUT = float(os.getenv('MODBUS_TIMEOUT', '0.25'))
# Брой допълнителни опити при Modbus грешка. Общо опити = 1 + MODBUS_RETRIES.
# За работен режим препоръка: 2 (общо 3 опита) или 3 (общо 4 опита).
MODBUS_RETRIES = int(os.getenv('MODBUS_RETRIES', '2'))
MODBUS_OFFLINE_COOLDOWN = float(os.getenv('MODBUS_OFFLINE_COOLDOWN', '3.0'))
VFD_COMM_ENABLED = True  # Флаг за глобално включване/изключване на комуникацията

VFD_INDEX_TO_KEY = {1:"VFD1",2:"VFD2",3:"VFD3",4:"VFD4",5:"VFD5"}

# -------------------- UI константи --------------------
BUTTON_WIDTH = 16
BUTTON_HEIGHT = 3
BLOCK_WIDTH = 820
BLOCK_HEIGHT = 96

# Цветова палитра
COLOR_ON = "#4CAF50"      # Зелен - активно
COLOR_OFF = "#F44336"     # Червен - спряно
COLOR_IDLE = "#E3F2FD"    # Светло синьо - готовност
COLOR_WARNING = "#FFC107" # Жълт - предупреждение
COLOR_GREY = "#9E9E9E"    # Сив - неактивно

# Псевдоними за обратна съвместимост
COLOR_GREEN = COLOR_ON
COLOR_RED = COLOR_OFF
COLOR_YELLOW = COLOR_WARNING

# Шрифтове
FONT_TITLE = ("Helvetica", 12, "bold")
FONT_DATA = ("Helvetica", 10)
FONT_MEASURE = ("Helvetica", 12, "bold")
FONT_BUTTON = ("Helvetica", 10)
FONT_STATUS = ("Helvetica", 12)
FONT_ENTRY = ("Helvetica", 10)

# Разстояния
PADX = 8
PADY = 6

# Гранични стойности
VFD_MAX_FREQUENCY = 50.0  # Дефолтен максимум (fallback)
# Пер-VFD максимуми (Hz) по slave адрес
VFD_MAX_FREQUENCY_BY_SLAVE = {
    1: 50.0,
    2: 80.0,
    3: 50.0,
    4: 50.0,
    5: 50.0,
}

VFD_OVERLOAD_THRESHOLD = 12.0  # Праг за претоварване (A)

# -------------------- Последователности за старт/стоп --------------------
START_SEQUENCE = OrderedDict([
    ("Аспирация1", {"relay_coil": 2, "value": True, "delay": 0}),
    ("Аспирация2", {"relay_coil": 3, "value": True, "delay": 0}),
    ("Лющачка 1 (VFD3)", {"vfd_slave": 3, "vfd_key": "VFD3", "freq_key": "VFD3", "delay": 5000}),
    ("Лющачка 2 (VFD4)", {"vfd_slave": 4, "vfd_key": "VFD4", "freq_key": "VFD4", "delay": 5000}),
    ("Зареждащ шнек (VFD2)", {"vfd_slave": 2, "vfd_key": "VFD2", "freq_key": "VFD2", "delay": 10000}),
    # РЕЛЕТА (по технологичен ред): първо ЕЛЕВАТОР, после КАМЪКООТДЕЛИТЕЛ
    ("Елеватор1", {"relay_coil": 1, "value": True, "delay": 15000}),
    ("Захранващ шнек (VFD1)", {"vfd_slave": 1, "vfd_key": "VFD1", "freq_key": "VFD1", "delay": 20000}),
    ("Падащ сепаратор (VFD5)", {"vfd_slave": 5, "vfd_key": "VFD5", "freq_key": "VFD5", "delay": 20000}),
    ("Камъкоотделител", {"relay_coil": 0, "value": True, "delay": 25000}),
])

STOP_SEQUENCE = [
    # Спиране (по технологичен ред): първо ЕЛЕВАТОР и КАМЪКООТДЕЛИТЕЛ, накрая АСПИРАЦИИТЕ
    (("relay", 1), False, 0),    # Елеватор1
    (("relay", 0), False, 500),  # Камъкоотделител
    (("vfd", 1), 0, 1000),       # Захранващ шнек
    (("vfd", 5), 0, 1000),       # Падащ сепаратор
    (("vfd", 4), 0, 3000),       # Лющячка2
    (("vfd", 2), 0, 4000),       # Зареждащ шнек
    (("vfd", 3), 0, 4000),       # Лющячка1
    (("relay", 2), False, 5000), # Аспирация1
    (("relay", 3), False, 5000), # Аспирация2
]