# -*- coding: utf-8 -*-
"""block_diagram.py

Подредба 1:1 по скицата + стабилен API.

ВАЖНО:
- Някои версии на app.py викат draw_blocks(self) и очакват app.canvas.
- Други викат draw_blocks(canvas).
Този модул приема и двата варианта (и frame като parent) без да хвърля
"expected a tk.Canvas argument".

Експортирани функции:
- draw_blocks(target) -> Diagram
- refresh_blocks() -> None
- attach_autoscale(target) -> None

"""

from __future__ import annotations
import config

import tkinter as tk
from dataclasses import dataclass
from typing import Dict, Optional, Tuple, Any


# ----------------------------- styling -----------------------------
BG = "#f6f7f9"
LINE = "#c7ccd4"
LINE_DARK = "#9aa2ad"

BORDER_OK = "#1f2937"
BORDER_ALARM = "#c81e1e"

HEADER = "#b8bec7"
HEADER_SYS = "#9aa2ad"
HEADER_IO = "#22c55e"

TXT_MAIN = "#111827"
TXT_SUB = "#6b7280"

# status colors (legend)
C_RUN = "#22c55e"
C_STOP = "#9ca3af"
C_FAULT = "#ef4444"
C_COMM = "#b91c1c"


# --------------------------- state holders --------------------------
_ACTIVE: Optional["Diagram"] = None


@dataclass
class Block:
    key: str
    title: str
    kind: str  # 'VFD'|'RLY'|'SYS'|'IO'
    pos: Tuple[int, int]


class Diagram:
    """Handles drawing + updating block values."""

    def __init__(self, canvas: tk.Canvas, app: Optional[Any] = None):
        self.canvas = canvas
        self.app = app
        self.items: Dict[str, Dict[str, int]] = {}

        # Layout constants
        self.cw = 230
        self.ch = 88
        self.gx = 24
        self.gy = 28

        # Create a clean background
        self.canvas.configure(bg=BG, highlightthickness=0)

        # Define blocks in the required physical order
        self.blocks: Dict[str, Block] = {}

        # anchors will be computed on draw() based on canvas size

    # --------------------------- primitives ---------------------------
    def _rect(self, x1, y1, x2, y2, **kw):
        return self.canvas.create_rectangle(x1, y1, x2, y2, **kw)

    def _text(self, x, y, text, **kw):
        return self.canvas.create_text(x, y, text=text, **kw)

    def _line(self, pts, **kw):
        return self.canvas.create_line(*pts, **kw)

    def _dot(self, x, y, r, fill, outline=None):
        return self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=outline or fill)

    # ----------------------------- blocks -----------------------------
    def _draw_block(self, b: Block):
        x, y = b.pos
        w, h = self.cw, self.ch

        # outer
        outline = BORDER_ALARM  # default red when COMM LOST
        body = self._rect(x, y, x + w, y + h, fill="#ffffff", outline=outline, width=2)

        # header strip
        if b.kind == "VFD":
            head_col = HEADER
            kind_lbl = "VFD"
        elif b.kind == "RLY":
            head_col = HEADER
            kind_lbl = "RLY"
        elif b.kind == "IO":
            head_col = HEADER_IO
            kind_lbl = "IO"
        else:
            head_col = HEADER_SYS
            kind_lbl = "SYS"

        self._rect(x, y, x + w, y + 18, fill=head_col, outline=head_col)
        self._text(x + w - 10, y + 9, kind_lbl, fill="#f9fafb", font=("Segoe UI", 8, "bold"), anchor="e")

        # comm dot (top-left)
        dot = self._dot(x + 8, y + 9, 5, C_COMM)

        # title
        t_title = self._text(x + w / 2, y + 40, b.title, fill=TXT_MAIN, font=("Segoe UI", 12, "bold"))

        # values
        t_val = self._text(x + w / 2, y + 62, "", fill=TXT_SUB, font=("Segoe UI", 9))
        t_state = self._text(x + w / 2, y + 78, "COMM LOST", fill=TXT_SUB, font=("Segoe UI", 9))

        self.items[b.key] = {
            "body": body,
            "dot": dot,
            "val": t_val,
            "state": t_state,
        }

    # ----------------------------- wiring -----------------------------
    @staticmethod
    def _mid_top(x, y, w, h):
        return (x + w / 2, y)

    @staticmethod
    def _mid_bot(x, y, w, h):
        return (x + w / 2, y + h)

    @staticmethod
    def _mid_left(x, y, w, h):
        return (x, y + h / 2)

    @staticmethod
    def _mid_right(x, y, w, h):
        return (x + w, y + h / 2)

    def _arrow(self, pts, dashed=False):
        self._line(
            pts,
            fill=LINE,
            width=3,
            capstyle=tk.ROUND,
            joinstyle=tk.ROUND,
            arrow=tk.LAST,
            arrowshape=(10, 12, 5),
            dash=(6, 6) if dashed else None,
        )

    def _bus(self, pts):
        # a thicker "trunk" used as distribution/merge, but still not crossing blocks
        self._line(
            pts,
            fill=LINE_DARK,
            width=4,
            capstyle=tk.ROUND,
            joinstyle=tk.ROUND,
        )

    # ------------------------------ layout ----------------------------
    def _compute_layout(self):
        # Ensure canvas has real size
        self.canvas.update_idletasks()
        W = max(self.canvas.winfo_width(), 1200)
        H = max(self.canvas.winfo_height(), 700)

        cw, ch = self.cw, self.ch
        gx, gy = self.gx, self.gy

        # Shift whole diagram a bit right to preserve legend area on the left
        left_margin = 120
        top_margin = 40

        # Row Y positions
        # (user asked the three inter-row distances to be ~50% larger)
        y1 = top_margin
        row_gap = int(gy * 1.7)
        y2 = y1 + ch + row_gap
        y3 = y2 + ch + row_gap
        y4 = y3 + ch + row_gap

        # Top row: Вход -> Захр. шнек -> Елеватор -> Камъкоотделител
        x1 = left_margin
        self.blocks["feed"] = Block("feed", "Захранващ шнек", "VFD", (x1, y1))
        self.blocks["elev1"] = Block("elev1", "Елеватор", "RLY", (x1 + cw + gx, y1))
        self.blocks["stone"] = Block("stone", "Камъкоотделител", "RLY", (x1 + 2 * (cw + gx), y1))

        # Middle row: Зареждащ шнек (centered under top row)
        # Place centered under between elev1 and stone
        mid_x = x1 + (cw + gx) * 1.5 - cw / 2
        self.blocks["charge"] = Block("charge", "Зареждащ шнек", "VFD", (int(mid_x), y2))

        # Row 3: Аспирация 1, Лющачка 1, Лющачка 2, Аспирация 2
        x_row3 = x1 - 60
        self.blocks["asp1"] = Block("asp1", "Аспирация 1", "RLY", (x_row3, y3))
        self.blocks["hus1"] = Block("hus1", "Лющачка 1", "VFD", (x_row3 + (cw + gx), y3))
        self.blocks["hus2"] = Block("hus2", "Лющачка 2", "VFD", (x_row3 + 2 * (cw + gx), y3))
        self.blocks["asp2"] = Block("asp2", "Аспирация 2", "RLY", (x_row3 + 3 * (cw + gx), y3))

        # Row 4: Paddy separator (centered under huskers), Вибросито, Елеватор 2, + output arrow label
        paddy_x = x_row3 + 1.15 * (cw + gx)
        self.blocks["paddy"] = Block("paddy", "Paddy separator", "VFD", (int(paddy_x), y4))
        self.blocks["vibro"] = Block("vibro", "Вибросито", "SYS", (int(paddy_x + cw + gx), y4))
        self.blocks["elev2"] = Block("elev2", "Елеватор 2", "SYS", (int(paddy_x + 2 * (cw + gx)), y4))
        # Output is not a block. We'll render an arrow + label to the right of Elevator 2.

        # Cyclone: 2-ри ред, вертикално подравнен с Аспирация 2
        cy_x = self.blocks["asp2"].pos[0]  # align with Aspiration 2
        cy_y = y2
        self.blocks["cyclone"] = Block("cyclone", "Циклон", "SYS", (int(cy_x), int(cy_y)))

        # Input arrow only (no block)
        self.input_arrow = (left_margin - 70, y1 + ch / 2, left_margin, y1 + ch / 2)

    # ------------------------------ draw ------------------------------
    def draw(self):
        self.canvas.delete("all")
        self.items.clear()
        self.blocks.clear()

        self._compute_layout()

        # Draw blocks
        for k in ["feed", "elev1", "stone", "charge", "asp1", "hus1", "hus2", "asp2", "paddy", "vibro", "elev2", "cyclone"]:
            self._draw_block(self.blocks[k])

        # Draw input arrow text
        x1, y1, x2, y2 = self.input_arrow
        self._line([x1, y1, x2, y2], fill="#2563eb", width=3, arrow=tk.LAST, arrowshape=(10, 12, 5))
        self._text(x1 - 10, y1, "Вход", fill=TXT_SUB, font=("Segoe UI", 10, "bold"), anchor="e")

        # Connections (NO crossing through blocks)
        cw, ch = self.cw, self.ch

        def P(key):
            return self.blocks[key].pos

        # Helper to get ports
        def R(key):
            x, y = P(key)
            return (x + cw, y + ch / 2)

        def L(key):
            x, y = P(key)
            return (x, y + ch / 2)

        def T(key):
            x, y = P(key)
            return (x + cw / 2, y)

        def B(key):
            x, y = P(key)
            return (x + cw / 2, y + ch)

        # Top chain: feed -> elev1 -> stone
        self._arrow([*R("feed"), *L("elev1")])
        self._arrow([*R("elev1"), *L("stone")])

        # stone down to charge (vertical + short horizontal)
        sx, sy = B("stone")
        cx, cy = T("charge")
        mid_y = (sy + cy) / 2
        self._arrow([sx, sy, sx, mid_y, cx, mid_y, cx, cy])

        # charge distributes to hus1 & hus2 (bus line + two drops)
        bus_y = B("charge")[1] + 18
        cbot = B("charge")
        self._bus([cbot[0], cbot[1], cbot[0], bus_y,])
        # horizontal bus between hus1 top and hus2 top
        h1t = T("hus1")
        h2t = T("hus2")
        self._bus([h1t[0], bus_y, h2t[0], bus_y])
        # arrow drops
        self._arrow([h1t[0], bus_y, h1t[0], h1t[1]])
        self._arrow([h2t[0], bus_y, h2t[0], h2t[1]])

        # aspiration links (air flow): huskers -> aspirations
        self._arrow([*L("hus1"), *R("asp1")])
        self._arrow([*R("hus2"), *L("asp2")])

        # Aspiration ducts to cyclone (no block crossings): both go to a horizontal trunk
        # between row2 and row3, then up into the cyclone from below.
        cy_bot = B("cyclone")
        drop_x = cy_bot[0]
        # Trunk is between charge bottom and aspirations top (looks like the hand sketch)
        trunk_y = (B("charge")[1] + T("asp1")[1]) / 2

        a1t = T("asp1")
        a2t = T("asp2")
        # asp1 -> trunk -> cyclone bottom
        self._arrow([a1t[0], a1t[1], a1t[0], trunk_y, drop_x, trunk_y, drop_x, cy_bot[1]], dashed=True)
        # asp2 -> trunk -> cyclone bottom
        self._arrow([a2t[0], a2t[1], a2t[0], trunk_y, drop_x, trunk_y, drop_x, cy_bot[1]], dashed=True)

        # huskers -> paddy (NO diagonals).
        # We draw a clean merge BUS under the huskers and then ONE final vertical arrow into the Paddy separator.
        # Arrowheads near the merge are avoided (they look "smudged" / messy).
        merge_y = B("hus1")[1] + 18
        h1b = B("hus1")
        h2b = B("hus2")
        pb = T("paddy")

        # vertical drops from each husker into the merge bus (plain lines, no arrowheads)
        self._bus([h1b[0], h1b[1], h1b[0], merge_y])
        self._bus([h2b[0], h2b[1], h2b[0], merge_y])

        # merge bus between huskers (plain)
        self._bus([h1b[0], merge_y, h2b[0], merge_y])

        # junction dot at the Paddy center (where the vertical drop starts)
        jx = pb[0]
        self._dot(jx, merge_y, 4, LINE_DARK)

        # final vertical arrow into Paddy (clean, single arrowhead)
        self._arrow([jx, merge_y, jx, pb[1]])

        # paddy -> vibro -> elev2 (straight)
        self._arrow([*R("paddy"), *L("vibro")])
        self._arrow([*R("vibro"), *L("elev2")])

        # Output is an arrow + label (not a rectangle)
        e2r = R("elev2")
        out_end_x = e2r[0] + 90
        self._arrow([e2r[0], e2r[1], out_end_x, e2r[1]])
        self._text(out_end_x + 12, e2r[1], "Изход", fill=TXT_SUB, font=("Segoe UI", 11, "bold"), anchor="w")

        # Legend (bottom-left)
        self._text(40, self.canvas.winfo_height() - 45, "Легенда:", fill=TXT_SUB, font=("Segoe UI", 10, "bold"), anchor="w")
        yL = self.canvas.winfo_height() - 25
        xL = 40
        self._dot(xL, yL, 5, C_RUN)
        self._text(xL + 12, yL, "RUN", fill=TXT_SUB, font=("Segoe UI", 9), anchor="w")
        xL += 70
        self._dot(xL, yL, 5, C_STOP)
        self._text(xL + 12, yL, "STOP", fill=TXT_SUB, font=("Segoe UI", 9), anchor="w")
        xL += 80
        self._dot(xL, yL, 5, C_FAULT)
        self._text(xL + 12, yL, "FAULT", fill=TXT_SUB, font=("Segoe UI", 9), anchor="w")
        xL += 90
        self._dot(xL, yL, 5, C_COMM)
        self._text(xL + 12, yL, "COMM LOST", fill=TXT_SUB, font=("Segoe UI", 9), anchor="w")

        self.refresh()

    # ----------------------------- refresh ----------------------------
    def refresh(self):
        """Update values + statuses if app is available.

        Supports two modes:
        1) App exposes a polling snapshot via ._snapshot_get() (preferred)
        2) Legacy: app.vfd_map / app.relay_map (best-effort)
        """
        if self.app is None:
            return

        # Preferred: snapshot from app poller
        snap_get = getattr(self.app, "_snapshot_get", None)
        cfg = getattr(self.app, "config", {}) or {}

        # Legacy maps (older builds)
        vfd_map = getattr(self.app, "vfd_map", None)
        relay_map = getattr(self.app, "relay_map", None)

        def set_comm(key: str, ok: bool, *, dot_color: str | None = None, state_text: str | None = None, outline_color: str | None = None):
            it = self.items.get(key)
            if not it:
                return
            if dot_color is None:
                dot_color = (C_RUN if ok else C_COMM)
            if state_text is None:
                state_text = ("OK" if ok else "COMM LOST")
            if outline_color is None:
                outline_color = (BORDER_OK if ok else BORDER_ALARM)
            self.canvas.itemconfigure(it["dot"], fill=dot_color, outline=dot_color)
            self.canvas.itemconfigure(it["state"], text=state_text)
            self.canvas.itemconfigure(it["body"], outline=outline_color)
# only device blocks start as COMM LOST; SYS blocks stay neutral.
        device_keys = {"feed", "charge", "hus1", "hus2", "paddy", "elev1", "stone", "asp1", "asp2"}
        for k in self.items.keys():
            if k in device_keys:
                set_comm(k, False)

        # ---------- Snapshot-driven update ----------
        if callable(snap_get):
            snap = snap_get() or {}
            vfd_state = snap.get("vfd") or {}
            relay_state = snap.get("relay") or {}
            errors = snap.get("errors") or {}

            vfd_cfg = ((cfg.get("devices") or {}).get("vfd") or {})

            # NOTE: config keys might be "VFD1".."VFD5" while the diagram uses
            # semantic keys (feed/charge/hus1/hus2/paddy). We map by slave_id.
            vfd_diag_by_slave = {
                1: "feed",   # Захранващ шнек
                2: "charge", # Зареждащ шнек
                3: "hus1",   # Лющачка 1
                4: "hus2",   # Лющачка 2
                5: "paddy",  # Сепаратор
            }

            # Map diagram relay keys -> config relay keys
            relay_key_map = {
                "elev1": "elevator",
                "stone": "stone_separator",
                "asp1": "aspiration1",
                "asp2": "aspiration2",
            }

            # VFD blocks
            for _cfg_key, dev_cfg in vfd_cfg.items():
                sid = dev_cfg.get("slave_id")
                diag_key = vfd_diag_by_slave.get(int(sid)) if sid is not None else None
                if not diag_key or diag_key not in self.items:
                    continue
                st = vfd_state.get(str(sid)) or vfd_state.get(sid) or {}
                hz = st.get("frequency")
                amp = st.get("current")
                ok = (f"vfd{sid}" not in errors)

                val = ""
                try:
                    if hz is not None and amp is not None:
                        val = f"{float(hz):.1f} Hz | {float(amp):.1f} A"
                except Exception:
                    val = f"{hz} | {amp}"
                if val:
                    self.canvas.itemconfigure(self.items[diag_key]["val"], text=val)
                set_comm(diag_key, ok)

            # Relay blocks
            for diag_key, cfg_key in relay_key_map.items():
                if diag_key not in self.items:
                    continue
                # Do not rely solely on config.json here because older configs
                # may not list all channels. Use a safe fallback mapping.
                _fallback = {"elev1": 0, "stone": 1, "asp1": 2, "asp2": 3}
                coil = _fallback.get(diag_key)

                st = relay_state.get(str(coil)) if coil is not None else None
                if st is None and coil is not None:
                    st = relay_state.get(coil)

                ok = (f"relay{coil}" not in errors) if coil is not None else True

                # Visual logic:
                # - COMM LOST => red
                # - COMM OK + OFF => gray
                # - COMM OK + ON  => green
                if st is not None:
                    is_on = bool(st)
                    self.canvas.itemconfigure(self.items[diag_key]["val"], text=("ON" if is_on else "OFF"))
                    if ok:
                        set_comm(
                            diag_key,
                            True,
                            dot_color=(C_RUN if is_on else C_STOP),
                            state_text=("ON" if is_on else "OFF"),
                            outline_color=(BORDER_OK if is_on else LINE_DARK),
                        )
                    else:
                        set_comm(diag_key, False)
                else:
                    # No state available: show comm only
                    set_comm(diag_key, ok)

            return

        # ---------- Legacy maps ----------
        # Update VFD blocks (if vfd objects provide fields)
        if isinstance(vfd_map, dict):
            for key, dev in vfd_map.items():
                if key not in self.items:
                    continue
                ok = bool(getattr(dev, "online", True))
                hz = getattr(dev, "hz", None)
                amp = getattr(dev, "amp", None)
                # fallback: some implementations use last_hz/last_current
                if hz is None:
                    hz = getattr(dev, "last_hz", None)
                if amp is None:
                    amp = getattr(dev, "last_current", None)

                val = ""
                if hz is not None or amp is not None:
                    try:
                        hz_f = float(hz) if hz is not None else 0.0
                        amp_f = float(amp) if amp is not None else 0.0
                        val = f"{hz_f:.1f} Hz | {amp_f:.1f} A"
                    except Exception:
                        val = f"{hz} | {amp}"

                it = self.items[key]
                if val:
                    self.canvas.itemconfigure(it["val"], text=val)
                set_comm(key, ok)

        # Update relays
        if isinstance(relay_map, dict):
            for key, dev in relay_map.items():
                if key not in self.items:
                    continue
                ok = bool(getattr(dev, "online", True))
                state = getattr(dev, "state", None)
                txt = ""
                if state is not None:
                    txt = "ON" if bool(state) else "OFF"
                it = self.items[key]
                if txt:
                    self.canvas.itemconfigure(it["val"], text=txt)
                set_comm(key, ok)


# ----------------------------- public API ----------------------------

def _is_canvas(obj) -> bool:
    """Duck-typed canvas check (works across tkinter variants / wrappers)."""
    needed = ("create_line", "create_rectangle", "create_text", "winfo_width", "winfo_height")
    return all(hasattr(obj, a) for a in needed)

def _resolve_target(target):
    """Accepts either:
    - a tk.Canvas (or canvas-like object)
    - an app object that exposes .canvas or .block_canvas
    """
    if target is None:
        raise ValueError("draw_blocks: target is None")

    # Direct canvas
    if _is_canvas(target):
        return target, None

    # App wrappers
    for attr in ("block_canvas", "canvas"):
        if hasattr(target, attr):
            c = getattr(target, attr)
            if _is_canvas(c):
                return c, target

    raise ValueError("draw_blocks: expected a tk.Canvas or an app with .canvas/.block_canvas")
def draw_blocks(target: Any):
    """Draws the diagram into a canvas.

    target can be tk.Canvas OR an app instance containing .canvas.
    Returns Diagram instance.
    """
    global _ACTIVE

    canvas, app = _resolve_target(target)
    d = Diagram(canvas=canvas, app=app)
    d.draw()
    _ACTIVE = d
    return d



def refresh_blocks():
    """Refresh block texts/status."""
    if _ACTIVE is not None:
        _ACTIVE.refresh()


def attach_autoscale(target: Any):
    """Re-draw on resize; safe for both canvas/app targets."""
    canvas, app = _resolve_target(target)

    def _on_resize(_evt=None):
        if _ACTIVE is None:
            draw_blocks(app or canvas)
        else:
            # redraw completely to keep clean routing
            _ACTIVE.canvas = canvas
            _ACTIVE.app = app
            _ACTIVE.draw()

    # Bind to canvas configure (size changes)
    try:
        canvas.bind("<Configure>", _on_resize)
    except Exception:
        pass
