import config
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText
import logging
import time
import threading
import os
import json
from config import *

# ---------------- DP2.3 patch: ensure AUTO relay start order includes Vibrosito (Relay4) and Elevator2 (Relay5) ----------------
# Desired relay order in AUTO/HYBRID start (common for all recipes):
#   Relay2 (Asp1) -> Relay3 (Asp2) -> Relay0 (Elevator1) -> Relay4 (Vibrosito) -> Relay5 (Elevator2) -> Relay1 (Stone separator)
try:
    if isinstance(globals().get("START_SEQUENCE"), dict):
        _ss = START_SEQUENCE

        # detect existing relay delays to infer step (fallback 3000ms)
        _relay_delays = sorted([
            int(v.get("delay", 0)) for v in _ss.values()
            if isinstance(v, dict) and "relay_coil" in v
        ])
        _step = 3000
        if len(_relay_delays) >= 2:
            d = _relay_delays[1] - _relay_delays[0]
            if 500 <= d <= 10000:
                _step = int(d)

        _order = [2, 3, 0, 4, 5, 1]
        # map coil -> desired delay
        _want_delay = {coil: i * _step for i, coil in enumerate(_order)}

        # update existing relay entries delays
        for _k, _v in list(_ss.items()):
            if not isinstance(_v, dict) or "relay_coil" not in _v:
                continue
            try:
                _c = int(_v.get("relay_coil"))
            except Exception:
                continue
            if _c in _want_delay:
                _v["delay"] = int(_want_delay[_c])

        # ensure missing Relay4/Relay5 entries exist
        _existing_coils = set()
        for _v in _ss.values():
            if isinstance(_v, dict) and "relay_coil" in _v:
                try:
                    _existing_coils.add(int(_v.get("relay_coil")))
                except Exception:
                    pass

        def _mk_key(coil: int) -> str:
            # choose a non-colliding key name
            base = f"relay_{coil}"
            if base not in _ss:
                return base
            n = 2
            while f"{base}_{n}" in _ss:
                n += 1
            return f"{base}_{n}"

        for _coil in (4, 5):
            if _coil not in _existing_coils:
                _ss[_mk_key(_coil)] = {
                    "delay": int(_want_delay[_coil]),
                    "relay_coil": int(_coil),
                    "value": True,
                }
except Exception:
    # never block startup from this optional patch
    pass

from database import fetch_recipes, add_recipe, update_recipe, delete_recipe
from devices import WaveshareRelay, VFDMultiEthernet
from logs import TextHandler
from block_diagram import draw_blocks, attach_autoscale, refresh_blocks
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

logger = logging.getLogger(__name__)


def safe_showerror(title: str, msg: str):
    """Безопасно показване на messagebox, без да спира приложението при грешка."""
    try:
        messagebox.showerror(title, msg)
    except Exception as e:
        logger.error("safe_showerror failed: %s (%s)", msg, e)



class App:
    def _setup_touch_ui(self):
        # Touch/FullHD UI setup (visual only; no logic changes)
        try:
            self.root.update_idletasks()
            # Try to use maximized window on Windows; fallback to 1920x1080
            try:
                self.root.state('zoomed')
            except Exception:
                pass
            try:
                sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
                if sw >= 1280 and sh >= 720:
                    self.root.geometry(f"{min(sw,1920)}x{min(sh,1080)}")
            except Exception:
                pass
            # Make top-level grid responsive
            for i in range(4):
                try:
                    self.root.grid_columnconfigure(i, weight=1)
                except Exception:
                    pass
            for i in range(4):
                try:
                    self.root.grid_rowconfigure(i, weight=1)
                except Exception:
                    pass
            # Slightly larger system fonts for touch
            try:
                import tkinter.font as tkfont
                for fname in ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont", "TkHeadingFont"):
                    try:
                        f = tkfont.nametofont(fname)
                        f.configure(size=max(14, f.cget("size")))  # Увеличено за touch
                    except Exception:
                        pass
            except Exception:
                pass
        except Exception:
            pass

    def _add_status_header(self, parent):
        # Header bar with title + live clock
        import tkinter as tk
        from datetime import datetime

        bar = tk.Frame(parent, bg="#e6e9ef", height=60, bd=1, relief="groove")  # Увеличена височина
        bar.pack(side="top", fill="x")

        self._title_lbl = tk.Label(
            bar,
            text="СИСТЕМА ЗА ЛЮЩЕНЕ НА ЛИМЕЦ",
            font=("Helvetica", 18, "bold"),  # Увеличено
            bg="#e6e9ef"
        )
        self._title_lbl.pack(side="left", padx=20, pady=8)  # Увеличени разстояния

        self._clock_lbl = tk.Label(bar, text="", font=("Helvetica", 16), bg="#e6e9ef")  # Увеличено
        self._clock_lbl.pack(side="right", padx=20, pady=8)  # Увеличени разстояния

        def _tick():
            try:
                self._clock_lbl.config(text=datetime.now().strftime("%d.%m.%Y  %H:%M:%S"))
            finally:
                parent.after(1000, _tick)

        _tick()
        return bar

    def _btn(self, parent, *args, **kwargs):
        """Unified button for touch (keeps logic intact)"""
        import tkinter as tk
        kwargs.setdefault("width", 18)  # Увеличено за touch
        kwargs.setdefault("height", 2)
        if "font" not in kwargs:
            kwargs["font"] = ("Helvetica", 14, "bold")  # Увеличено за touch
        return tk.Button(parent, *args, **kwargs)

    """Основен клас за управление на PLC и VFD устройства."""
    def __init__(self, root, relay: WaveshareRelay, vfd: VFDMultiEthernet):
        self.root = root
        # Recipe form entries (always initialized to avoid AttributeError)
        self.recipe_entries = {}
        # Touch/FullHD visuals
        self._setup_touch_ui()
        self._header = self._add_status_header(self.root)
        self.relay = relay
        self.vfd = vfd

        self.runtime_cfg = self._read_config_json()
        self.auto_sequence_running = False

        self.stop_sequence_in_progress = False

        # PATCH7: retry policy при runtime отпадане на устройство
        # (изискване: 3 опита през 2 секунди)
        self.runtime_retry_attempts = int(getattr(config, "RUNTIME_RETRY_ATTEMPTS", 3))
        self.runtime_retry_interval_ms = int(getattr(config, "RUNTIME_RETRY_INTERVAL_MS", 2000))
        self.mode_var = tk.IntVar(value=2)
        self.recipe_var = tk.StringVar()
        # При смяна на избраната рецепта обновяваме етикетите в 'Настройки'
        try:
            self.recipe_var.trace_add('write', lambda *_: self._on_recipe_changed())
        except Exception:
            pass
        self.after_jobs = []

        # --- Status snapshot + background poller (UI never блокира от Modbus) ---
        self._status_lock = threading.Lock()
        self._status_snapshot = {
            'vfd': {i: {'freq': 0.0, 'curr': 0.0} for i in range(1, 6)},
            'relay': {i: False for i in range(0, 4)},
            'ts': 0.0,
            'errors': {}
        }
        self._poll_interval_s = 0.5  # polling за токове/честоти/релета
        self._poller_stop = threading.Event()
        self._poller_thread = threading.Thread(target=self._poller_loop, daemon=True)
        self._poller_thread.start()

        # --- Connection status cache (is_connected може да прави I/O; НЕ в UI thread) ---
        self._conn_lock = threading.Lock()
        self._conn_status = {'relay_ok': None, 'vfd_ok': None, 'ts': 0.0}
        self._conn_check_interval_s = 2.0
        self._conn_checker_stop = threading.Event()
        self._conn_checker_thread = threading.Thread(target=self._connection_checker_loop, daemon=True)
        self._conn_checker_thread.start()


        self._last_blocks_draw = 0.0

        self.auto_update_id = None
        self.hybrid_control_id = None
        self.adjustment_interval = 5000
        self.rows = [
            [{"name": "Захранващ шнек (VFD1)", "type": "vfd", "slave_id": 1}],
            [{"name": "Зареждащ шнек (VFD2)", "type": "vfd", "slave_id": 2}],
            [{"name": "Лющачка 1 (VFD3)", "type": "vfd", "slave_id": 3}],
            [{"name": "Лющачка 2 (VFD4)", "type": "vfd", "slave_id": 4}],
            [{"name": "Падащ сепаратор (VFD5)", "type": "vfd", "slave_id": 5}],
            [{"name": "Елеватор1 (Relay1)", "type": "relay", "coil": 0}],
            [{"name": "Камъкоотделител (Relay2)", "type": "relay", "coil": 1}],
            [{"name": "Аспирация1 (Relay3)", "type": "relay", "coil": 2}],
            [{"name": "Аспирация2 (Relay4)", "type": "relay", "coil": 3}],
        ]

        self.block_rects = {}
        self.block_items = {}
        self.vfd_buttons = {}
        self.relay_buttons = {}

        self.recipes_data = {}
        self.connection_status_label = None

        self.target_curr_vfd2 = 1.0
        self.target_curr_vfd3 = 1.0
        self.adjustment_step = 0.5

        self.vfd_status_labels = {}
        self.vfd_on_buttons = {}
        self.vfd_off_buttons = {}
        self.vfd_rev_buttons = {}

        self.relay_start_buttons = {}
        self.relay_stop_buttons = {}

        self.vfd_freq_entries = {}
        self.vfd_curr_entries = {}

        self.figures = {}
        self.canvases = {}
        self.axs = {}

        self.data_history = {i: {'freq': [], 'current': [], 'time': []} for i in range(1, 6)}
        self.start_time = time.time()

        # Инициализиране на атрибути за бутони
        self.btn_start = None
        self.btn_stop = None
        self.btn_update = None

        # Дефинираме кои VFD са активни в различните режими
        self.manual_mode_vfds = [1, 2, 3, 4, 5]  # Всички в ръчен режим
        # В хибриден: VFD2 е автоматично регулиран, VFD3/VFD4 са фиксирани по рецептата, VFD1/VFD5 са операторски (може да се коригират)
        self.hybrid_mode_auto_vfds = [2]          # автоматичен (зареждащ шнек)
        self.hybrid_mode_fixed_vfds = [3, 4]     # фиксирани по рецептата (лющачки)
        self.hybrid_mode_manual_vfds = [1, 5]    # операторски в хибриден (захранващ/сепаратор)

        try:
            self.setup_ui()
            self.setup_recipes()
            self.update_connection_status()
            self.auto_update()  # Започваме авто-обновяване веднага
            # Preflight: блокира AUTO/HYBRID при старт ако липсва relay/VFD
            self._advanced_locked = False
            self._startup_missing = []
            self._last_block_log_t = 0.0
            try:
                self.root.after(800, self._startup_lock_advanced_modes)
            except Exception:
                pass
        except Exception as e:
            logger.error(f"Грешка при инициализация на UI: {e}")
            messagebox.showerror("Грешка", f"Грешка при инициализация на UI: {e}")
            raise

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _snapshot_get(self):
        """Връща копие на последния snapshot със статус (без Modbus вътре)."""
        with self._status_lock:
            return {
                'vfd': {k: dict(v) for k, v in self._status_snapshot.get('vfd', {}).items()},
                'relay': dict(self._status_snapshot.get('relay', {})),
                'ts': float(self._status_snapshot.get('ts', 0.0)),
                'errors': dict(self._status_snapshot.get('errors', {})),
            }

    def _rl_log(self, key, level, msg, interval=5.0):
        """Rate-limited logging helper (prevents UI freeze from log floods)."""
        now = time.time()
        d = getattr(self, "_err_rl", None)
        if d is None:
            self._err_rl = {}
            d = self._err_rl
        last = d.get(key, 0.0)
        if now - last >= interval:
            d[key] = now
            try:
                getattr(logger, level)(msg)
            except Exception:
                logger.info(msg)


    def _poller_loop(self):
        """Фонов polling на VFD/реле статуса. НИКОГА не се вика Tkinter оттук."""
        last_ok = time.time()
        while not self._poller_stop.is_set():
            t0 = time.time()
            vfd_data = {}
            relay_data = {}
            errors = {}
            # --- VFDs ---
            for slave in range(1, 6):
                try:
                    freq = self.vfd.vfd_read_freq(slave)
                    curr = self.vfd.vfd_read_current(slave)
                    if freq is None:
                        freq = self._status_snapshot['vfd'][slave]['freq']
                    if curr is None:
                        curr = self._status_snapshot['vfd'][slave]['curr']
                    vfd_data[slave] = {'freq': float(freq), 'curr': float(curr)}
                except Exception as e:
                    errors[f'vfd{slave}'] = str(e)
            # --- Relays (0..3) ---
            try:
                # Prefer bulk read to reduce socket churn / WinError 10054
                bits = None
                try:
                    bits = self.relay.read_coils(0, 4)
                except Exception:
                    bits = None

                if bits is not None and isinstance(bits, (list, tuple)) and len(bits) >= 4:
                    for coil in range(0, 4):
                        relay_data[coil] = bool(bits[coil])
                else:
                    # Fallback: individual reads
                    for coil in range(0, 4):
                        try:
                            st = self.relay.read_coil(coil)
                            if st is None:
                                st = self._status_snapshot['relay'].get(coil, False)
                            relay_data[coil] = bool(st)
                        except Exception as e:
                            errors[f'relay{coil}'] = str(e)
            except Exception as e:
                # Do not explode poller on relay errors
                errors['relay'] = str(e)

            # commit
            with self._status_lock:
                if vfd_data:
                    self._status_snapshot['vfd'].update(vfd_data)
                if relay_data:
                    self._status_snapshot['relay'].update(relay_data)
                self._status_snapshot['ts'] = time.time()
                self._status_snapshot['errors'] = errors
            if not errors:
                last_ok = time.time()
            # sleep remainder
            dt = time.time() - t0
            sleep_s = max(0.05, self._poll_interval_s - dt)
            self._poller_stop.wait(sleep_s)


    def _connection_checker_loop(self):
        """Фонов health check за is_connected(), за да не блокира Tk main thread."""
        while not self._conn_checker_stop.is_set():
            try:
                relay_ok = bool(self.relay.is_connected())
            except Exception:
                relay_ok = False
            try:
                vfd_ok = bool(self.vfd.is_connected())
            except Exception:
                vfd_ok = False
            with self._conn_lock:
                self._conn_status = {
                    'relay_ok': relay_ok,
                    'vfd_ok': vfd_ok,
                    'ts': time.time(),
                }
            self._conn_checker_stop.wait(self._conn_check_interval_s)

    def _connection_snapshot(self):
        """Връща моментна снимка на последния connection status (без I/O)."""
        try:
            with self._conn_lock:
                return dict(self._conn_status)
        except Exception:
            return {'relay_ok': None, 'vfd_ok': None, 'ts': 0.0}

    def setup_ui(self):
        """Настройка на основните UI компоненти с табове."""
        try:
            self.root.state('zoomed')
        except Exception:
            pass
        try:
            self.root.geometry("1920x1080")
        except Exception:
            pass

        logger.info("Инициализация на UI компоненти")
        self.root.title("Контролен панел за PLC и VFD")
        self.root.configure(bg="#F5F5F5")

        # Notebook с всички табове
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=PADX, pady=PADY)

        # --- Таб 1: Блокова схема ---
        self.canvas_frame = tk.Frame(self.notebook, bg="white")
        self.notebook.add(self.canvas_frame, text="Блокова схема")
        self.setup_canvas()

        # --- Таб 2: Настройки ---
        self.ctrl_frame = tk.Frame(self.notebook, bg="#ECEFF1", relief=tk.RAISED, borderwidth=2)
        self.notebook.add(self.ctrl_frame, text="Настройки")
        self.setup_controls()

        # --- Таб 3: Рецепти ---
        self.recipe_frame = tk.Frame(self.notebook, bg="#ECEFF1", relief=tk.RAISED, borderwidth=2)
        self.notebook.add(self.recipe_frame, text="Създаване на рецепта")
        self.setup_controls_recipes()

        # --- Таб 4: Графики ---
        self.graphs_frame = tk.Frame(self.notebook, bg="#ECEFF1", relief=tk.RAISED, borderwidth=2)
        self.notebook.add(self.graphs_frame, text="Графики на мониторинг")
        self.setup_graphs_tab()

        # --- Таб 5: Логове ---
        self.log_frame = tk.Frame(self.notebook, bg="#ECEFF1", relief=tk.RAISED, borderwidth=2)
        self.notebook.add(self.log_frame, text="Логове")
        self.setup_log_window()

        # Статус бар
        self.status_bar = tk.Label(self.root, text="Статус: Инициализация...", relief=tk.SUNKEN, anchor=tk.W,
                                  font=("Helvetica", 12), bg="#E3F2FD")  # Увеличено
        self.status_bar.pack(side=tk.BOTTOM, fill=tk.X)

        # Обновяване на визуализацията
        refresh_blocks()
        self._start_ui_timers()  # periodic UI + block refresh

        try:
            self.set_vfd_names()
        except Exception:
            pass

    def setup_canvas(self):
        """Настройка на канваса за блокова схема в Таб 1."""
        self.canvas = tk.Canvas(self.canvas_frame, bg="white", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        try:
            attach_autoscale(self.canvas)
        except Exception:
            pass

        v_scrollbar = tk.Scrollbar(self.canvas_frame, orient="vertical", command=self.canvas.yview)
        v_scrollbar.pack(side="right", fill="y")
        h_scrollbar = tk.Scrollbar(self.canvas_frame, orient="horizontal", command=self.canvas.xview)
        h_scrollbar.pack(side="bottom", fill="x")
        self.canvas.configure(yscrollcommand=v_scrollbar.set, xscrollcommand=h_scrollbar.set)

        # Рисуване на блоковата схема
        draw_blocks(self.canvas)

    def setup_controls(self):
        """Настройка на контролите за настройки в Таб 2 - ОПТИМИЗИРАНА ВЕРСИЯ."""
        logger.info("Настройка на контролния панел за настройки")
        
        # Основна рамка в таба "Настройки"
        main_frame = tk.Frame(self.ctrl_frame, bg="#ECEFF1")
        main_frame.pack(fill="both", expand=True, padx=1, pady=1)

        # ========== ГОРЕН РЕД: КОНТРОЛИ ==========
        top_frame = tk.Frame(main_frame, bg="#ECEFF1")
        top_frame.pack(fill="x", pady=(0, 15))

        # --- ЛЯВО: Режим на работа ---
        left_top = tk.Frame(top_frame, bg="#ECEFF1")
        left_top.pack(side="left", fill="y", padx=(20, 20))

        mode_frame = tk.LabelFrame(left_top, text=" РЕЖИМ ", bg="#ECEFF1", 
                                  font=("Helvetica", 12, "bold"), padx=14, pady=6)
        mode_frame.pack(fill="both")

        mode_font = ("Helvetica", 10)
        tk.Radiobutton(mode_frame, text="РЪЧЕН", variable=self.mode_var, value=2, 
                       bg="#ECEFF1", font=mode_font, command=self.toggle_mode).pack(side="left", padx=8, pady=3)
        tk.Radiobutton(mode_frame, text="АВТОМАТ.", variable=self.mode_var, value=1, 
                       bg="#ECEFF1", font=mode_font, command=self.toggle_mode).pack(side="left", padx=8, pady=3)
        tk.Radiobutton(mode_frame, text="ХИБРИДЕН", variable=self.mode_var, value=3, 
                       bg="#ECEFF1", font=mode_font, command=self.toggle_mode).pack(side="left", padx=8, pady=3)

        # --- ЦЕНТЪР: Бутони за рецепти ---
        center_top = tk.Frame(top_frame, bg="#ECEFF1")
        center_top.pack(side="left", fill="both", expand=True)

        recipe_btn_frame = tk.Frame(center_top, bg="#ECEFF1")
        recipe_btn_frame.pack(anchor="center", pady=2)

        recipe_btn_opts = {"font": ("Helvetica", 10, "bold"), "width": 20, "height": 2, "pady": 6}
        
        tk.Button(recipe_btn_frame, text="📋 ИЗБОР РЕЦЕПТА", bg="#FFF59D", 
                  command=self.select_recipe, **recipe_btn_opts).pack(side="left", padx=4)
        tk.Button(recipe_btn_frame, text="⬇ ЗАРЕДИ РЕЦЕПТА", bg="#AED581", 
                  command=self.load_selected_recipe, **recipe_btn_opts).pack(side="left", padx=4)

        # --- ДЯСНО: Основни бутони ---
        right_top = tk.Frame(top_frame, bg="#ECEFF1")
        right_top.pack(side="right", fill="y", padx=(20, 0))

        button_opts = {"font": ("Helvetica", 11, "bold"), "width": 14, "height": 2, "pady": 6}
        
        self.btn_start = tk.Button(right_top, text="▶ СТАРТ", bg=COLOR_ON, fg="white", 
                                  command=self.start_process, **button_opts)
        self.btn_start.pack(side="left", padx=4)
        
        self.btn_stop = tk.Button(right_top, text="■ СТОП", bg=COLOR_OFF, fg="white",
                                 command=self.stop_process, **button_opts)
        self.btn_stop.pack(side="left", padx=4)

        # ========== ОСНОВНА ОБЛАСТ ЗА VFD КОНТРОЛИ ==========
        controls_frame = tk.Frame(main_frame, bg="#FFFFFF", relief="groove", borderwidth=1)
        controls_frame.pack(fill="both", expand=True, pady=(0, 10))

        # Създаване на grid_frame
        grid_frame = tk.Frame(controls_frame, bg="#ECEFF1")
        grid_frame.pack(fill="both", expand=True, padx=1, pady=1)

        # Конфигуриране на grid
        for i in range(6):
            grid_frame.grid_columnconfigure(i, weight=1)
        for i in range(20):
            grid_frame.grid_rowconfigure(i, weight=1)

        row_i = 0
        
        # --- VFD КОНТРОЛИ - КОМПАКТНА ВЕРСИЯ ---
        vfd_configs = [
            {"num": 1, "name": "ЗАХРАНВАЩ ШНЕК"},
            {"num": 2, "name": "ЗАРЕЖДАЩ ШНЕК"}, 
            {"num": 3, "name": "ЛЮЩАЧКА 1"},
            {"num": 4, "name": "ЛЮЩАЧКА 2"}, 
            {"num": 5, "name": "СЕПАРАТОР"}
        ]

        # (v14k) Рестартираме речниците за етикетите при всяко изграждане на таба
        self.recipe_freq_labels = {}
        self.current_freq_labels = {}
        self.vfd_freq_labels = {}

        for vfd in vfd_configs:
            vfd_num = vfd["num"]
            
            # Основен ред за VFD контроли
            vfd_frame = tk.Frame(grid_frame, bg="#ECEFF1")
            vfd_frame.grid(row=row_i, column=0, columnspan=6, sticky="ew", padx=2, pady=3)

            # === ЛЯВО: Име на VFD ===
            name_frame = tk.Frame(vfd_frame, bg="#E3F2FD", relief="raised", borderwidth=1)
            name_frame.pack(side="left", padx=(4, 8), pady=2)
            
            tk.Label(name_frame, text=f"VFD{vfd_num}: {vfd['name']}", 
                    bg="#E3F2FD", font=("Helvetica", 14, "bold"),
                    width=30, anchor="w", padx=8, pady=4
            ).pack()

            # === ЦЕНТЪР: Честоти ===
            freq_frame = tk.Frame(vfd_frame, bg="#FAFAFA", relief="sunken", borderwidth=1)
            freq_frame.pack(side="left", padx=8, pady=2)

            # Горен ред: Зададена честота
            recipe_freq_row = tk.Frame(freq_frame, bg="#FAFAFA")
            recipe_freq_row.pack(fill="x", pady=1)
            
            tk.Label(recipe_freq_row, text="Рецепта:", 
                    bg="#FAFAFA", font=("Helvetica", 12, "bold"),
                    width=40, anchor="w"
            ).pack(side="left", padx=2)
            recipe_freq_label = tk.Label(recipe_freq_row, text="0.0 Hz", 
                                       bg="#E8F5E8", font=("Helvetica", 12, "bold"),
                                       width=12, relief="solid", borderwidth=1)
            recipe_freq_label.pack(side="left", padx=2)
            self.recipe_freq_labels[vfd_num] = recipe_freq_label

            # Долен ред: Моментна честота с контроли
            current_freq_row = tk.Frame(freq_frame, bg="#FAFAFA")
            current_freq_row.pack(fill="x", pady=1)

            tk.Label(current_freq_row, text="Моментна:", 
                    bg="#FAFAFA", font=("Helvetica", 12, "bold"),
                    width=12, anchor="w"
            ).pack(side="left", padx=2)

            # Плюс/минус бутони
            pm_btn_opts = {"font": ("Helvetica", 12, "bold"), "width": 5, "height": 2, "pady": 1}
            
            btn_minus = tk.Button(current_freq_row, text="-", 
                                 command=lambda vn=vfd_num: self.adjust_freq(vn, -0.5),
                                 bg="#FF9800", fg="white", **pm_btn_opts)
            btn_minus.pack(side="left", padx=1)
            setattr(self, f'vfd{vfd_num}_minus_btn', btn_minus)

            # Дисплей на моментна честота
            freq_label = tk.Label(current_freq_row, text="0.0 Hz", 
                                 bg="#FFFFFF", font=("Helvetica", 12, "bold"),
                                 width=10, relief="solid", borderwidth=1, anchor="center")
            freq_label.pack(side="left", padx=2)
            self.vfd_freq_labels[vfd_num] = freq_label

            btn_plus = tk.Button(current_freq_row, text="+", 
                                command=lambda vn=vfd_num: self.adjust_freq(vn, 0.5),
                                bg="#4CAF50", fg="white", **pm_btn_opts)
            btn_plus.pack(side="left", padx=1)
            setattr(self, f'vfd{vfd_num}_plus_btn', btn_plus)

            # === ДЯСНО: Бутони за управление ===
            control_frame = tk.Frame(vfd_frame, bg="#ECEFF1")
            control_frame.pack(side="right", padx=(8, 0))

            # Бутони за управление
            control_btn_opts = {"font": ("Helvetica", 12, "bold"), "width": 10, "height": 2, "pady": 2}
            
            btn_on = tk.Button(control_frame, text="СТАРТ", 
                              command=lambda vn=vfd_num: self.vfd_on_btn(vn),
                              bg="#808080", fg="white", **control_btn_opts)
            btn_on.pack(side="left", padx=2)
            self.vfd_on_buttons[vfd_num] = btn_on

            btn_off = tk.Button(control_frame, text="СТОП",
                               command=lambda vn=vfd_num: self.vfd_off_btn(vn),
                               bg="#808080", fg="white", **control_btn_opts)
            btn_off.pack(side="left", padx=2)
            self.vfd_off_buttons[vfd_num] = btn_off

            btn_rev = tk.Button(control_frame, text="РЕВЕРС",
                               command=lambda vn=vfd_num: self.vfd_rev_btn(vn),
                               bg="#808080", fg="white", **control_btn_opts)
            btn_rev.pack(side="left", padx=2)
            self.vfd_rev_buttons[vfd_num] = btn_rev

            row_i += 1

            # Тънък разделител между VFD устройствата
            if vfd_num < 5:
                separator = ttk.Separator(grid_frame, orient='horizontal')
                separator.grid(row=row_i, column=0, columnspan=6, sticky="ew", pady=1)
                row_i += 1

        # Разделителна линия преди релетата
        separator = ttk.Separator(grid_frame, orient='horizontal')
        separator.grid(row=row_i, column=0, columnspan=6, sticky="ew", pady=8)
        row_i += 1

        # --- RELAY КОНТРОЛИ - ОПРОСТЕНА ВЕРСИЯ ---
        relays = [
            {"name": "ЕЛЕВАТОР", "coil": 0},
            {"name": "КАМЪКООТДЕЛИТЕЛ", "coil": 1},
            {"name": "АСПИРАЦИЯ 1", "coil": 2},
            {"name": "АСПИРАЦИЯ 2", "coil": 3},
            {"name": "ВИБРОСИТО", "coil": 4},
            {"name": "ЕЛЕВАТОР 2", "coil": 5},
        ]
        # Поставяме релетата в 1 ред (6 колони) - свити 2 пъти, за да има място за Relay5/Relay6 (CF-D1 1366x768)
        relay_frame = tk.Frame(grid_frame, bg="#ECEFF1", relief="flat", bd=0, highlightthickness=0)
        relay_frame.grid(row=row_i, column=0, columnspan=6, sticky="ew", padx=2, pady=1)

        for c in range(6):
            relay_frame.grid_columnconfigure(c, weight=1, uniform="relaycol")

        # Свити бутони (x2 по-къси), но остава touch-friendly
        relay_btn_opts = {"font": ("Helvetica", 10, "bold"), "width": 7, "height": 2, "pady": 2}

        for idx, relay in enumerate(relays):
            cc = idx  # 0..5 в един ред

            # Плоско подреждане БЕЗ бяла рамка (директно в relay_frame)
            cell = tk.Frame(relay_frame, bg="#ECEFF1")
            cell.grid(row=0, column=cc, padx=1, pady=1, sticky="nsew")

            tk.Label(
                cell,
                text=relay["name"],
                relief="raised",
                bd=1,
                bg="#E3F2FD",
                font=("Helvetica", 10, "bold"),
                anchor="center",
                padx=4,
                pady=2
            ).pack(fill="x")

            btn_row = tk.Frame(cell, bg="#ECEFF1")
            btn_row.pack(pady=1)

            start_btn = tk.Button(
                btn_row,
                text="ON",
                command=lambda c=relay["coil"]: self.relay_start_btn(c),
                bg="#808080",
                activebackground="#707070",
                fg="white",
                activeforeground="white",
                relief="raised",
                bd=1,
                highlightthickness=0,
                overrelief="raised",
                font=("Helvetica", 11, "bold"),
                width=9,
                height=2,
                pady=3
            )
            start_btn.pack(side="left", padx=2)
            self.relay_start_buttons[relay["coil"]] = start_btn

            stop_btn = tk.Button(
                btn_row,
                text="OFF",
                command=lambda c=relay["coil"]: self.relay_stop_btn(c),
                bg="#808080",
                activebackground="#707070",
                fg="white",
                activeforeground="white",
                relief="raised",
                bd=1,
                highlightthickness=0,
                overrelief="raised",
                font=("Helvetica", 11, "bold"),
                width=9,
                height=2,
                pady=3
            )
            stop_btn.pack(side="left", padx=2)
            self.relay_stop_buttons[relay["coil"]] = stop_btn


        # Актуализираме методите за управление на режимите
        self.update_status = self._create_updated_status_method()
        self.update_control_states()
        # (v14k) След като меню 'Настройки' е изградено, синхронизирай етикетите 'Рецепта: ... Hz'
        try:
            self._apply_recipe_freq_labels()
        except Exception:
            pass


    def update_control_states(self):
        """Актуализира състоянието на контролите според избрания режим."""
        mode = self.mode_var.get()
        
        # Деактивираме всички контроли първо
        for vfd_num in range(1, 6):
            # Плюс/минус бутони
            if hasattr(self, f'vfd{vfd_num}_plus_btn'):
                getattr(self, f'vfd{vfd_num}_plus_btn').config(state="normal")
                getattr(self, f'vfd{vfd_num}_minus_btn').config(state="normal")
            
            # Бутони за управление
            if vfd_num in self.vfd_on_buttons:
                self.vfd_on_buttons[vfd_num].config(state="normal")
                self.vfd_off_buttons[vfd_num].config(state="normal")
                self.vfd_rev_buttons[vfd_num].config(state="normal")
        
        # Активираме контролите според режима
        if mode == 2:  # Ръчен режим
            # Всички VFD са активни
            for vfd_num in self.manual_mode_vfds:
                self._set_vfd_control_state(vfd_num, "normal")
                
        elif mode == 3:  # Хибриден режим
            # PATCH7: HYBRID е валиден само ако VFD2 е online (той е регулаторът).
            # Ако е offline, връщаме в Manual и показваме грешка.
            try:
                if not self.vfd.is_online(2):
                    msg = "HYBRID блокиран: VFD2 е offline. Проверете ETH->RS485/VFD/мрежата."
                    logger.error(msg)
                    try:
                        messagebox.showerror("Грешка", msg)
                    except Exception:
                        pass
                    # обратно към Manual
                    try:
                        self.mode_var.set(2)
                    except Exception:
                        pass
                    # не настройваме хибридни контроли
                    return
            except Exception:
                # ако проверката хвърли, по-добре да блокираме hybrid
                try:
                    self.mode_var.set(2)
                except Exception:
                    pass
                return
            # Хибридна логика:
            # - VFD2 се управлява автоматично (регулатор)
            # - VFD3 и VFD4 са фиксирани по рецептата (без +/-)
            # - VFD1 и VFD5 могат да се коригират ръчно по време на работа

            # 1) VFD2: изцяло деактивиран за ръчно управление
            self._set_vfd_control_state(2, "disabled")

            # 2) VFD3/VFD4: позволяваме старт/стоп/реверс, но забраняваме +/-
            for vfd_num in (3, 4):
                if hasattr(self, f"vfd{vfd_num}_plus_btn"):
                    getattr(self, f"vfd{vfd_num}_plus_btn").config(state="disabled")
                    getattr(self, f"vfd{vfd_num}_minus_btn").config(state="disabled")
                if vfd_num in self.vfd_on_buttons:
                    self.vfd_on_buttons[vfd_num].config(state="normal")
                    self.vfd_off_buttons[vfd_num].config(state="normal")
                    self.vfd_rev_buttons[vfd_num].config(state="normal")

            # 3) VFD1/VFD5: пълно ръчно управление
            for vfd_num in (1, 5):
                self._set_vfd_control_state(vfd_num, "normal")

        # Релетата винаги са активни в ръчен режим
        for coil in self.relay_start_buttons:
            if mode == 2:  # Ръчен режим
                self.relay_start_buttons[coil].config(state="normal")
                self.relay_stop_buttons[coil].config(state="normal")
            else:
                self.relay_start_buttons[coil].config(state="disabled")
                self.relay_stop_buttons[coil].config(state="disabled")

    def _set_vfd_control_state(self, vfd_num, state):
        """Задава състоянието на контролите за конкретен VFD."""
        if hasattr(self, f'vfd{vfd_num}_plus_btn'):
            getattr(self, f'vfd{vfd_num}_plus_btn').config(state=state)
            getattr(self, f'vfd{vfd_num}_minus_btn').config(state=state)
        
        if vfd_num in self.vfd_on_buttons:
            self.vfd_on_buttons[vfd_num].config(state=state)
            self.vfd_off_buttons[vfd_num].config(state=state)
            self.vfd_rev_buttons[vfd_num].config(state=state)

    def setup_controls_recipes(self):
        # ensure dict for recipe entries exists
        if not hasattr(self, "recipe_entries") or self.recipe_entries is None:
            self.recipe_entries = {}
        else:
            # reset to avoid stale references on rebuild
            try:
                self.recipe_entries.clear()
            except Exception:
                self.recipe_entries = {}
        """Настройка на контролите за рецепти в Таб 3."""
        main_frame = tk.Frame(self.recipe_frame, bg="#ECEFF1")
        main_frame.pack(fill="both", expand=True, padx=15, pady=8)  # Увеличени разстояния


        # Създаване на рецепта
        create_frame = tk.LabelFrame(main_frame, text="СЪЗДАВАНЕ НА НОВА РЕЦЕПТА", 
                                   font=("Helvetica", 11, "bold"), padx=15, pady=8)  # Увеличено
        create_frame.pack(fill="x", pady=10)

        tk.Label(create_frame, text="Име на рецепта:", font=("Helvetica", 11)).grid(row=0, column=0, sticky="w", padx=8, pady=4)  # Увеличено
        self.recipe_name_entry = tk.Entry(create_frame, font=("Helvetica", 11), width=25)  # Увеличено
        self.recipe_name_entry.grid(row=0, column=1, padx=8, pady=4)

        # ---- Компактен редов layout: по един ред на VFD (Честота + Ток) ----
        vfds = [
            ("VFD1", "VFD1", "VFD1_curr"),
            ("VFD2", "VFD2", "VFD2_curr"),
            ("VFD3", "VFD3", "VFD3_curr"),
            ("VFD4", "VFD4", "VFD4_curr"),
            ("VFD5", "VFD5", "VFD5_curr"),
        ]

        # Header
        tk.Label(create_frame, text="Уред", font=("Helvetica", 10, "bold")).grid(row=2, column=0, sticky="w", padx=6, pady=(8, 2))
        tk.Label(create_frame, text="Честота (Hz)", font=("Helvetica", 10, "bold")).grid(row=2, column=1, sticky="w", padx=6, pady=(8, 2))
        tk.Label(create_frame, text="Ток (A)", font=("Helvetica", 10, "bold")).grid(row=2, column=2, sticky="w", padx=6, pady=(8, 2))

        # Rows
        r0 = 3
        for i, (tag, key_hz, key_a) in enumerate(vfds):
            r = r0 + i
            tk.Label(create_frame, text=f"{tag}:", font=("Helvetica", 10)).grid(row=r, column=0, sticky="w", padx=6, pady=2)

            e_hz = tk.Entry(create_frame, font=("Helvetica", 10), width=12, justify="center")
            e_hz.grid(row=r, column=1, padx=6, pady=2, sticky="w")
            self.recipe_entries[key_hz] = e_hz

            e_a = tk.Entry(create_frame, font=("Helvetica", 10), width=12, justify="center")
            e_a.grid(row=r, column=2, padx=6, pady=2, sticky="w")
            self.recipe_entries[key_a] = e_a

        # grid weights to keep table aligned
        try:
            create_frame.grid_columnconfigure(0, weight=0)
            create_frame.grid_columnconfigure(1, weight=0)
            create_frame.grid_columnconfigure(2, weight=0)
        except Exception:
            pass

        btn_row = r0 + len(vfds) + 1


        btn_frame = tk.Frame(create_frame)
        btn_frame.grid(row=btn_row, column=0, columnspan=3, pady=12)

        btn_opts = {"font": ("Helvetica", 11, "bold"), "width": 16, "height": 1, "pady": 8}  # Увеличено
        
        self._btn(btn_frame, text="ЗАПАЗИ РЕЦЕПТА", command=self.save_recipe_wrapper,
                 bg="#4CAF50", fg="white", **btn_opts).pack(side="left", padx=8)
        self._btn(btn_frame, text="ОБНОВИ РЕЦЕПТА", command=self.update_recipe_wrapper,
                 bg="#2196F3", fg="white", **btn_opts).pack(side="left", padx=8)
        self._btn(btn_frame, text="ИЗТРИЙ РЕЦЕПТА", command=self.delete_recipe_wrapper,
                 bg="#F44336", fg="white", **btn_opts).pack(side="left", padx=8)

        # Списък с рецепти
        list_frame = tk.LabelFrame(main_frame, text="НАЛИЧНИ РЕЦЕПТИ", 
                                 font=("Helvetica", 11, "bold"), padx=15, pady=15)  # Увеличено
        list_frame.pack(fill="both", expand=True, pady=10)

        columns = ("Име", "VFD1", "VFD1 Ток", "VFD2", "VFD2 Ток", "VFD3", "VFD3 Ток", "VFD4", "VFD4 Ток", "VFD5", "VFD5 Ток")
        self.recipes_tree = ttk.Treeview(list_frame, columns=columns, show="headings", height=12)  # Увеличена височина

        for col in columns:
            self.recipes_tree.heading(col, text=col)
            self.recipes_tree.column(col, width=85)  # Увеличена ширина

        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.recipes_tree.yview)
        self.recipes_tree.configure(yscrollcommand=scrollbar.set)

        self.recipes_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.recipes_tree.bind("<<TreeviewSelect>>", self.on_recipe_tree_select)

    def save_recipe_wrapper(self):
        """Wrapper за запазване на рецепта."""
        name = self.recipe_name_entry.get()
        self.save_recipe(name)

    def update_recipe_wrapper(self):
        """Wrapper за обновяване на рецепта."""
        name = self.recipe_name_entry.get()
        self.update_existing_recipe(name)

    def delete_recipe_wrapper(self):
        """Wrapper за изтриване на рецепта."""
        name = self.recipe_name_entry.get()
        self.delete_recipe(name)

    def save_recipe(self, name):
        """Запазва нова рецепта в базата данни."""
        if not name:
            messagebox.showerror("Грешка", "Моля, въведете име на рецептата")
            return

        try:
            values = {}
            for key, entry in self.recipe_entries.items():
                try:
                    values[key] = float(entry.get())
                except ValueError:
                    messagebox.showerror("Грешка", f"Невалидна стойност за {key}")
                    return

            success = add_recipe(
                name,
                values["VFD1"], values["VFD1_curr"],
                values["VFD2"], values["VFD2_curr"],
                values["VFD3"], values["VFD3_curr"],
                values["VFD4"], values["VFD4_curr"],
                values["VFD5"], values["VFD5_curr"]
            )

            if success:
                messagebox.showinfo("Успех", f"Рецепта '{name}' е запазена успешно")
                self.setup_recipes()
                self.update_recipes_tree()
        except Exception as e:
            logger.error(f"Грешка при запазване на рецепта: {e}")
            messagebox.showerror("Грешка", f"Грешка при запазване на рецепта: {e}")

    def update_existing_recipe(self, name):
        """Обновява съществуваща рецепта."""
        if not name or name not in self.recipes_data:
            messagebox.showerror("Грешка", "Моля, изберете съществуваща рецепта")
            return

        try:
            values = {}
            for key, entry in self.recipe_entries.items():
                try:
                    values[key] = float(entry.get())
                except ValueError:
                    messagebox.showerror("Грешка", f"Невалидна стойност за {key}")
                    return

            success = update_recipe(
                name,
                values["VFD1"], values["VFD1_curr"],
                values["VFD2"], values["VFD2_curr"],
                values["VFD3"], values["VFD3_curr"],
                values["VFD4"], values["VFD4_curr"],
                values["VFD5"], values["VFD5_curr"]
            )

            if success:
                messagebox.showinfo("Успех", f"Рецепта '{name}' е обновена успешно")
                self.setup_recipes()
                self.update_recipes_tree()
        except Exception as e:
            logger.error(f"Грешка при обновяване на рецепта: {e}")
            messagebox.showerror("Грешка", f"Грешка при обновяване на рецепта: {e}")

    def delete_recipe(self, name):
        """Изтрива рецепта от базата данни."""
        if not name or name not in self.recipes_data:
            messagebox.showerror("Грешка", "Моля, изберете съществуваща рецепта")
            return

        if messagebox.askyesno("Потвърждение", f"Сигурни ли сте, че искате да изтриете рецепта '{name}'?"):
            try:
                success = delete_recipe(name)
                if success:
                    messagebox.showinfo("Успех", f"Рецепта '{name}' е изтрита успешно")
                    self.setup_recipes()
                    self.update_recipes_tree()

                    for entry in self.recipe_entries.values():
                        entry.delete(0, tk.END)
            except Exception as e:
                logger.error(f"Грешка при изтриване на рецепта: {e}")
                messagebox.showerror("Грешка", f"Грешка при изтриване на рецепта: {e}")

    def on_recipe_tree_select(self, event):
        """Обработва избора на рецепта от дървото."""
        selection = self.recipes_tree.selection()
        if selection:
            item = selection[0]
            recipe_name = self.recipes_tree.item(item, "values")[0]
            self.load_recipe_to_form(recipe_name)

    def load_recipe_to_form(self, name):
        """Зарежда данните на рецепта във формата."""
        if name in self.recipes_data:
            recipe = self.recipes_data[name]
            self.recipe_name_entry.delete(0, tk.END)
            self.recipe_name_entry.insert(0, name)
            
            for key, entry in self.recipe_entries.items():
                entry.delete(0, tk.END)
                entry.insert(0, str(recipe[key]))

    def _apply_recipe_freq_labels(self, recipe_name: str | None = None):
        """Обновява етикетите 'Рецепта: X Hz' в менюто 'Настройки' според избраната/заредена рецепта."""
        try:
            name = recipe_name or self.recipe_var.get()
            if not name or name not in getattr(self, "recipes_data", {}):
                # Няма избрана рецепта -> нулираме
                if hasattr(self, "recipe_freq_labels"):
                    for vn, lbl in self.recipe_freq_labels.items():
                        try:
                            lbl.config(text="0.0 Hz")
                        except Exception:
                            pass
                return

            recipe = self.recipes_data[name]
            # В рецептата ключовете са 'VFD1'..'VFD5'
            if hasattr(self, "recipe_freq_labels"):
                for vn, lbl in self.recipe_freq_labels.items():
                    key = f"VFD{vn}"
                    val = recipe.get(key, 0.0)
                    try:
                        lbl.config(text=f"{float(val):.1f} Hz")
                    except Exception:
                        lbl.config(text=f"{val} Hz")
            # пазим активната рецепта (удобно за други места)
            self.current_recipe_name = name
        except Exception as e:
            logger.error(f"Грешка при обновяване на рецептните честоти: {e}")


    def _on_recipe_changed(self):
        """Hook при смяна на recipe_var.

        Изискване: при AUTO/HYBRID смяната на рецепта да НЕ изисква STOP – обновяваме setpoint-ите и продължаваме.
        """
        try:
            name = self.recipe_var.get()
            self._apply_recipe_freq_labels(name)
            # Runtime setpoints update (AUTO/HYBRID)
            if getattr(self, 'auto_sequence_running', False) and self.mode_var.get() in (2, 3):
                self._apply_recipe_setpoints_runtime(name)
        except Exception as e:
            logger.error(f"Recipe change handler error: {e}")

    def _apply_recipe_setpoints_runtime(self, recipe_name: str):
        """Обновява честотите на работещите VFD според новата рецепта (без STOP/START).

        В AUTO: обновява всички VFD1..VFD5.
        В HYBRID: обновява VFD3/VFD4 (фиксирани), базовата честота на VFD2 (за регулатора),
        и VFD1/VFD5 като операторски setpoint-и.
        """
        if not recipe_name or recipe_name not in getattr(self, 'recipes_data', {}):
            return
        try:
            recipe = self.recipes_data[recipe_name]
        except Exception:
            return

        def _f(key, default=0.0):
            try:
                return float(recipe.get(key, default) or default)
            except Exception:
                return float(default)

        mode = int(self.mode_var.get() or 0)

        # HYBRID trim: при смяна на рецепта reset-аме trim-а към 0, за да стъпи върху новата база
        if mode == 3:
            try:
                self.hybrid_trim_hz = 0.0
            except Exception:
                pass

        for s in (1, 2, 3, 4, 5):
            key = f"VFD{s}"
            hz = _f(key, 0.0)

            def _do_set(slave=s, freq=hz):
                try:
                    self.vfd.vfd_set_freq(slave, freq)
                except Exception as e:
                    self._rl_log(f"recipe_set_vfd{slave}", "warning", f"Recipe runtime set VFD{slave} failed: {e}", interval=5.0)

            try:
                self.root.after(0, _do_set)
            except Exception:
                _do_set()

        logger.info(f"Recipe runtime update applied: '{recipe_name}'")

    def update_recipes_tree(self):
        """Обновява дървото с рецепти."""
        for item in self.recipes_tree.get_children():
            self.recipes_tree.delete(item)

        for name, data in self.recipes_data.items():
            self.recipes_tree.insert("", "end", values=(
                name,
                data["VFD1"], data["VFD1_curr"],
                data["VFD2"], data["VFD2_curr"],
                data["VFD3"], data["VFD3_curr"],
                data["VFD4"], data["VFD4_curr"],
                data["VFD5"], data["VFD5_curr"]
            ))

    def setup_recipes(self):
        """Зареждане на рецепти от базата данни."""
        recipes = fetch_recipes()
        self.recipes_data = {r[1]: {"id": r[0], "VFD1": r[2], "VFD1_curr": r[3], "VFD2": r[4], "VFD2_curr": r[5], "VFD3": r[6], "VFD3_curr": r[7], "VFD4": r[8], "VFD4_curr": r[9], "VFD5": r[10], "VFD5_curr": r[11]} for r in recipes}
        if recipes:
            self.recipe_var.set(recipes[0][1])
        self.update_recipes_tree()

    def setup_graphs_tab(self):
        """Настройка на таб с графики за мониторинг на VFD токове/честоти."""
        main_frame = tk.Frame(self.graphs_frame, bg="#ECEFF1")
        main_frame.pack(fill="both", expand=True, padx=15, pady=15)  # Увеличени разстояния

        tk.Label(main_frame, text="МОНИТОРИНГ НА ТОКОВЕТЕ НА ЛЮЩАЧКИТЕ", 
                 font=("Helvetica", 16, "bold"), bg="#ECEFF1").pack(pady=15)

        # Create figure for both huskers
        self.monitor_fig = plt.Figure(figsize=(12, 7), dpi=100)  # Увеличена графика
        self.monitor_ax = self.monitor_fig.add_subplot(111)
        
        # Setup plot
        self.monitor_ax.set_title("Ток на лющачките в реално време", fontsize=14)
        self.monitor_ax.set_xlabel("Време (s)", fontsize=12)
        self.monitor_ax.set_ylabel("Ток (A)", fontsize=12)
        self.monitor_ax.grid(True, alpha=0.3)
        
        # Create lines for both huskers
        self.husker1_line, = self.monitor_ax.plot([], [], 'b-', label='Лющачка 1 (VFD2)', linewidth=2)
        self.husker2_line, = self.monitor_ax.plot([], [], 'r-', label='Лющачка 2 (VFD3)', linewidth=2)
        
        # Target current lines
        self.target1_line = self.monitor_ax.axhline(y=1.0, color='b', linestyle='--', alpha=0.7, label='Цел за Лющачка 1')
        self.target2_line = self.monitor_ax.axhline(y=1.0, color='r', linestyle='--', alpha=0.7, label='Цел за Лющачка 2')
        
        self.monitor_ax.legend(fontsize=12)
        
        # Create canvas
        self.monitor_canvas = FigureCanvasTkAgg(self.monitor_fig, master=main_frame)
        self.monitor_canvas.get_tk_widget().pack(fill="both", expand=True, padx=10, pady=10)
        
        # Initialize data storage
        self.monitor_time = []
        self.husker1_currents = []
        self.husker2_currents = []
        self.start_monitor_time = time.time()
        
        # Start monitoring
        self.update_graphs()

    def update_graphs(self):
        """Обновява графиките с текущите данни."""
        try:
            current_time = time.time() - self.start_monitor_time
            
            # Read currents
            curr1 = self.vfd.vfd_read_current(2)  # Husker 1
            curr2 = self.vfd.vfd_read_current(3)  # Husker 2
            
            # Update data
            self.monitor_time.append(current_time)
            self.husker1_currents.append(curr1)
            self.husker2_currents.append(curr2)
            
            # Keep only last 100 points
            if len(self.monitor_time) > 100:
                self.monitor_time = self.monitor_time[-100:]
                self.husker1_currents = self.husker1_currents[-100:]
                self.husker2_currents = self.husker2_currents[-100:]
            
            # Update plot data
            self.husker1_line.set_data(self.monitor_time, self.husker1_currents)
            self.husker2_line.set_data(self.monitor_time, self.husker2_currents)
            
            # Update target lines based on current recipe
            selected_recipe = self.recipe_var.get()
            if selected_recipe in self.recipes_data:
                target1 = self.recipes_data[selected_recipe]["VFD2_curr"]
                target2 = self.recipes_data[selected_recipe]["VFD3_curr"]
                
                self.target1_line.set_ydata([target1, target1])
                self.target2_line.set_ydata([target2, target2])
            
            # Adjust axes
            self.monitor_ax.relim()
            self.monitor_ax.autoscale_view()
            
            # Redraw
            self.monitor_canvas.draw()
            
            # Schedule next update
            self.root.after(1000, self.update_graphs)
            
        except Exception as e:
            logger.error(f"Грешка при обновяване на графиките: {e}")
            self.root.after(1000, self.update_graphs)

    def setup_log_window(self):
        """Настройка на таб с логове."""
        main_frame = tk.Frame(self.log_frame, bg="#ECEFF1")
        main_frame.pack(fill="both", expand=True, padx=15, pady=15)  # Увеличени разстояния

        tk.Label(main_frame, text="СИСТЕМНИ ЛОГОВЕ", font=("Helvetica", 16, "bold"), 
                bg="#ECEFF1").pack(pady=10)

        text_area = ScrolledText(main_frame, wrap="word", height=20, font=("Helvetica", 11))  # Увеличено
        text_area.pack(fill="both", expand=True, padx=10, pady=10)

        # Лог хендлър, който насочва логовете към прозореца
        handler = TextHandler(text_area)
        logging.getLogger().addHandler(handler)

        self.log_text_area = text_area

    def toggle_mode(self):
        """Превключва между ръчен и хибриден режим."""
        try:
            mode = "Ръчен" if self.mode_var.get() == 2 else "Хибриден"
            logger.info(f"Превключване към {mode} режим")
            
            # Спираме всички текущи процеси
            if self.hybrid_control_id:
                try:
                    self.root.after_cancel(self.hybrid_control_id)
                except Exception:
                    pass
                self.hybrid_control_id = None
            
            # Стартираме съответния режим
            if self.mode_var.get() == 2:  # Ръчен режим
                if not self.auto_update_id:
                    self.auto_update()
            else:  # Хибриден режим
                # Preflight lock: ако липсва хардуер – оставаме в Ръчен
                if getattr(self, "_advanced_locked", False):
                    try:
                        self.mode_var.set(2)
                    except Exception:
                        pass
                    self._block_advanced_once(getattr(self, "_startup_missing", ["Relay/VFD"]))
                    self.update_control_states()
                    self.update_status()
                    return
                if not self.hybrid_control_id:
                    self.hybrid_monitor()
                if not self.auto_update_id:
                    self.auto_update()
            
            # Актуализираме състоянието на контролите
            self.update_control_states()
            self.update_status()
            
        except Exception as e:
            logger.error(f"Грешка при превключване на режим: {e}")

    def start_process(self):
        """Стартира автоматичната последователност."""
        self.start_auto_sequence()

    def stop_process(self):
        """Спира автоматичната последователност."""
        self.stop_auto_sequence()

    def refresh_status(self):
        """Обновява статуса на всички устройства."""
        self.update_status()

    def select_recipe(self):
        """Показва диалог за избор на рецепта."""
        recipes = list(self.recipes_data.keys())
        if not recipes:
            messagebox.showinfo("Информация", "Няма налични рецепти.")
            return
        
        select_window = tk.Toplevel(self.root)
        select_window.title("Избор на рецепта")
        select_window.geometry("400x300")  # Увеличено
        
        tk.Label(select_window, text="Изберете рецепта:", font=("Helvetica", 12)).pack(pady=15)
        recipe_combo = ttk.Combobox(select_window, values=recipes, state="readonly", font=("Helvetica", 11))
        recipe_combo.set(self.recipe_var.get())
        recipe_combo.pack(pady=15)
        
        def on_ok():
            selected = recipe_combo.get()
            if selected:
                self.recipe_var.set(selected)
                select_window.destroy()
                messagebox.showinfo("Избор", f"Избрана рецепта: {selected}")
        
        btn_ok = tk.Button(select_window, text="OK", command=on_ok, 
                          font=("Helvetica", 11, "bold"), width=10, height=1)
        btn_ok.pack(pady=15)

    def load_selected_recipe(self):
        """Зарежда избраната рецепта в контролите."""
        selected_recipe = self.recipe_var.get()
        if selected_recipe and selected_recipe in self.recipes_data:
            self.load_recipe_to_form(selected_recipe)
            self._apply_recipe_freq_labels(selected_recipe)
            messagebox.showinfo("Успех", f"Рецептата '{selected_recipe}' е заредена.")
        else:
            messagebox.showwarning("Предупреждение", "Моля, изберете валидна рецепта първо")

    def show_su800_status(self):
        """Показва детайлен статус за SU800 VFD."""
        if not hasattr(self.vfd, 'last_freq_set'):
            messagebox.showinfo("Информация", "Функцията е достъпна само за SU800 VFD")
            return

        status_window = tk.Toplevel(self.root)
        status_window.title("SU800 Детайлен статус")
        status_window.geometry("500x400")  # Увеличено

        for slave in range(1, 6):
            frame = tk.Frame(status_window, relief=tk.RIDGE, borderwidth=2)  # Увеличено
            frame.pack(fill="x", padx=10, pady=8)  # Увеличени разстояния

            freq = self.vfd.vfd_read_freq(slave)
            current = self.vfd.vfd_read_current(slave)

            tk.Label(frame, text=f"VFD{slave}:", font=("Helvetica", 12, "bold")).pack(side="left", padx=10, pady=6)
            tk.Label(frame, text=f"Честота: {freq:.1f} Hz", font=("Helvetica", 11)).pack(side="left", padx=10, pady=6)
            tk.Label(frame, text=f"Ток: {current:.2f} A", font=("Helvetica", 11)).pack(side="left", padx=10, pady=6)

    def auto_update(self):
        """Автоматично актуализиране на статус."""
        try:
            self.update_status()
            self.update_connection_status()
            self.auto_update_id = self.root.after(500, self.auto_update)
        except Exception as e:
            logger.error(f"Грешка в авто-обновяване: {e}")
            self.auto_update_id = None

    # ---------------- PATCH7: pre-check + runtime retry (без блокиране на UI) ----------------
    def _all_vfd_slaves(self):
        mapping = getattr(config, "VFD_INDEX_TO_KEY", {}) or {}
        if mapping:
            try:
                return sorted(int(k) for k in mapping.keys())
            except Exception:
                pass
        vfd_ips = getattr(config, "VFD_IPS", {}) or {}
        if isinstance(vfd_ips, dict) and len(vfd_ips) > 0:
            return list(range(1, len(vfd_ips) + 1))
        return [1, 2, 3, 4, 5]

    def _check_vfds_online(self, slaves=None):
        """Връща списък на offline VFD-овете (slave номера)."""
        if slaves is None:
            slaves = self._all_vfd_slaves()
        offline = []
        for s in slaves:
            try:
                if not self.vfd.is_online(s):
                    offline.append(int(s))
            except Exception:
                offline.append(int(s))
        return offline

    def _run_vfd_with_retries(self, slave, desc, fn, **kwargs):
        """
        Retry wrapper for VFD operations.
        Accepts optional named arguments (e.g. fatal_context) for compatibility.
        """
        fatal_context = kwargs.get("fatal_context", "")
        ctx = f"[{fatal_context}] " if fatal_context else ""

        attempts = int(getattr(self, "runtime_retry_attempts", 3))
        delay_ms = int(getattr(self, "runtime_retry_interval_ms", 2000))

        last_exc = None

        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except Exception as e:
                last_exc = e
                logger.warning(
                    f"{ctx}VFD{slave} retry {attempt}/{attempts} failed: {e}"
                )

                if attempt < attempts:
                    try:
                        self.root.after(delay_ms)
                    except Exception:
                        pass

        logger.error(
            f"{ctx}VFD{slave} failed after {attempts} attempts: {last_exc}"
        )
        return None

    def hybrid_monitor(self):
        """Хибриден контрол: регулира VFD2 (зареждащ шнек)
        според тока на лющачките VFD3 и VFD4.
        """
        try:
            # Ако не сме в Хибриден режим - не изпълняваме контрол
            if self.mode_var.get() != 3:
                self.hybrid_control_id = None
                return
            # --- 1. Четем измерените токове на лющачките ---
            snap = self._snapshot_get()
            i_h1 = float(snap.get('vfd', {}).get(3, {}).get('curr', 0.0) or 0.0)  # Лющачка 1
            i_h2 = float(snap.get('vfd', {}).get(4, {}).get('curr', 0.0) or 0.0)  # Лющачка 2  # Лющачка 2

            if i_h1 is None or i_h2 is None:
                logger.warning("Хибриден: липсват токове от лющачките")
                self.hybrid_control_id = self.root.after(self.adjustment_interval, self.hybrid_monitor)
                return

            i_max = max(float(i_h1), float(i_h2))

            # --- 2. Вземаме целевия ток от рецептата ---
            sel = self.recipe_var.get()
            self._apply_recipe_freq_labels(sel)
            if sel in self.recipes_data:
                target_i = max(
                    float(self.recipes_data[sel]["VFD3_curr"]),
                    float(self.recipes_data[sel]["VFD4_curr"])
                )
            else:
                target_i = 8.5  # fallback

            # --- 3. Базова честота от рецептата за VFD2 ---
            base_hz = float(self.recipes_data[sel]["VFD2"]) if sel in self.recipes_data else 0.0

            # пазим trim между циклите
            if not hasattr(self, "hybrid_trim_hz"):
                self.hybrid_trim_hz = 0.0

            # --- 4. Регулатор ---
            DEAD = 0.2
            STEP = 0.5
            STEP_FAST = 2.0
            HZ_MIN, HZ_MAX = 2.0, 50.0

            err = target_i - i_max

            if abs(err) <= DEAD:
                pass  # в целта
            elif err > 0:
                self.hybrid_trim_hz += STEP
            else:
                self.hybrid_trim_hz -= STEP_FAST

            # ограничаваме trim-а
            self.hybrid_trim_hz = max(min(self.hybrid_trim_hz, 10.0), -10.0)

            new_hz = base_hz + self.hybrid_trim_hz
            new_hz = max(min(new_hz, HZ_MAX), HZ_MIN)

            # PATCH7: при отпадане на VFD2 по време на хибрид - 3 опита през 2 секунди,
            # без блокиране на Tk mainloop. При финален fail: изключване на HYBRID.
            if getattr(self, "_hybrid_vfd_retry_active", False):
                # В момента тече retry sequence - не пускаме нови команди
                self.hybrid_control_id = self.root.after(self.adjustment_interval, self.hybrid_monitor)
                return

            self._hybrid_vfd_retry_active = True

            def _ok():
                self._hybrid_vfd_retry_active = False
                logger.info(
                    f"Хибриден: VFD2={new_hz:.1f} Hz | "
                    f"Imax={i_max:.2f} A | Iцел={target_i:.2f} A"
                )
                self.update_status()
                self.hybrid_control_id = self.root.after(self.adjustment_interval, self.hybrid_monitor)

            def _fail():
                self._hybrid_vfd_retry_active = False
                logger.error(
                    "АВТОМАТИКАТА Е СПРЯНА: VFD2 команда неуспешна (HYBRID). "
                    "Проверете VFD/RS485/мрежа."
                )
                try:
                    if getattr(self, 'hybrid_control_id', None):
                        self.root.after_cancel(self.hybrid_control_id)
                except Exception:
                    pass
                self.hybrid_control_id = None
                # Връщаме се в Ръчен режим (по изискване: HYBRID/AUTO да не тръгват без връзка)
                try:
                    self.mode_var.set(1)
                except Exception:
                    pass

            self._run_vfd_with_retries(
                2,
                "vfd_set_freq",
                lambda: self.vfd.vfd_set_freq(2, new_hz),
                context="HYBRID",
                on_ok=_ok,
                on_fail=_fail,
            )
            return

            # NOTE: нормалният път вече се обслужва в _ok() callback
            

        except Exception as e:
            logger.error(f"Грешка в хибриден мониторинг: {e}")
            self.hybrid_control_id = None


    def start_auto_sequence(self):
        """Стартира AUTO или HYBRID последователност (единичен FLOW START)."""
        try:
            if getattr(self, 'auto_sequence_running', False):
                logger.warning('AUTO/HYBRID вече работи – игнориране на повторен старт')
                return

            # Pre-start test: ако някой VFD е offline, не стартираме (Manual остава за диагностика).
            offline = []
            try:
                offline = [s for s in self._all_vfd_slaves() if not self.vfd.is_online(s)]
            except Exception:
                offline = []
            if offline:
                msg = f"AUTO/HYBRID блокиран: offline VFD(и) {offline}. Проверете RS485/мрежа/VFD и опитайте пак."
                logger.error(msg)
                try:
                    messagebox.showerror("Системна проверка", msg)
                except Exception:
                    pass
                return

            self.auto_sequence_running = True
            self.stop_sequence_in_progress = False

            sel = self.recipe_var.get()
            self._apply_recipe_freq_labels(sel)

            # 1) Единен relay FLOW START (само при натискане START)
            self._flow_start()
            relay_done_ms = 10000  # последната стъпка е на t=10000ms

            # 2) След релетата стартираме VFD-тата (редът/логиката остава от текущия проект)
            start_seq, _ = self._get_line_sequences()
            if start_seq:
                # Пускаме само VFD стъпките от config.json (relay стъпките се управляват от FLOW START)
                self._schedule_config_sequence(
                    start_seq,
                    sel,
                    start_offset_ms=relay_done_ms,
                    allowed_types=("delay", "vfd", "vfd_group"),
                )
                vfd_ms = relay_done_ms + self._sequence_duration_ms(start_seq, allowed_types=("delay", "vfd", "vfd_group"))
            else:
                # Fallback към стария START_SEQUENCE (само VFD)
                vfd_ms = relay_done_ms
                for key, params in START_SEQUENCE.items():
                    if "vfd_slave" in params:
                        freq = self.recipes_data[sel][params["freq_key"]]
                        delay = int(params.get("delay", 0))

                        def vfd_action(s=params["vfd_slave"], f=freq):
                            if not getattr(self, 'auto_sequence_running', False):
                                return
                            ok1 = self.vfd.vfd_set_freq(s, f)
                            ok2 = self.vfd.vfd_forward(s) if ok1 else False
                            if not (ok1 and ok2):
                                logger.error(
                                    "АВТОМАТИКАТА Е СПРЯНА: VFD команда неуспешна (START_SEQUENCE). "
                                    "Проверете VFD/RS485/мрежа."
                                )
                                self.stop_auto_sequence()
                                return
                            self.update_status()

                        job = self.root.after(relay_done_ms + delay, vfd_action)
                        self.after_jobs.append(job)
                        vfd_ms = max(vfd_ms, relay_done_ms + delay)
                vfd_ms += 1000

            # 3) Режими
            if self.mode_var.get() == 2:
                if not self.auto_update_id:
                    self.auto_update()
            elif self.mode_var.get() == 3:
                if not self.auto_update_id:
                    self.auto_update()

                def _start_hybrid():
                    if self.mode_var.get() != 3:
                        return
                    if not getattr(self, 'auto_sequence_running', False):
                        return
                    if not getattr(self, 'hybrid_control_id', None):
                        self.hybrid_monitor()

                try:
                    job = self.root.after(int(vfd_ms), _start_hybrid)
                    self.after_jobs.append(job)
                except Exception:
                    _start_hybrid()

            logger.info(f"Стартиран FLOW START за рецепта '{sel}' (mode={self.mode_var.get()})")
        except Exception as e:
            logger.error(f"Грешка при стартова последователност: {e}")
            self.auto_sequence_running = False
            try:
                messagebox.showerror("Грешка", f"Грешка при стартиране: {e}")
            except Exception:
                pass

    def _set_relay_logged(self, coil: int, value: bool):
        """Задава реле и логва действието (ползва се в STOP/START последователности)."""
        try:
            logger.info(f"{'[DEMO] ' if getattr(self.relay, 'demo_mode', False) else ''}Relay coil {int(coil)} => {1 if bool(value) else 0}")
        except Exception:
            pass
        try:
            # ползваме async_write за да не блокира UI при реален Modbus
            return self.relay.write_coil(address=int(coil), value=bool(value), slave=1, async_write=True)
        except TypeError:
            # backward compat ако write_coil няма async_write параметър
            return self.relay.write_coil(address=int(coil), value=bool(value), slave=1)

    def _read_config_json(self):
        """Чете config.json от папката на проекта (runtime)."""
        try:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            cfg_path = os.path.join(base_dir, "config.json")
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Runtime config: неуспешно четене на config.json: {e}")
            return {}


    def _schedule_relay_sequence(self, steps, label="relay_seq"):
        """Планира relay команди през root.after (non-blocking).
        steps: list[(delay_ms:int, coil:int, value:bool)]
        """
        try:
            for delay_ms, coil, value in steps:
                job = self.root.after(
                    int(delay_ms),
                    lambda c=int(coil), v=bool(value): self._set_relay_logged(c, v)
                )
                try:
                    self.after_jobs.append(job)
                except Exception:
                    pass
            logger.info(f"Scheduled {label}: {steps}")
        except Exception as e:
            logger.error(f"Грешка при schedule на {label}: {e}")

    def _flow_start(self):
        """Единен FLOW START за AUTO и HYBRID (само при натискане START).

        Релетата се пускат последователно през 2 секунди в ред:
        Relay2 (Asp1) → Relay3 (Asp2) → Relay0 (Elev1) → Relay4 (Vibro) → Relay5 (Elev2) → Relay1 (Stone).
        """
        steps = [
            (0, 2, True),       # Aspiration 1
            (2000, 3, True),    # Aspiration 2
            (4000, 0, True),    # Elevator 1
            (6000, 4, True),    # Vibro
            (8000, 5, True),    # Elevator 2
            (10000, 1, True),   # Stone separator
        ]
        self._schedule_relay_sequence(steps, label="flow_start_relays")

    def _auto_transport_stop(self):
        """AUTO/HYBRID: stop в обратен ред (през 2 секунди)."""
        steps = [
            (0, 5, False),      # Elevator2
            (2000, 4, False),   # Vibro sito
            (4000, 0, False),   # Elevator1
        ]
        self._schedule_relay_sequence(steps, label="transport_stop")


    def _get_line_sequences(self):
        """Връща (start_seq, stop_seq) от config.json ако са налични."""
        cfg = getattr(self, "runtime_cfg", None) or {}
        line = cfg.get("line", {})
        seqs = line.get("sequences", {})
        return seqs.get("start"), seqs.get("stop")

    def _resolve_relay_coil_by_name(self, relay_name: str):
        cfg = getattr(self, "runtime_cfg", None) or {}
        try:
            return int(cfg.get("line", {}).get("mapping", {}).get("relays", {}).get("coils", {}).get(relay_name))
        except Exception:
            return None

    def _schedule_config_sequence(self, seq, recipe_name: str, start_offset_ms: int = 0, allowed_types=("relay", "vfd", "vfd_group", "delay")):
        """Планира изпълнение на последователност от config.json (relay/vfd/vfd_group/delay)."""
        if not seq:
            return

        cumulative_ms = int(start_offset_ms) if start_offset_ms else 0

        # Помощна: вземане на честота от рецептата
        def _recipe_freq(vfd_key: str, default: float = 0.0) -> float:
            """Взема честота от рецептата за даден VFD ключ.

            Поддържа няколко формата:
            - 'VFD3' (както е в recipes_data от DB)
            - 'vfd3_freq' или 'VFD3_FREQ' (по-стари формати)
            - '3' (само номер)
            """
            try:
                r = self.recipes_data.get(recipe_name)
                if not r:
                    # опитай да презаредиш рецепти от DB, ако още не са заредени
                    try:
                        self.setup_recipes()
                        r = self.recipes_data.get(recipe_name)
                    except Exception:
                        r = None
                if not r:
                    return float(default)

                # 1) директен ключ от DB: 'VFD3'
                if vfd_key in r:
                    return float(r[vfd_key])

                # 2) нормализирани варианти
                key1 = f"{str(vfd_key).lower()}_freq"          # vfd3_freq
                if key1 in r:
                    return float(r[key1])

                key2 = f"{str(vfd_key).upper()}_FREQ"          # VFD3_FREQ
                if key2 in r:
                    return float(r[key2])

                # 3) ако подадат само номер ('3')
                try:
                    vnum = int(str(vfd_key).replace('VFD',''))
                    k3 = f"VFD{vnum}"
                    if k3 in r:
                        return float(r[k3])
                except Exception:
                    pass

            except Exception:
                pass
            return float(default)

        for step in seq:
            try:
                stype = step.get("type")
                # Филтър по типове (например при FLOW START искаме само VFD стъпки)
                try:
                    if allowed_types and stype not in allowed_types:
                        continue
                except Exception:
                    pass
            except Exception:
                continue

            if stype == "delay":
                try:
                    cumulative_ms += int(float(step.get("delay_s", 0)) * 1000)
                except Exception:
                    pass
                continue

            # Някои стъпки имат и delay_s вътре
            try:
                cumulative_ms += int(float(step.get("delay_s", 0)) * 1000)
            except Exception:
                pass

            if stype == "relay":
                rname = step.get("name")
                coil = self._resolve_relay_coil_by_name(rname)
                val = bool(step.get("value", 0))
                if coil is None:
                    logger.warning(f"Config seq: неизвестно реле '{rname}'")
                    continue
                job = self.root.after(cumulative_ms, lambda c=coil, v=val: self._set_relay_logged(c, v))
                self.after_jobs.append(job)

            elif stype == "vfd":
                vname = step.get("name")  # 'VFD2'
                action = step.get("action", "run_recipe")
                if not vname:
                    continue
                slave = vname.replace("VFD", "")
                try:
                    slave_int = int(slave)
                except Exception:
                    continue

                def _do_vfd_run(s=slave_int, vn=vname, act=action):
                    # PATCH7: ако AUTO вече е спрян, не изпълняваме останали scheduled стъпки
                    if not getattr(self, 'auto_sequence_running', False):
                        return
                    if act in ("run_recipe", "run_recipe_then_regulate"):
                        f = _recipe_freq(vn, 0.0)
                        desc = f"VFD{s} run (CONFIG SEQ)"
                        def _fn():
                            ok1 = self.vfd.vfd_set_freq(s, f)
                            ok2 = self.vfd.vfd_forward(s) if ok1 else False
                            return bool(ok1 and ok2)
                        self._run_vfd_with_retries(s, desc, _fn, fatal_context="CONFIG SEQ")
                    elif act == "stop":
                        desc = f"VFD{s} stop (CONFIG SEQ)"
                        def _fn():
                            return bool(self.vfd.vfd_stop(s))
                        self._run_vfd_with_retries(s, desc, _fn, fatal_context="CONFIG SEQ")

                job = self.root.after(cumulative_ms, _do_vfd_run)
                self.after_jobs.append(job)

            elif stype == "vfd_group":
                names = step.get("names") or []
                action = step.get("action", "run_recipe")
                slaves = []
                for vn in names:
                    try:
                        slaves.append(int(str(vn).replace("VFD", "")))
                    except Exception:
                        pass

                def _do_group(sl=tuple(slaves), nms=tuple(names), act=action):
                    # PATCH7: ако AUTO вече е спрян, не изпълняваме останали scheduled стъпки
                    if not getattr(self, 'auto_sequence_running', False):
                        return
                    desc = "VFD group (CONFIG GROUP)"

                    def _fn():
                        for s, vn in zip(sl, nms):
                            if act == "stop":
                                ok = self.vfd.vfd_stop(s)
                                if not ok:
                                    return False
                            else:
                                f = _recipe_freq(vn, 0.0)
                                ok1 = self.vfd.vfd_set_freq(s, f)
                                ok2 = self.vfd.vfd_forward(s) if ok1 else False
                                if not (ok1 and ok2):
                                    return False
                        return True

                    self._run_vfd_with_retries(0, desc, _fn, fatal_context="CONFIG GROUP")

                job = self.root.after(cumulative_ms, _do_group)
                self.after_jobs.append(job)


    def _sequence_duration_ms(self, seq, allowed_types=("relay", "vfd", "vfd_group", "delay")) -> int:
        """Оценка на общата продължителност (ms) на config sequence според delay_s и delay стъпки.

        Ползва се за планиране на HYBRID monitor след VFD старт.
        """
        if not seq:
            return 0
        cumulative_ms = 0
        for step in seq:
            try:
                stype = step.get("type")
            except Exception:
                continue
            try:
                if allowed_types and stype not in allowed_types:
                    continue
            except Exception:
                pass
            if stype == "delay":
                try:
                    cumulative_ms += int(float(step.get("delay_s", 0)) * 1000)
                except Exception:
                    pass
                continue
            try:
                cumulative_ms += int(float(step.get("delay_s", 0)) * 1000)
            except Exception:
                pass
        return int(cumulative_ms)

    def stop_auto_sequence(self):
        """Изпълнява последователността за спиране и отменя планираните задачи."""
        try:
            # Guard: stop_sequence трябва да е идемпотентен (за да няма flood/loop)
            if getattr(self, 'stop_sequence_in_progress', False):
                return
            self.stop_sequence_in_progress = True
            self.auto_sequence_running = False
            # Незабавна визуална индикация за спиране (още преди реалното потвърждение)
            try:
                self.btn_stop.config(bg="#F44336")
                self.btn_start.config(bg="#808080")
            except Exception:
                pass
            for slave in getattr(self, "vfd_on_buttons", {}):
                try:
                    self.vfd_on_buttons[slave].config(bg="#808080")
                    self.vfd_off_buttons[slave].config(bg="#F44336")
                    self.vfd_rev_buttons[slave].config(bg="#F44336")
                except Exception:
                    pass
            for coil in getattr(self, "relay_start_buttons", {}):
                try:
                    self.relay_start_buttons[coil].config(bg="#808080")
                    self.relay_stop_buttons[coil].config(bg="#F44336")
                except Exception:
                    pass
            # Отменяме САМО старите планирани задачи (ако има)
            for job in list(self.after_jobs):
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                except Exception:
                    pass
            self.after_jobs.clear()

            # Планираме STOP последователността
            # Transport stop sequence (Elevator2->Vibro->Elevator1)
            try:
                self._auto_transport_stop()
            except Exception as e:
                logger.error(f"Transport stop schedule error: {e}")

            # Планираме STOP последователността (НЕ я cancel-ваме веднага след това)
            _, stop_seq = self._get_line_sequences()
            if stop_seq:
                self._schedule_config_sequence(stop_seq, self.recipe_var.get() or '')
            else:
                for (typ, ident), val, delay in STOP_SEQUENCE:
                    if typ == "relay" and int(ident) in (0, 4, 5):
                        # тези се спират по transport_stop през 2s
                        continue

                    if typ == "vfd":
                        job = self.root.after(
                            delay,
                            lambda s=ident: self.vfd.vfd_stop(s)
                        )
                        self.after_jobs.append(job)

                    elif typ == "relay":
                        job = self.root.after(
                            delay,
                            lambda c=ident, v=val: self._set_relay_logged(c, v)
                        )
                        self.after_jobs.append(job)


            if self.auto_update_id:
                self.root.after_cancel(self.auto_update_id)
                self.auto_update_id = None
            if self.hybrid_control_id:
                self.root.after_cancel(self.hybrid_control_id)
                self.hybrid_control_id = None
            self.btn_stop.config(bg="#F44336")
            self.btn_start.config(bg="#808080")
            self.update_status()
            logger.info("Автоматичната последователност е спряна успешно.")
        except Exception as e:
            logger.error(f"Грешка при спиране на последователност: {e}")
            messagebox.showerror("Грешка", f"Грешка при спиране: {e}")

    def update_connection_status(self):
        """Актуализира статуса на връзката."""
        try:
            conn = self._connection_snapshot()
            relay_ok = conn.get('relay_ok')
            vfd_ok = conn.get('vfd_ok')

            if relay_ok is None:
                relay_status = "Relay: Проверка..."
            else:
                relay_status = "Relay: " + ("Свързан" if relay_ok else "Проблем с връзката")

            if vfd_ok is None:
                vfd_status = "VFD: Проверка..."
            else:
                vfd_status = "VFD: " + ("Свързан" if vfd_ok else "Проблем с връзката")

            mode = "Ръчен" if self.mode_var.get() == 2 else "Хибриден"
            status_text = f"Статус: {relay_status} | {vfd_status} | Режим: {mode}"
            self.status_bar.config(text=status_text)
        except Exception as e:
            logger.error(f"Грешка при обновяване на статуса на връзката: {e}")

    
    # -----------------------------
    # Async helper (prevents GUI freeze)
    # -----------------------------

    def _ui_after(self, ms: int, func):
        """Безопасен wrapper за Tk after (App не е Tk widget)."""
        try:
            self.root.after(ms, func)
        except Exception:
            try:
                func()
            except Exception:
                pass

    def _preflight_missing_devices(self):
        """Връща списък от липсващи устройства за AUTO/HYBRID при старт."""
        missing = []
        # Relay board
        relay_ip = getattr(config, "RELAY_IP", None) or getattr(config, "RELAY_HOST", None) or getattr(config, "WAVESHARE_IP", None) or "192.168.1.200"
        try:
            relay_ok = (getattr(self, "relay", None) is not None) and bool(self.relay.is_connected())
        except Exception:
            relay_ok = False
        if not relay_ok:
            missing.append("Relay board")
        # VFD1..VFD5
        try:
            vfd = getattr(self, "vfd", None)
            if vfd is None:
                missing.extend([f"VFD{i}" for i in range(1, 6)])
            else:
                for i in range(1, 6):
                    try:
                        if not vfd.is_online(i):
                            missing.append(f"VFD{i}")
                    except Exception:
                        missing.append(f"VFD{i}")
        except Exception:
            missing.extend([f"VFD{i}" for i in range(1, 6)])
        return missing, relay_ip

    def _block_advanced_once(self, missing_list):
        """Логва/показва блокировката без спам при многократно цъкане."""
        now = time.time()
        if now - float(getattr(self, "_last_block_log_t", 0.0)) < 2.0:
            return
        self._last_block_log_t = now
        msg = "AUTO/HYBRID блокирани при старт: " + ", ".join(missing_list)
        logger.error(msg)
        try:
            messagebox.showerror("AUTO/HYBRID блокирани", msg + "\n\nРазрешен е само Ръчен режим.")
        except Exception:
            pass

    def _startup_lock_advanced_modes(self):
        """Изпълнява preflight след старта на UI и заключва AUTO/HYBRID ако липсват устройства."""
        missing, relay_ip = self._preflight_missing_devices()
        # Логваме relay проверката изрично
        try:
            status = "OK" if "Relay board" not in missing else "OFFLINE"
            logger.info(f"Relay board precheck ({relay_ip}): {status}")
        except Exception:
            pass

        self._startup_missing = list(missing)
        self._advanced_locked = bool(missing)

        # Ако липсва – принудително в Ръчен и забраняваме превключване
        if self._advanced_locked:
            try:
                self.mode_var.set(2)  # Manual
            except Exception:
                pass
            try:
                self.update_control_states()
                self.update_status()
            except Exception:
                pass
            self._block_advanced_once(missing)


    def _run_bg(self, *args, on_done=None, on_error=None):
        """Run a callable in a background thread and marshal callbacks onto Tk main thread.

        Backward compatible calling conventions supported:
          1) _run_bg(fn, on_done=..., on_error=...)
          2) _run_bg(tag:str, fn, done_callable)   # legacy usage in relay buttons
        """
        tag = None
        fn = None

        # Legacy: (tag, fn, done)
        if len(args) == 3 and isinstance(args[0], str) and callable(args[1]) and callable(args[2]):
            tag = args[0]
            fn = args[1]
            on_done = args[2] if on_done is None else on_done
        # Modern: (fn,)
        elif len(args) == 1 and callable(args[0]):
            fn = args[0]
        else:
            raise TypeError(f"_run_bg expected (fn) or (tag, fn, done); got args={args!r}")

        if getattr(self, '_bg_running', None) is None:
            self._bg_running = {}

        # prevent starting duplicate background tasks with same tag
        if tag:
            t_prev = self._bg_running.get(tag)
            try:
                if t_prev and t_prev.is_alive():
                    return t_prev
            except Exception:
                pass

        import threading

        def _target():
            def _call_done(res):
                try:
                    on_done(res)
                except TypeError:
                    # legacy: done(res, err)
                    on_done(res, None)
            try:
                result = fn()
                if on_done:
                    self._ui_after(0, lambda: _call_done(result))
            except Exception as e:
                if on_error:
                    self._ui_after(0, lambda: on_error(e))
                elif on_done:
                    # legacy: done(None, err) or done(res, err)
                    try:
                        self._ui_after(0, lambda: on_done(None, e))
                    except Exception:
                        pass
                else:
                    # Default: log and continue (never freeze UI)
                    try:
                        self.logger.exception("BG task error", exc_info=e)
                    except Exception:
                        pass

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        if tag:
            self._bg_running[tag] = t
        return t

    def vfd_on_btn(self, slave):
        """Стартира VFD в режим напред (без да блокира UI)."""
        if self.mode_var.get() != 2:
            messagebox.showinfo("Информация", "Моля, превключете в ръчен режим.")
            return

        def _do():
            return self.vfd.vfd_forward(slave)

        def _done(_res):
            try:
                self.update_status()
            except Exception:
                pass
            logger.info(f"VFD{slave} стартиран успешно в ръчен режим.")

        def _err(e):
            logger.error(f"Грешка при стартиране на VFD{slave}: {e}")

        self._run_bg(_do, on_done=_done, on_error=_err)

    def vfd_off_btn(self, slave):
        """Спира VFD (без да блокира UI)."""
        if self.mode_var.get() != 2:
            messagebox.showinfo("Информация", "Моля, превключете в ръчен режим.")
            return

        def _do():
            return self.vfd.vfd_stop(slave)

        def _done(_res):
            try:
                self.update_status()
            except Exception:
                pass
            logger.info(f"VFD{slave} спрян успешно в ръчен режим.")

        def _err(e):
            logger.error(f"Грешка при спиране на VFD{slave}: {e}")

        self._run_bg(_do, on_done=_done, on_error=_err)

    def vfd_rev_btn(self, slave):
        """Обръща посоката на VFD (без да блокира UI)."""
        if self.mode_var.get() != 2:
            messagebox.showinfo("Информация", "Моля, превключете в ръчен режим.")
            return
        if not messagebox.askyesno("Реверс", f"Реверс на VFD{slave}?"):
            return

        def _do():
            return self.vfd.vfd_reverse(slave)

        def _done(_res):
            try:
                self.update_status()
            except Exception:
                pass
            logger.info(f"VFD{slave} реверсиран успешно в ръчен режим.")

        def _err(e):
            logger.error(f"Грешка при реверс на VFD{slave}: {e}")

        self._run_bg(_do, on_done=_done, on_error=_err)


    def adjust_freq(self, slave, delta):
        """Регулира честотата на VFD."""
        mode = self.mode_var.get()
        # В хибриден режим позволяваме ръчна корекция само на VFD1 и VFD5
        if mode != 2 and not (mode == 3 and slave in (1, 5)):
            messagebox.showinfo("Информация", "Разрешено е само в ръчен режим, или в хибриден режим за VFD1 и VFD5.")
            return
        try:
            current_freq = self.vfd.vfd_read_freq(slave)
            new_freq = max(current_freq + delta, 0)
            self.vfd.vfd_set_freq(slave, new_freq)
            if new_freq > 0 and current_freq == 0:
                self.vfd.vfd_forward(slave)
            self.update_status()
            logger.info(f"VFD{slave} честота регулирана на {new_freq:.1f} Hz")
        except Exception as e:
            logger.error(f"Грешка при регулиране на честота за VFD{slave}: {e}")

    def relay_start_btn(self, coil):
        """Стартира реле (non-blocking, не блокира UI при липсващо устройство)."""
        if self.mode_var.get() != 2:
            messagebox.showinfo("Информация", "Моля, превключете в ръчен режим.")
            return

        def work():
            return bool(self.relay.write_coil(coil, True))

        def done(res, err):
            if err:
                self._rl_log(f"relay_on_{coil}", "error",
                             f"Грешка при стартиране на Relay {coil}: {err}", interval=2.0)
            elif not res:
                self._rl_log(f"relay_on_{coil}", "warning",
                             f"Relay {coil} OFFLINE / неуспешна команда (ON).", interval=2.0)
            else:
                logger.info(f"Relay {coil} стартиран успешно в ръчен режим.")
            try:
                refresh_blocks()
            except Exception:
                pass

        self._run_bg(f"relay_on_{coil}", work, done)


    def relay_stop_btn(self, coil):
        """Спира реле (non-blocking, не блокира UI при липсващо устройство)."""
        if self.mode_var.get() != 2:
            messagebox.showinfo("Информация", "Моля, превключете в ръчен режим.")
            return

        def work():
            return bool(self.relay.write_coil(coil, False))

        def done(res, err):
            if err:
                self._rl_log(f"relay_off_{coil}", "error",
                             f"Грешка при спиране на Relay {coil}: {err}", interval=2.0)
            elif not res:
                self._rl_log(f"relay_off_{coil}", "warning",
                             f"Relay {coil} OFFLINE / неуспешна команда (OFF).", interval=2.0)
            else:
                logger.info(f"Relay {coil} спрян успешно в ръчен режим.")
            try:
                refresh_blocks()
            except Exception:
                pass

        self._run_bg(f"relay_off_{coil}", work, done)


    def _create_updated_status_method(self):
        """Създава UI-only метод за обновяване на статуса (без Modbus вътре)."""
        def update_status():
            """Актуализира UI по последния snapshot."""
            try:
                snap = self._snapshot_get()
                vfd = snap.get('vfd', {})
                relay = snap.get('relay', {})

                # VFD: честота/ток + цветове
                for slave in range(1, 6):
                    freq = float(vfd.get(slave, {}).get('freq', 0.0) or 0.0)
                    curr = float(vfd.get(slave, {}).get('curr', 0.0) or 0.0)

                    if hasattr(self, 'vfd_freq_labels') and slave in self.vfd_freq_labels:
                        self.vfd_freq_labels[slave].config(text=f"{freq:>5.1f} Hz")
                    if hasattr(self, 'vfd_current_labels') and slave in self.vfd_current_labels:
                        self.vfd_current_labels[slave].config(text=f"{curr:>5.2f} A")

                    # зададена честота от рецептата (UI logic)
                    if hasattr(self, 'recipe_freq_labels') and slave in self.recipe_freq_labels:
                        selected_recipe = self.recipe_var.get()
                        try:
                            if selected_recipe and hasattr(self, 'recipes') and selected_recipe in self.recipes:
                                recipe = self.recipes[selected_recipe]
                                # freq_key = "VFD1".."VFD5"
                                freq_key = f"VFD{slave}"
                                recipe_freq = float(recipe.get(freq_key, 0.0) or 0.0)
                                self.recipe_freq_labels[slave].config(text=f"{recipe_freq:>5.1f} Hz")
                        except Exception:
                            pass

                    # бутони за VFD
                    if slave in getattr(self, 'vfd_on_buttons', {}):
                        if abs(freq) > 0.01:
                            self.vfd_on_buttons[slave].config(bg="#4CAF50")
                            self.vfd_off_buttons[slave].config(bg="#808080")
                            if freq < 0:
                                self.vfd_rev_buttons[slave].config(bg="#4CAF50")
                            else:
                                self.vfd_rev_buttons[slave].config(bg="#FF9800")
                        else:
                            self.vfd_on_buttons[slave].config(bg="#808080")
                            self.vfd_off_buttons[slave].config(bg="#F44336")
                            self.vfd_rev_buttons[slave].config(bg="#808080")

                # Релета: цветове
                for coil in getattr(self, 'relay_start_buttons', {}):
                    state = bool(relay.get(coil, False))
                    if state:
                        self.relay_start_buttons[coil].config(bg="#4CAF50")
                        self.relay_stop_buttons[coil].config(bg="#808080")
                    else:
                        self.relay_start_buttons[coil].config(bg="#808080")
                        self.relay_stop_buttons[coil].config(bg="#F44336")

                # Диаграма – rate limit
                now = time.time()
                if not hasattr(self, '_last_blocks_draw'):
                    self._last_blocks_draw = 0.0
                if (now - self._last_blocks_draw) >= 0.75:
                    self._last_blocks_draw = now
                    try:
                        refresh_blocks()
                    except Exception:
                        pass

            except Exception as e:
                logger.error(f"Грешка при обновяване на статуса: {e}")
        return update_status


    def _start_ui_timers(self):
        """Start periodic UI refresh without blocking Tk mainloop."""
        if getattr(self, "_ui_timers_started", False):
            return
        self._ui_timers_started = True
        # Keep handle so we can cancel later if needed
        try:
            self._ui_timer_id = self.root.after(250, self._ui_tick)
        except Exception:
            self._ui_timer_id = None

    def _ui_tick(self):
        """Periodic UI tick: refresh status + block diagram."""
        # Refresh status labels (throttled inside update_status)
        try:
            self.update_status()
        except Exception:
            pass

        # Refresh block diagram from the latest snapshot (no device IO here)
        try:
            refresh_blocks()
        except Exception:
            pass

        try:
            self._ui_timer_id = self.root.after(250, self._ui_tick)
        except Exception:
            self._ui_timer_id = None

    def on_close(self):
        """Обработва затварянето на приложението."""
        try:
            if self.auto_update_id:
                self.root.after_cancel(self.auto_update_id)
            if self.hybrid_control_id:
                self.root.after_cancel(self.hybrid_control_id)
            try:
                self._poller_stop.set()
                if hasattr(self, '_poller_thread') and self._poller_thread:
                    self._poller_thread.join(timeout=1.5)
            except Exception:
                pass
            try:
                if hasattr(self, '_conn_checker_stop') and self._conn_checker_stop:
                    self._conn_checker_stop.set()
                if hasattr(self, '_conn_checker_thread') and self._conn_checker_thread:
                    self._conn_checker_thread.join(timeout=1.5)
            except Exception:
                pass
            self.relay.close()
            self.vfd.close()
            self.root.destroy()
            logger.info("Приложението е затворено успешно.")
        except Exception as e:
            logger.error(f"Грешка при затваряне на приложението: {e}")
            import sys
            sys.exit(1)

def set_vfd_names(self):
    names = {
        1: "Захранващ шнек",
        2: "Зареждащ шнек",
        3: "Лющачка 1",
        4: "Лющачка 2",
        5: "Падащ сепаратор",
    }
    try:
        if hasattr(self, "vfd_title_labels"):
            for idx, lbl in getattr(self, "vfd_title_labels").items():
                try:
                    lbl.config(text=names.get(idx, lbl.cget("text")))
                except Exception:
                    pass
    except Exception:
        pass

# === UI COLOR INTEGRATION (auto-inserted) ===
# ЗЕЛЕНО=активно, ЧЕРВЕНО=стоп, ЖЪЛТО=готовност/изчакване.
try:
    from config import COLOR_GREEN, COLOR_RED, COLOR_YELLOW, COLOR_GREY
except Exception:  # fallbacks
    COLOR_GREEN  = "#4CAF50"
    COLOR_RED    = "#F44336"
    COLOR_YELLOW = "#FFC107"
    COLOR_GREY   = "#9E9E9E"

def __ui_apply_btn_color(btn, bg, fg="white"):
    try:
        btn.config(bg=bg, fg=fg, activebackground=bg)
    except Exception:
        pass
    try:
        import tkinter.ttk as ttk
        if isinstance(btn, ttk.Button):
            style = ttk.Style()
            stylename = f"{id(btn)}.TButton"
            style.configure(stylename, background=bg, foreground=fg)
            btn.configure(style=stylename)
    except Exception:
        pass

def __ui_set_relay_wait(app, coil):
    sbtn = getattr(app, "relay_start_buttons", {}).get(coil)
    pbtn = getattr(app, "relay_stop_buttons", {}).get(coil)
    if sbtn: __ui_apply_btn_color(sbtn, COLOR_YELLOW, fg="black")
    if pbtn: __ui_apply_btn_color(pbtn, COLOR_YELLOW, fg="black")

def __ui_set_relay_on(app, coil):
    sbtn = getattr(app, "relay_start_buttons", {}).get(coil)
    pbtn = getattr(app, "relay_stop_buttons", {}).get(coil)
    if sbtn: __ui_apply_btn_color(sbtn, COLOR_GREEN)
    if pbtn: __ui_apply_btn_color(pbtn, COLOR_YELLOW, fg="black")

def __ui_set_relay_off(app, coil):
    sbtn = getattr(app, "relay_start_buttons", {}).get(coil)
    pbtn = getattr(app, "relay_stop_buttons", {}).get(coil)
    if sbtn: __ui_apply_btn_color(sbtn, COLOR_YELLOW, fg="black")
    if pbtn: __ui_apply_btn_color(pbtn, COLOR_RED)

def __ui_set_vfd_wait(app, num):
    onb = getattr(app, "vfd_on_buttons", {}).get(num)
    offb= getattr(app, "vfd_off_buttons", {}).get(num)
    revb= getattr(app, "vfd_rev_buttons", {}).get(num)
    for b in (onb, offb, revb):
        if b: __ui_apply_btn_color(b, COLOR_YELLOW, fg="black")

def __ui_set_vfd_forward(app, num):
    onb = getattr(app, "vfd_on_buttons", {}).get(num)
    offb= getattr(app, "vfd_off_buttons", {}).get(num)
    revb= getattr(app, "vfd_rev_buttons", {}).get(num)
    if onb:  __ui_apply_btn_color(onb,  COLOR_GREEN)
    if offb: __ui_apply_btn_color(offb, COLOR_YELLOW, fg="black")
    if revb: __ui_apply_btn_color(revb, COLOR_YELLOW, fg="black")

def __ui_set_vfd_reverse(app, num):
    onb = getattr(app, "vfd_on_buttons", {}).get(num)
    offb= getattr(app, "vfd_off_buttons", {}).get(num)
    revb= getattr(app, "vfd_rev_buttons", {}).get(num)
    if revb: __ui_apply_btn_color(revb, COLOR_GREEN)
    if onb:  __ui_apply_btn_color(onb,  COLOR_YELLOW, fg="black")
    if offb: __ui_apply_btn_color(offb, COLOR_YELLOW, fg="black")

def __ui_set_vfd_stop(app, num):
    onb = getattr(app, "vfd_on_buttons", {}).get(num)
    offb= getattr(app, "vfd_off_buttons", {}).get(num)
    revb= getattr(app, "vfd_rev_buttons", {}).get(num)
    if offb: __ui_apply_btn_color(offb, COLOR_RED)
    if onb:  __ui_apply_btn_color(onb,  COLOR_YELLOW, fg="black")
    if revb: __ui_apply_btn_color(revb, COLOR_YELLOW, fg="black")

def __ui_install_colors_on_app(app):
    # публични помощници за app
    app._apply_btn_color      = __ui_apply_btn_color
    app.set_relay_wait_color  = lambda coil: __ui_set_relay_wait(app, coil)
    app.set_relay_on_color    = lambda coil: __ui_set_relay_on(app, coil)
    app.set_relay_off_color   = lambda coil: __ui_set_relay_off(app, coil)
    app.set_vfd_wait_color    = lambda num: __ui_set_vfd_wait(app, num)
    app.set_vfd_forward_color = lambda num: __ui_set_vfd_forward(app, num)
    app.set_vfd_reverse_color = lambda num: __ui_set_vfd_reverse(app, num)
    app.set_vfd_stop_color    = lambda num: __ui_set_vfd_stop(app, num)

    # wrap-ъри върху съществуващи методи за реле
    def _wrap(name, before, after):
        if not hasattr(app, name):
            return
        orig = getattr(app, name)
        def wrapped(idx, *args, **kwargs):
            try:
                before(idx)
            except Exception:
                pass
            res = None
            ok = False
            try:
                res = orig(idx, *args, **kwargs)
                ok = (res is None) or bool(res)
            finally:
                try:
                    after(idx, ok)
                except Exception:
                    pass
            return res
        setattr(app, name, wrapped)

    _wrap(
        "relay_start_btn",
        before=lambda i: __ui_set_relay_wait(app, i),
        after =lambda i, ok: (__ui_set_relay_on(app, i) if ok else __ui_set_relay_off(app, i))
    )
    _wrap(
        "relay_stop_btn",
        before=lambda i: __ui_set_relay_wait(app, i),
        after =lambda i, ok: (__ui_set_relay_off(app, i) if ok else __ui_set_relay_on(app, i))
    )

    # wrap-ъри върху VFD
    def _wrap_vfd(name, final_mode_ok):
        if not hasattr(app, name):
            return
        orig = getattr(app, name)
        def wrapped(num, *args, **kwargs):
            try:
                __ui_set_vfd_wait(app, num)
            except Exception:
                pass
            res = None
            ok = False
            try:
                res = orig(num, *args, **kwargs)
                ok = (res is None) or bool(res)
            finally:
                try:
                    if ok:
                        if final_mode_ok == "forward":
                            __ui_set_vfd_forward(app, num)
                        elif final_mode_ok == "reverse":
                            __ui_set_vfd_reverse(app, num)
                        elif final_mode_ok == "stop":
                            __ui_set_vfd_stop(app, num)
                        else:
                            __ui_set_vfd_wait(app, num)
                    else:
                        # при грешка – „стоп“ индикация (червено на Stop, другите жълти)
                        __ui_set_vfd_stop(app, num)
                except Exception:
                    pass
            return res
        setattr(app, name, wrapped)

    _wrap_vfd("vfd_on_btn",  "forward")
    _wrap_vfd("vfd_off_btn", "stop")
    _wrap_vfd("vfd_rev_btn", "reverse")

# Автоматично инжектиране: обгръщаме App.__init__ да извика инсталацията след построяване на UI
try:
    _App__init__orig = App.__init__
    def _App__init__patched(self, *args, **kwargs):
        _App__init__orig(self, *args, **kwargs)
        try:
            __ui_install_colors_on_app(self)
        except Exception:
            # без да спираме приложението, цветовете просто няма да се инсталират
            import logging
            logging.getLogger(__name__).exception("UI colors install failed")
    App.__init__ = _App__init__patched
except Exception:
    # Ако App не е дефиниран на това място, просто няма да пачнем.
    pass
# === /UI COLOR INTEGRATION ===

    def health_check(self):
        """Връща кратък health отчет за устройства и режим.

        Използва се от външни watchdog/монитори. НЕ променя логика на управление.
        """
        report = {
            "timestamp": time.time(),
            "demo_mode": bool(getattr(self.relay, "demo_mode", False) or getattr(self.vfd, "demo_mode", False)),
            "relay": {"ok": None, "ip": getattr(self.relay, "host", None)},
            "vfd": {"ok": None, "devices": []},
            "errors": []
        }
        try:
            report["relay"]["ok"] = bool(self.relay.is_connected()) if hasattr(self.relay, "is_connected") else None
        except Exception as e:
            report["relay"]["ok"] = False
            report["errors"].append(f"relay: {e}")

        try:
            # VFDMultiEthernet поддържа множество имена; при demo може да няма клиенти
            if hasattr(self.vfd, "is_connected"):
                report["vfd"]["ok"] = bool(self.vfd.is_connected())
            else:
                report["vfd"]["ok"] = None

            # Опитай да извадиш списък устройства ако има
            names = []
            if hasattr(self.vfd, "clients") and isinstance(getattr(self.vfd, "clients"), dict):
                names = list(self.vfd.clients.keys())
            elif hasattr(self.vfd, "vfd_ips") and isinstance(getattr(self.vfd, "vfd_ips"), dict):
                names = list(self.vfd.vfd_ips.keys())

            for name in names:
                dev_state = {"name": name, "ok": None}
                try:
                    # Ако има health_status
                    hs = getattr(self.vfd, "health_status", {})
                    if isinstance(hs, dict) and name in hs:
                        dev_state.update(hs.get(name) or {})
                    # Ако има client, пробвай connect status
                    client = getattr(self.vfd, "clients", {}).get(name) if hasattr(self.vfd, "clients") else None
                    if client is not None and hasattr(client, "connected"):
                        dev_state["ok"] = bool(getattr(client, "connected"))
                except Exception as e:
                    dev_state["ok"] = False
                    report["errors"].append(f"vfd[{name}]: {e}")
                report["vfd"]["devices"].append(dev_state)
        except Exception as e:
            report["vfd"]["ok"] = False
            report["errors"].append(f"vfd: {e}")

        return report