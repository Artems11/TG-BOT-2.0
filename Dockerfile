FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libarchive13 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "from libarchive import memory_reader"

COPY bot.py homework_pdf.py bank.json index.html ./
COPY static ./static
COPY homework_data ./homework_data
COPY python_handouts ./python_handouts

EXPOSE 3000
CMD ["python", "-u", "bot.py"]
