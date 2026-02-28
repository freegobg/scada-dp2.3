import config
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional
import logging

logger = logging.getLogger(__name__)


class ConfigManager:
    """Управление на конфигурацията на приложението."""
    
    def __init__(self, config_file: str = "config.json", default_config: Optional[Dict] = None):
        self.config_file = Path(config_file)
        self.default_config = default_config or self._get_default_config()
        self.config = self.load_config()
    
    def _get_default_config(self) -> Dict:
        """Връща конфигурация по подразбиране."""
        return {
            "app": {
                "name": "VFD SCADA",
                "version": "1.0",
                "log_path": "logs/",
                "max_log_files": 5,
                "log_rotation_size_mb": 10
            },
            "modbus": {
                "timeout": 0.8,
                "retries": 2,
                "poll_interval_ms": 1000,
                "connection_check_interval": 5
            },
            "vfd": {
                "max_frequency": 50.0,
                "overload_threshold": 12.0,
                "default_startup_delay": 5
            },
            "ui": {
                "theme": "light",
                "language": "bg",
                "auto_refresh": True,
                "refresh_interval_ms": 1000
            }
        }
    
    def load_config(self) -> Dict:
        """Зарежда конфигурация от файл или създава нова."""
        if self.config_file.exists():
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    loaded_config = json.load(f)
                
                # Merge с default конфигурацията
                merged = self._merge_configs(self.default_config, loaded_config)
                logger.info(f"Конфигурацията е заредена от {self.config_file}")
                return merged
                
            except Exception as e:
                logger.error(f"Грешка при зареждане на конфигурация: {e}")
                return self.default_config.copy()
        else:
            # Създаваме нова конфигурация
            self.save_config(self.default_config)
            logger.info(f"Създадена е нова конфигурация във {self.config_file}")
            return self.default_config.copy()
    
    def _merge_configs(self, base: Dict, update: Dict) -> Dict:
        """Рекурсивно слива две конфигурации."""
        result = base.copy()
        
        for key, value in update.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._merge_configs(result[key], value)
            else:
                result[key] = value
        
        return result
    
    def save_config(self, config: Optional[Dict] = None) -> bool:
        """Запазва конфигурация във файл."""
        try:
            config_to_save = config or self.config
            
            # Създаваме директория ако не съществува
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(config_to_save, f, indent=4, ensure_ascii=False)
            
            self.config = config_to_save
            logger.info(f"Конфигурацията е запазена във {self.config_file}")
            return True
            
        except Exception as e:
            logger.error(f"Грешка при запазване на конфигурация: {e}")
            return False
    
    def get(self, key: str, default: Any = None) -> Any:
        """Взема стойност от конфигурацията."""
        keys = key.split('.')
        value = self.config
        
        try:
            for k in keys:
                value = value[k]
            return value
        except (KeyError, TypeError):
            return default
    
    def set(self, key: str, value: Any, save: bool = True) -> bool:
        """Задава стойност в конфигурацията."""
        keys = key.split('.')
        config_ref = self.config
        
        try:
            # Навигираме до предпоследния ключ
            for k in keys[:-1]:
                if k not in config_ref:
                    config_ref[k] = {}
                config_ref = config_ref[k]
            
            # Задаваме стойността
            config_ref[keys[-1]] = value
            
            if save:
                return self.save_config()
            
            return True
            
        except Exception as e:
            logger.error(f"Грешка при задаване на конфигурация {key}: {e}")
            return False
    
    def export_to_env(self, prefix: str = "SCADA_"):
        """Експортира конфигурацията като environment променливи."""
        def _flatten_dict(d, parent_key=''):
            items = []
            for k, v in d.items():
                new_key = f"{parent_key}_{k}" if parent_key else k
                if isinstance(v, dict):
                    items.extend(_flatten_dict(v, new_key).items())
                else:
                    items.append((new_key.upper(), str(v)))
            return dict(items)
        
        flat_config = _flatten_dict(self.config)
        for key, value in flat_config.items():
            env_key = f"{prefix}{key}"
            os.environ[env_key] = value
            logger.debug(f"Експортирана променлива: {env_key}={value}")


# Глобален инстанс на ConfigManager
_config_manager: Optional[ConfigManager] = None

def get_config_manager() -> ConfigManager:
    """Връща глобалния инстанс на ConfigManager."""
    global _config_manager
    if _config_manager is None:
        _config_manager = ConfigManager()
    return _config_manager