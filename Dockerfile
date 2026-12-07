FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY strategy.py bot.py telegram_notify.py ./
CMD ["python", "bot.py"]
