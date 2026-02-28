import config
import tkinter as tk
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import messagebox

from database import initialize_recipes_db
from devices import WaveshareRelay, VFDMultiEthernet
from app import App
from config import RELAY_IP
from logs import logger
from utils import get_config_manager


def setup_logging():
    """Настройка на логването + ротация (без да променя логиката на управлението)."""
    try:
        base_dir = Path(__file__).resolve().parent
        log_dir = base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "scada.log"

        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)

        # Ако вече има handler-и (примерно от logs.py), не дублираме.
        if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
            fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

            fh = RotatingFileHandler(
                log_file,
                maxBytes=5 * 1024 * 1024,  # 5MB
                backupCount=5,
                encoding="utf-8"
            )
            fh.setFormatter(fmt)
            fh.setLevel(logging.INFO)
            root_logger.addHandler(fh)

        # Конзолен handler (ако липсва)
        if not any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers):
            sh = logging.StreamHandler()
            sh.setLevel(logging.INFO)
            sh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
            root_logger.addHandler(sh)

        logger.info(f"Логване активно. Файл: {log_file}")
    except Exception as e:
        # Последна защита — да не спира приложението
        print(f"[WARN] Неуспешна настройка на логването: {e}")


def start_health_monitor(app: App, interval: float = 5.0):
    """Лек health монитор (не променя управление) — само логва предупреждения."""
    def _run():
        while True:
            try:
                rep = app.health_check() if hasattr(app, "health_check") else {}
                relay_ok = rep.get("relay", {}).get("ok", None)
                vfd_ok = rep.get("vfd", {}).get("ok", None)

                if relay_ok is False:
                    logger.warning("HEALTH: Релейният модул не отговаря (relay_ok=False)")
                if vfd_ok is False:
                    logger.warning("HEALTH: VFD модул(и) не отговаря(т) (vfd_ok=False)")
            except Exception as e:
                logger.debug(f"HEALTH monitor грешка: {e}")
            time.sleep(interval)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    try:
        setup_logging()

        # Инициализация на база с рецепти
        initialize_recipes_db()

        # Зареждаме/създаваме config.json (ако се ползва)
        try:
            _cfg = get_config_manager()
            _ = _cfg.get("app_name", None)
        except Exception as e:
            logger.warning(f"ConfigManager: неуспешно зареждане (продължаваме): {e}")

        # Питане за демо режим
        demo_mode = messagebox.askyesno(
            "Режим на работа",
            "Желаете ли да стартирате в демо режим?\n\nДА = тестване без реални устройства\nНЕ = реални устройства"
        )

        root = tk.Tk()
        root.title("Контролен панел за поточна линия")

        # ==================== ДОБАВЕН КОД ЗА FULLSCREEN / KIOSK ====================
        def _apply_fullscreen(root, enable: bool, kiosk: bool=False):
            """Apply fullscreen. If kiosk=True -> hides taskbar & window chrome."""
            try:
                root.attributes("-fullscreen", bool(enable))
            except Exception:
                pass
            try:
                root.overrideredirect(bool(kiosk))
            except Exception:
                pass
            if enable or kiosk:
                try:
                    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
                    root.geometry(f"{sw}x{sh}+0+0")
                except Exception:
                    pass
                # кратко topmost, за да излезе НАД taskbar при някои драйвери
                try:
                    root.attributes("-topmost", True)
                    root.after(300, lambda: root.attributes("-topmost", False))
                except Exception:
                    pass
            try:
                root.focus_force()
            except Exception:
                pass

        def toggle_fullscreen(event=None):
            global _is_fullscreen, _is_kiosk
            _is_fullscreen = not bool(_is_fullscreen)
            if not _is_fullscreen:
                _is_kiosk = False
            _apply_fullscreen(root, _is_fullscreen, _is_kiosk)
            return "break"

        def toggle_kiosk(event=None):
            global _is_fullscreen, _is_kiosk
            _is_kiosk = not bool(_is_kiosk)
            if _is_kiosk:
                _is_fullscreen = True
            _apply_fullscreen(root, _is_fullscreen, _is_kiosk)
            return "break"

        def exit_fullscreen(event=None):
            global _is_fullscreen, _is_kiosk
            _is_fullscreen = False
            _is_kiosk = False
            _apply_fullscreen(root, False, False)
            return "break"

        _is_fullscreen = False
        _is_kiosk = False

        # bind_all работи и когато фокусът е в ttk.Notebook / Entry
        try:
            root.bind_all("<F11>", toggle_fullscreen)
            root.bind_all("<Control-F11>", toggle_kiosk)
            root.bind_all("<Escape>", exit_fullscreen)
        except Exception:
            pass

        # Ако искаш да стартира директно без taskbar -> разкоментирай:
        # root.after(300, lambda: _apply_fullscreen(root, True, True))
        # =======================================================================
        # ==================== ДОБАВЕН КОД ЗА FULLSCREEN ====================
        # Стартираме в fullscreen
        root.attributes('-fullscreen', True)
        
        # F11 превключва fullscreen
        def toggle_fullscreen(event=None):
            root.attributes('-fullscreen', not root.attributes('-fullscreen'))
        
        # ESC излиза от fullscreen
        def exit_fullscreen(event=None):
            root.attributes('-fullscreen', False)
        
        # Свързваме клавишите
        root.bind('<F11>', toggle_fullscreen)
        root.bind('<Escape>', exit_fullscreen)
        # ==================== КРАЙ НА ДОБАВЕНИЯ КОД ====================

        # === UI оптимизации за тъч и FullHD (само визуално) ===
        try:
            import tkinter.font as tkfont
            from tkinter import ttk

            BASE_FONT_SIZE = 12
            touch_pad_y = 12
            touch_pad_x = 18

            for fname in ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
                          "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
                          "TkIconFont", "TkTooltipFont"):
                try:
                    f = tkfont.nametofont(fname)
                    size = f.cget("size")
                    new_size = max(abs(int(size)), BASE_FONT_SIZE)
                    f.configure(size=new_size)
                except Exception:
                    pass

            style = ttk.Style()
            try:
                if "clam" in style.theme_names():
                    style.theme_use("clam")
            except Exception:
                pass

            style.configure("TButton", padding=(touch_pad_x, touch_pad_y))
            style.configure("TLabel", padding=(6, 6))
            style.configure("TCombobox", padding=(6, 6))

        except Exception:
            pass

        # === Създаване на устройства ===
        relay = WaveshareRelay(RELAY_IP, demo_mode=demo_mode)
        vfd = VFDMultiEthernet(demo_mode=demo_mode)

        app = App(root, relay, vfd)

        # Лек health monitor в отделна нишка
        start_health_monitor(app, interval=5.0)

        def on_closing():
            try:
                if messagebox.askokcancel("Изход", "Сигурни ли сте, че искате да затворите приложението?"):
                    root.destroy()
            except Exception:
                root.destroy()

        root.protocol("WM_DELETE_WINDOW", on_closing)

        logger.info("Приложението стартира успешно")
        root.mainloop()

    except Exception as e:
        logger.error(f"Критична грешка при стартиране на приложението: {e}")
        try:
            messagebox.showerror(
                "Критична грешка",
                f"Приложението не може да стартира:\n\n{str(e)}\n\n"
                "Моля, проверете настройките и връзките."
            )
        except Exception:
            pass
        sys.exit(1)