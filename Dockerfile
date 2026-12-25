FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN useradd --system --create-home abos && mkdir /data && chown abos /data
USER abos
ENV ABOS_DATA_DIR=/data ABOS_BIND=0.0.0.0 PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8769
# ABOS_TOKEN must be set, for example: docker run -e ABOS_TOKEN=... -p 127.0.0.1:8769:8769 ...
CMD ["python3", "server.py"]
