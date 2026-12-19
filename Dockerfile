FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY strategy.py exness_client.py bot.py telegram_notify.py chart_card.py dashboard.py ./
COPY dashboard_assets ./dashboard_assets
COPY assets ./assets
CMD ["python", "bot.py"]
