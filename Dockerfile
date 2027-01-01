FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg openssl tzdata && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pycapnp==2.3.0 zstandard==0.26.0
COPY VERSION IMAGE *.py /app/
COPY schema /app/schema
COPY web /app/web
ENV PYTHONDONTWRITEBYTECODE=1
EXPOSE 8448
CMD ["python3", "-u", "/app/start.py"]
