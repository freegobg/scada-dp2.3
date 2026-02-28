import sqlite3
import logging
from tkinter import messagebox
from pathlib import Path
from sqlite3 import IntegrityError

logger = logging.getLogger(__name__)
DB_PATH = str(Path(__file__).resolve().parent / 'recipes.db')


def initialize_recipes_db():
    """Инициализира SQLite базата данни за съхранение на рецепти."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS recipes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    VFD1 REAL NOT NULL,
                    VFD1_curr REAL NOT NULL,
                    VFD2 REAL NOT NULL,
                    VFD2_curr REAL NOT NULL,
                    VFD3 REAL NOT NULL,
                    VFD3_curr REAL NOT NULL,
                    VFD4 REAL NOT NULL,
                    VFD4_curr REAL NOT NULL,
                    VFD5 REAL NOT NULL,
                    VFD5_curr REAL NOT NULL
                )
            """)
            cursor.execute("SELECT COUNT(*) FROM recipes")
            if cursor.fetchone()[0] == 0:
                cursor.execute("""
                    INSERT INTO recipes 
                    (name, VFD1, VFD1_curr, VFD2, VFD2_curr, VFD3, VFD3_curr, VFD4, VFD4_curr, VFD5, VFD5_curr)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, ("Рецепта по подразбиране", 50.0, 1.2, 60.0, 1.0, 60.0, 1.0, 55.0, 1.5, 45.0, 1.3))
                conn.commit()
                logger.info("Базата данни 'recipes.db' е създадена с рецепта по подразбиране.")
    except sqlite3.Error as e:
        logger.error(f"Грешка при инициализация на базата данни: {e}")
        messagebox.showerror("Грешка", f"Грешка при инициализация на базата данни: {e}")


def fetch_recipes():
    """Извлича всички рецепти от базата данни."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM recipes")
            return cursor.fetchall()
    except sqlite3.Error as e:
        logger.error(f"Грешка при извличане на рецепти: {e}")
        return []


def add_recipe(name, vfd1, vfd1_curr, vfd2, vfd2_curr, vfd3, vfd3_curr, vfd4, vfd4_curr, vfd5, vfd5_curr):
    """Добавя нова рецепта в базата данни."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO recipes 
                (name, VFD1, VFD1_curr, VFD2, VFD2_curr, VFD3, VFD3_curr, VFD4, VFD4_curr, VFD5, VFD5_curr)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (name, vfd1, vfd1_curr, vfd2, vfd2_curr, vfd3, vfd3_curr, vfd4, vfd4_curr, vfd5, vfd5_curr))
            conn.commit()
            logger.info(f"Рецепта '{name}' е добавена успешно.")
            return True
    except IntegrityError:
        logging.warning("Дублиращо се име на рецепта. Вмъкването е игнорирано.")
        messagebox.showwarning("Предупреждение", "Рецепта с това име вече съществува.")
        return False
    except sqlite3.Error as e:
        logger.error(f"Грешка при добавяне на рецепта: {e}")
        messagebox.showerror("Грешка", f"Грешка при добавяне на рецепта: {e}")
        return False


def update_recipe(name, vfd1, vfd1_curr, vfd2, vfd2_curr, vfd3, vfd3_curr, vfd4, vfd4_curr, vfd5, vfd5_curr):
    """Обновява съществуваща рецепта в базата данни."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE recipes 
                SET VFD1 = ?, VFD1_curr = ?, VFD2 = ?, VFD2_curr = ?, 
                    VFD3 = ?, VFD3_curr = ?, VFD4 = ?, VFD4_curr = ?, 
                    VFD5 = ?, VFD5_curr = ? 
                WHERE name = ?
            """, (vfd1, vfd1_curr, vfd2, vfd2_curr, vfd3, vfd3_curr, vfd4, vfd4_curr, vfd5, vfd5_curr, name))
            conn.commit()
            logger.info(f"Рецепта '{name}' е обновена успешно.")
            return True
    except sqlite3.Error as e:
        logger.error(f"Грешка при обновяване на рецепта: {e}")
        messagebox.showerror("Грешка", f"Грешка при обновяване на рецепта: {e}")
        return False


def delete_recipe(name):
    """Изтрива рецепта от базата данни."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM recipes WHERE name = ?", (name,))
            conn.commit()
            logger.info(f"Рецепта '{name}' е изтрита успешно.")
            return True
    except sqlite3.Error as e:
        logger.error(f"Грешка при изтриване на рецепта: {e}")
        messagebox.showerror("Грешка", f"Грешка при изтриване на рецепта: {e}")
        return False
