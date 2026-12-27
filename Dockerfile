FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app app
COPY data data

RUN useradd --no-create-home twiggy
USER twiggy

# One worker: the rate limits and the order simulator live inside the process.
# Any forwarded address is trusted, because only the platform's proxy can reach the container.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --loop asyncio:SelectorEventLoop --workers 1 --timeout-graceful-shutdown 10 --proxy-headers --forwarded-allow-ips '*'"]
