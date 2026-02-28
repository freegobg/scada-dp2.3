import logging
from tkinter import TclError
import tkinter as tk

# -------------------- Конфигурация на логовете --------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

class TextHandler(logging.Handler):
    """Buffered обработчик за логове в Tkinter ScrolledText.

    Важно: ако логовете са много (Modbus timeout spam), директно .after(0, ...) за всеки ред
    прави огромна опашка и UI увисва. Затова буферираме и флъшваме на порции.
    """

    def __init__(self, text_widget, flush_ms: int = 100, max_lines_per_flush: int = 200):
        super().__init__()
        self.text_widget = text_widget
        self.flush_ms = int(flush_ms)
        self.max_lines_per_flush = int(max_lines_per_flush)
        self._buf = []
        self._flush_scheduled = False

    def emit(self, record):
        try:
            msg = self.format(record)
        except Exception:
            return

        # Buffer message from any thread
        self._buf.append(msg)

        # Schedule one flush at a time
        if not self._flush_scheduled:
            self._flush_scheduled = True
            try:
                self.text_widget.after(self.flush_ms, self._flush)
            except Exception:
                self._flush_scheduled = False

    def _flush(self):
        self._flush_scheduled = False
        try:
            if not self.text_widget.winfo_exists():
                return
            self.text_widget.config(state="normal")
            n = 0
            while self._buf and n < self.max_lines_per_flush:
                msg = self._buf.pop(0)
                self.text_widget.insert(tk.END, msg + "\n")
                n += 1
            self.text_widget.see(tk.END)
            self.text_widget.config(state="disabled")
        except TclError:
            return
        except Exception:
            return

        # If still buffered, schedule next flush
        if self._buf and not self._flush_scheduled:
            self._flush_scheduled = True
            try:
                self.text_widget.after(self.flush_ms, self._flush)
            except Exception:
                self._flush_scheduled = False
