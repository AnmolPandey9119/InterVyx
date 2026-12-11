# Backend image. By default it also carries the compilers (C, C++, Java) so the
# coding round works out of the box ("local" executor). Python and JavaScript
# always run in the browser.
#
# Once you move code execution to the standalone compiler service
# (CODE_EXEC_URLS, see compiler-service/), build this image without the
# compilers -- it gets ~400 MB smaller:
#   docker build --build-arg INSTALL_COMPILERS=0 .
FROM python:3.11-slim

ARG INSTALL_COMPILERS=1
# tini = PID 1, so processes a candidate's program orphans are reaped.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini \
 && if [ "$INSTALL_COMPILERS" = "1" ]; then \
      apt-get install -y --no-install-recommends gcc g++ libc6-dev default-jdk-headless ; \
    fi \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Runs as root on purpose: models/sandbox.py drops each candidate program to
# its own unprivileged uid before executing it. /app is locked to root so a
# candidate's program can't read the source tree (hidden test answers in
# seed_questions.py, config, the SQLite file) from inside the sandbox.
RUN chmod -R go-rwx /app
# --timeout-keep-alive 75: the coding page long-polls for up to 20 s; uvicorn's default (5 s)
# would drop those connections. ONE process on purpose (no --workers): the job
# queue and Run limits live in memory.
ENV PORT=10000
ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "python seed_questions.py && uvicorn main:app --host 0.0.0.0 --port ${PORT} --timeout-keep-alive 75"]