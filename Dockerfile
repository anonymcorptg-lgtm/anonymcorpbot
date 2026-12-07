FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Шрифт с кириллицей для карточки профиля (.spectate)
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Весь проект: bot.py, frame_*.py, баннеры, fonts/ и необязательные картинки
# огонька (fire*.png). Секреты и базы отсекает .dockerignore.
COPY . .

CMD ["python", "bot.py"]
