"""Статусы ремонта: код -> (эмодзи, название). Порядок = ход ремонта."""
FLOW = [
    ("new", "🆕", "Заявка принята"),
    ("waiting", "📦", "Ждём ваш телефон"),
    ("received", "📥", "Телефон получен"),
    ("diag", "🔍", "Диагностика"),
    ("approval", "💬", "Согласование стоимости"),
    ("repair", "🔧", "В ремонте"),
    ("ready", "✅", "Готов"),
    ("shipped", "🚚", "Отправлен вам"),
    ("done", "🏁", "Завершён"),
]
EXTRA = [("cancelled", "❌", "Отменён")]
ALL = {c: (e, t) for c, e, t in FLOW + EXTRA}
CODES = [c for c, _, _ in FLOW]


def title(code: str) -> str:
    e, t = ALL.get(code, ("•", code))
    return f"{e} {t}"


def progress(code: str) -> int:
    return int(CODES.index(code) / (len(CODES) - 1) * 100) if code in CODES else 0
