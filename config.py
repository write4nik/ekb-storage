"""Настройки парсера Авито: Екатеринбург, кладовки и склады в жилых домах.

Ничего не нужно менять, кроме URLS — вставьте туда реальные ссылки на выдачу
поиска Авито (продажа и аренда), остальное работает как есть.
"""

# Файл базы данных SQLite. Создаётся автоматически рядом со скриптами.
DB_PATH = "avito_storage.db"

# Локальный изолированный профиль Chromium: не трогает основной браузер
# и сохраняет куки Авито (включая пройденную капчу) между запусками.
PROFILE_DIR = "./chrome_guest_profile"

# Ссылки на выдачу поиска. Ключ словаря попадает в колонку listings.deal_type.
# Примеры реальных ссылок (замените на свои, с фильтрами по Екатеринбургу):
#   sale: https://www.avito.ru/ekaterinburg/garazhi_i_mashinomesta?q=кладовая
#   rent: https://www.avito.ru/ekaterinburg/garazhi_i_mashinomesta?q=аренда+кладовой
URLS = {
    "sale": "https://www.avito.ru/ekaterinburg/kommercheskaya_nedvizhimost/prodam-ASgBAgICAUSwCNJW?f=ASgBAQECA0SwCNJW8hKg2gGEhBiw0psDAUCeww0kitk5svibAwFFxpoMFnsiZnJvbSI6MCwidG8iOjUwMDAwMH0",
    "rent": "https://www.avito.ru/ekaterinburg/kommercheskaya_nedvizhimost/sdam-ASgBAgICAUSwCNRW?f=ASgBAgECA0SwCNRWnsMNsvibA4SEGLDSmwMBRcaaDBR7ImZyb20iOjAsInRvIjo3Nzc3fQ",
}
