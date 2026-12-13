"""Общий помощник для тестов: временный каталог, который удаляется при выходе."""
import atexit
import shutil
import tempfile


def make_temp_dir(prefix: str = "") -> str:
    """Каталог, который удаляется при завершении процесса.

    tempfile.mkdtemp() сам ничего не удаляет: в этой среде TMP указыает внутрь
    рабочего каталога, и за прогоны накапливались сотни папок tmpXXXXXXXX.
    """
    path = tempfile.mkdtemp(prefix=prefix or "ecl-tmp-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path
