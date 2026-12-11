# Standalone compiler service for C, C++ and Java.
#
# Build context must be the REPO ROOT so the single shared sandbox
# (intervyx-backend/models/sandbox.py) can be copied in:
#
#   docker build -f compiler-service/Dockerfile -t intervyx-runner .
#   docker run -p 8080:8080 -e RUNNER_API_KEY=<secret> intervyx-runner
FROM python:3.11-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc g++ libc6-dev default-jdk-headless tini \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY compiler-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY intervyx-backend/models/sandbox.py ./sandbox.py
COPY compiler-service/app.py ./app.py

# Candidate programs run as per-slot unprivileged uids (see sandbox.py);
# the service itself must start as root to be allowed to switch uid.
# Nothing sensitive lives in this image, which is the point of splitting it out.
RUN chmod 700 /app
ENV PORT=8080 CODE_EXEC_MAX_CONCURRENT=2
# tini is PID 1 so orphaned processes a candidate program leaves behind get reaped.
# ONE worker on purpose: the slot gate, uid isolation and compile cache are per-process.
ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT} --workers 1"]