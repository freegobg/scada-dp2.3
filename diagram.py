# -*- coding: utf-8 -*-
import tkinter as tk
from config import FONT_TITLE, FONT_DATA, COLOR_ON, COLOR_OFF, COLOR_WARNING
import logging

logger = logging.getLogger(__name__)

# --- Визуални параметри ---
BLOCK_W = 200
BLOCK_H = 90
PADDING_X = 220
PADDING_Y = 130
BG = "#FFFFFF"
BORDER = "#111111"
LINE_IDLE = "#999999"
LINE_ACTIVE = "#111111"

# Позиции (v11 подредба)
POSITIONS = {
    "feed":    (50,  50),
    "elev":    (50+PADDING_X,  50),
    "stone":   (50+2*PADDING_X,50),
    "buf1":    (50+3*PADDING_X,50),
    "charge1": (50+4*PADDING_X,50),

    "asp1":    (50+2*PADDING_X,50+PADDING_Y),
    "asp2":    (50+3*PADDING_X,50+PADDING_Y),

    "husker1": (50+2*PADDING_X,50+2*PADDING_Y),
    "husker2": (50+3*PADDING_X,50+2*PADDING_Y),

    "buf2":    (50+2*PADDING_X,50+3*PADDING_Y),
    "charge2": (50+3*PADDING_X,50+3*PADDING_Y),
    "paddy":   (50+4*PADDING_X,50+3*PADDING_Y),
}

# Връзки между блоковете
LINKS = [
    ("feed","elev"),
    ("elev","stone"),
    ("stone","buf1"),
    ("buf1","charge1"),
    ("charge1","husker2"),
    ("charge1","husker1"),
    ("husker1","buf2"),
    ("husker2","charge2"),
    ("charge2","paddy"),
]

# Мапинг между имената и индексите на устройствата
DEVICE_MAPPING = {
    "feed": ("vfd", 1),      # Захранващ шнек
    "elev": ("relay", 0),    # Елеватор
    "stone": ("relay", 1),   # Камъкоотделител
    "charge1": ("vfd", 2),   # Зареждащ шнек
    "asp1": ("relay", 2),    # Аспирация 1
    "asp2": ("relay", 3),    # Аспирация 2
    "husker1": ("vfd", 3),   # Лющачка 1
    "husker2": ("vfd", 4),   # Лющачка 2
    "paddy": ("vfd", 5),     # Сепаратор
}

# Кеш на елементи
_ACTIVE = None


class Diagram:
    """Клас за управление на блоковата диаграма."""
    
    def __init__(self, app, canvas):
        self.app = app
        self.canvas = canvas
        self.blocks = {}  # name -> dict(rect, ind, meta, title)
        self.warn_id = None
        self._draw_once()
        self.refresh()
    
    def _block(self, name, x, y, label):
        """Създава графичен блок на диаграмата."""
        rect = self.canvas.create_rectangle(
            x, y, x+BLOCK_W, y+BLOCK_H, 
            outline=BORDER, width=2, fill=BG
        )
        
        ind = self.canvas.create_oval(
            x+6, y+6, x+22, y+22, 
            outline="#fff", fill=COLOR_OFF
        )
        
        title = self.canvas.create_text(
            x+BLOCK_W/2, y+BLOCK_H/2-12, 
            text=label, font=FONT_TITLE
        )
        
        meta = self.canvas.create_text(
            x+BLOCK_W/2, y+BLOCK_H-16, 
            text="", font=FONT_DATA
        )
        
        self.blocks[name] = {
            "rect": rect, 
            "ind": ind, 
            "meta": meta,
            "title": title
        }
    
    def _arrow(self, x1, y1, x2, y2):
        """Рисува стрелка между две точки."""
        self.canvas.create_line(x1, y1, x2, y2, width=2, arrow=tk.LAST)
    
    def _draw_once(self):
        """Рисува диаграмата еднократно при инициализация."""
        c = self.canvas
        
        # Блокове с техните имена
        labels = {
            "feed": "Захранващ шнек",
            "elev": "Елеватор",
            "stone": "Камъкоотделител",
            "buf1": "Буферен бункер 1",
            "charge1": "Зареждащ шнек",
            "asp1": "Аспирация 1",
            "asp2": "Аспирация 2",
            "husker1": "Лющачка 1",
            "husker2": "Лющачка 2",
            "buf2": "Буферен бункер 2",
            "charge2": "Зареждащ шнек 2",
            "paddy": "Paddy сепаратор"
        }
        
        for name, (x, y) in POSITIONS.items():
            self._block(name, x, y, labels[name])
        
        # Стрелки - ортогонални пътеки
        def mid_right(name): 
            x, y = POSITIONS[name]
            return (x+BLOCK_W, y+BLOCK_H/2)
        
        def mid_left(name):
            x, y = POSITIONS[name]
            return (x, y+BLOCK_H/2)
        
        def bottom_mid(name):
            x, y = POSITIONS[name]
            return (x+BLOCK_W/2, y+BLOCK_H)
        
        def top_mid(name):
            x, y = POSITIONS[name]
            return (x+BLOCK_W/2, y)
        
        # Права в линия
        self._arrow(*mid_right("feed"), *mid_left("elev"))
        self._arrow(*mid_right("elev"), *mid_left("stone"))
        self._arrow(*mid_right("stone"), *mid_left("buf1"))
        self._arrow(*mid_right("buf1"), *mid_left("charge1"))
        
        # charge1 надолу и вляво към huskers (П-образна пътека)
        x1, y1 = mid_right("charge1")
        x2, y2 = top_mid("husker2")
        self._arrow(x1, y1, x1, y2)
        self._arrow(x1, y2, x2, y2)
        
        x3, y3 = top_mid("husker1")
        self._arrow(x1, y1, x1, y3)
        self._arrow(x1, y3, x3, y3)
        
        # husker1 надолу към buf2; husker2 към charge2 и после към paddy
        self._arrow(*bottom_mid("husker1"), *top_mid("buf2"))
        self._arrow(*bottom_mid("husker2"), *top_mid("charge2"))
        self._arrow(*mid_right("charge2"), *mid_left("paddy"))
        
        # Легенда
        c.create_text(
            POSITIONS["paddy"][0]+BLOCK_W/2, 
            POSITIONS["paddy"][1]+BLOCK_H+24,
            text="Изход: облуштени зърна", 
            font=FONT_DATA
        )
        
        c.create_text(
            POSITIONS["asp1"][0], 
            POSITIONS["asp1"][1]-24,
            text="Връщане: неолющени", 
            font=FONT_DATA, 
            anchor="w"
        )
        
        # Предупреждение (вляво-горе)
        self.warn_id = c.create_text(
            150, 100, 
            text="⚠ Провери утечката", 
            fill="red", 
            font=("Arial", 14, "bold"), 
            anchor="w"
        )
        c.itemconfigure(self.warn_id, state="hidden")
        
        # Скрол зона
        c.config(scrollregion=c.bbox("all"))
    
    def _set(self, name, status, freq=None, curr=None, is_relay=False):
        """Задава състоянието на конкретен блок."""
        if name not in self.blocks:
            return
        
        b = self.blocks[name]
        
        if status == "run":
            color = COLOR_ON
            meta = "ВКЛ" if is_relay else f"Hz: {freq:.1f}  A: {curr:.2f}"
        elif status == "ready":
            color = COLOR_WARNING
            meta = "Готов"
        elif status == "warning":
            color = COLOR_WARNING
            meta = "ПРЕДУПРЕЖДЕНИЕ"
        else:
            color = COLOR_OFF
            meta = "ИЗКЛ"
        
        self.canvas.itemconfig(b["rect"], fill=BG)
        self.canvas.itemconfig(b["ind"], fill=color)
        self.canvas.itemconfig(b["meta"], text=meta)
    
    def refresh(self):
        """Обновява състоянията на всички блокове."""
        try:
            # Вземаме данни от приложението
            for block_name, (dev_type, dev_idx) in DEVICE_MAPPING.items():
                try:
                    if dev_type == "vfd":
                        freq = self.app.vfd.vfd_read_freq(dev_idx)
                        curr = self.app.vfd.vfd_read_current(dev_idx)
                        is_running = abs(freq) > 0.1
                        
                        status = "run" if is_running else "stop"
                        if curr > 10.0:  # Предупреждение при висок ток
                            status = "warning"
                        
                        self._set(block_name, status, freq, curr, False)
                    
                    elif dev_type == "relay":
                        state = self.app.relay.read_coil(dev_idx)
                        status = "run" if state else "stop"
                        self._set(block_name, status, is_relay=True)
                
                except Exception as e:
                    logger.error(f"Грешка при обновяване на {block_name}: {e}")
                    self._set(block_name, "stop", is_relay=(dev_type == "relay"))
            
            # Буферните блокове наследяват състоянието
            buf1_state = "run" if self.app.relay.read_coil(1) else "stop"
            self._set("buf1", buf1_state, is_relay=True)
            
            husker1_running = abs(self.app.vfd.vfd_read_freq(3)) > 0.1
            husker2_running = abs(self.app.vfd.vfd_read_freq(4)) > 0.1
            buf2_state = "run" if (husker1_running or husker2_running) else "stop"
            self._set("buf2", buf2_state, is_relay=True)
            
            # Проверка за предупреждения
            curr3 = self.app.vfd.vfd_read_current(3)
            curr4 = self.app.vfd.vfd_read_current(4)
            self.canvas.itemconfigure(
                self.warn_id, 
                state="normal" if max(curr3, curr4) > 3.0 else "hidden"
            )
            
        except Exception as e:
            logger.error(f"Грешка при обновяване на диаграмата: {e}")


def draw_blocks(app):
    """Инициализира диаграмата."""
    global _ACTIVE
    c = getattr(app, "canvas", None)
    if c is None:
        logger.error("Canvas не е намерен в приложението")
        return None
    
    _ACTIVE = Diagram(app, c)
    return _ACTIVE


def refresh_blocks():
    """Обновява диаграмата."""
    global _ACTIVE
    if _ACTIVE:
        _ACTIVE.refresh()


def attach_autoscale(app):
    """Закача автоматично скалиране към канваса (placeholder)."""
    # В бъдеще може да се имплементира автоматично скалиране
    pass