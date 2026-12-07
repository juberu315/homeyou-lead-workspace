FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY homeyou_sheets/ homeyou_sheets/

ENTRYPOINT ["python", "-m", "homeyou_sheets.scrapingant"]
CMD ["--help"]
