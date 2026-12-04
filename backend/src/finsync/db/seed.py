from sqlmodel import Session, select

from finsync.db.models import Category

INCOME_CATEGORY = "Przychody"
DEFAULT_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Jedzenie", "#4CAF50"),
    ("Restauracje", "#FF9800"),
    ("Transport", "#2196F3"),
    ("Paliwo", "#3F51B5"),
    ("Mieszkanie", "#795548"),
    ("Rachunki", "#9C27B0"),
    ("Subskrypcje", "#E91E63"),
    ("Zdrowie", "#F44336"),
    ("Zakupy", "#00BCD4"),
    ("Rozrywka", "#FFC107"),
    ("Zwierzęta", "#8BC34A"),
    ("Przelewy własne", "#607D8B"),
    (INCOME_CATEGORY, "#009688"),
    ("Inne", "#9E9E9E"),
)


def seed_categories(session: Session) -> int:
    existing = set(session.exec(select(Category.name)))
    missing = [(name, color) for name, color in DEFAULT_CATEGORIES if name not in existing]
    session.add_all(Category(name=name, color=color) for name, color in missing)
    return len(missing)
