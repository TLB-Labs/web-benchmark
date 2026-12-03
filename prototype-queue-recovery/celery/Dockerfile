FROM python:3.14.10-slim-trixie
WORKDIR /prototype
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY job.py .
