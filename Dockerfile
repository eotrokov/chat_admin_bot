FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY telegram_admin_bot ./telegram_admin_bot

RUN pip install --no-cache-dir .

CMD ["python", "-m", "telegram_admin_bot"]
