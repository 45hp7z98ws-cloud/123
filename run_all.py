from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable
SCRIPTS = ("bot.py", "website.py")
processes: list[tuple[str, subprocess.Popen]] = []
_stopping = False


def stop_all(*_args) -> None:
    global _stopping
    if _stopping:
        return
    _stopping = True

    for _name, process in processes:
        if process.poll() is None:
            process.terminate()

    deadline = time.monotonic() + 10
    for _name, process in processes:
        if process.poll() is None:
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()


def main() -> int:
    signal.signal(signal.SIGTERM, stop_all)
    signal.signal(signal.SIGINT, stop_all)

    # Validate both paths before starting anything; otherwise the bot could
    # remain online while the website process is silently absent.
    missing = [name for name in SCRIPTS if not (BASE_DIR / name).is_file()]
    if missing:
        print(
            "[Staff Logger] Не найдены обязательные файлы: " + ", ".join(missing),
            flush=True,
        )
        return 2

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    try:
        for name in SCRIPTS:
            path = BASE_DIR / name
            process = subprocess.Popen(
                [PYTHON, "-u", str(path)],
                cwd=str(BASE_DIR),
                env=env,
            )
            processes.append((name, process))
            print(
                f"[Staff Logger] Запущен {name}, PID={process.pid}",
                flush=True,
            )

        print(
            "[Staff Logger] Запущены один Discord-бот (bot.py) и один веб-сайт (website.py).",
            flush=True,
        )

        while True:
            for name, process in processes:
                code = process.poll()
                if code is not None:
                    print(
                        f"[Staff Logger] {name} завершился с кодом {code}; останавливаю второй процесс.",
                        flush=True,
                    )
                    stop_all()
                    return code if code != 0 else 1
            time.sleep(1)
    finally:
        stop_all()


if __name__ == "__main__":
    raise SystemExit(main())
