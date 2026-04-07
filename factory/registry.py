"""
factory/registry.py — 策略注册表

自动发现 strategies/factory/ 下所有 MechanismBase 子类，
并支持手动注册 baseline 策略（T3/T7/T9）。
"""
from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class StrategyInfo:
    """策略元信息"""
    strategy_id: str
    mechanism: str
    class_name: str
    module_path: str
    config_path: Optional[str] = None
    is_baseline: bool = False


class StrategyRegistry:
    """策略注册表：自动发现 + 手动注册"""

    def __init__(self):
        self._registry: dict[str, StrategyInfo] = {}

    def discover(self) -> int:
        """扫描 strategies/factory/ 下所有 MechanismBase 子类"""
        from strategies.bases.mechanism_base import MechanismBase

        package_path = Path("strategies/factory")
        if not package_path.exists():
            logger.warning("strategies/factory/ 目录不存在")
            return 0

        count = 0
        for importer, modname, ispkg in pkgutil.iter_modules([str(package_path)]):
            if modname.startswith("_"):
                continue
            full_module = f"strategies.factory.{modname}"
            try:
                mod = importlib.import_module(full_module)
            except Exception as e:
                logger.warning("导入 %s 失败: %s", full_module, e)
                continue

            for name, obj in inspect.getmembers(mod, inspect.isclass):
                if (issubclass(obj, MechanismBase)
                        and obj is not MechanismBase
                        and hasattr(obj, 'strategy_id')
                        and obj.strategy_id):
                    info = StrategyInfo(
                        strategy_id=obj.strategy_id,
                        mechanism=obj.mechanism,
                        class_name=name,
                        module_path=full_module,
                        config_path=f"config/factory/{obj.strategy_id}.yaml",
                    )
                    self._registry[obj.strategy_id] = info
                    count += 1
        logger.info("自动发现 %d 个工厂策略", count)
        return count

    def register_baseline(
        self, strategy_id: str, mechanism: str,
        class_name: str, module_path: str, config_path: str
    ) -> None:
        """手动注册 baseline 策略"""
        self._registry[strategy_id] = StrategyInfo(
            strategy_id=strategy_id,
            mechanism=mechanism,
            class_name=class_name,
            module_path=module_path,
            config_path=config_path,
            is_baseline=True,
        )

    def get(self, strategy_id: str) -> Optional[StrategyInfo]:
        return self._registry.get(strategy_id)

    def list_all(self) -> list[StrategyInfo]:
        return list(self._registry.values())

    def list_by_mechanism(self, mechanism: str) -> list[StrategyInfo]:
        return [s for s in self._registry.values() if s.mechanism == mechanism]

    def list_factory(self) -> list[StrategyInfo]:
        return [s for s in self._registry.values() if not s.is_baseline]

    def list_baselines(self) -> list[StrategyInfo]:
        return [s for s in self._registry.values() if s.is_baseline]

    def instantiate(self, strategy_id: str, symbols: list[str], event_queue, params: dict):
        """根据 strategy_id 实例化策略"""
        info = self.get(strategy_id)
        if info is None:
            raise ValueError(f"未注册策略: {strategy_id}")
        mod = importlib.import_module(info.module_path)
        cls = getattr(mod, info.class_name)
        return cls(symbols=symbols, event_queue=event_queue, params=params)

    def __len__(self) -> int:
        return len(self._registry)
