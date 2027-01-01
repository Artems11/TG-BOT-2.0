FROM python:3.11-slim-bookworm

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py homework_pdf.py homework_workbook.py bank.json index.html ./
COPY static ./static
COPY homework_data ./homework_data
COPY python_handouts ./python_handouts

EXPOSE 3000
CMD ["python", "-u", "bot.py"]
