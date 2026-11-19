# Backend image with the compilers needed for the coding round
# (C, C++, Java). Python and JavaScript still run in the browser.
FROM python:3.11-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc g++ libc6-dev default-jdk-headless \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Runs as root on purpose: models/executor.py drops each candidate
# program to the unprivileged `nobody` user before executing it.
ENV PORT=10000
CMD ["sh", "-c", "python seed_questions.py && uvicorn main:app --host 0.0.0.0 --port ${PORT}"]