import logging
import os

def setup_logging():
    """Настройка базового логирования"""

    log_format = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    

    # Read-only or root-owned bind mounts must not prevent the bot from starting.
    handlers = []
    try:
        os.makedirs("logs", exist_ok=True)
        file_handler = logging.FileHandler("logs/shipment_bot.log", encoding='utf-8')
        file_handler.setFormatter(logging.Formatter(log_format))
        handlers.append(file_handler)
    except OSError as exc:
        print(f"Log file unavailable ({type(exc).__name__}); using container stdout/stderr")

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter(log_format))
    

    handlers.append(console_handler)
    logging.basicConfig(
        level=logging.INFO,
        handlers=handlers,
        format=log_format,
        encoding='utf-8'
    )
    
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)