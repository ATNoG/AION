from .clickhouse_conf import ClickhouseConf
from .conf import Conf

__all__ = ["ClickhouseConf"]


def load_all() -> None:
    """Load all configs"""
    config: Conf
    for config in [ClickhouseConf]:
        config.load()
