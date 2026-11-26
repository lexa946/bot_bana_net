FROM denoland/deno:bin-2.9.8 AS deno_bin
FROM python:3.12-slim
LABEL authors="APozhar"

COPY --from=deno_bin /deno /usr/local/bin/deno
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m playwright install --with-deps --only-shell chromium
COPY app ./app
COPY *.py ./

CMD ["python", "main.py"]
