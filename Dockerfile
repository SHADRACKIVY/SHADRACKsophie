FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MONTEZ_DATA_DIR=/var/data \
    KAKA_DATA_DIR=/var/data \
    MONTEZ_PORT=10000 \
    KAKA_PORT=10000 \
    PORT=10000

WORKDIR /app

COPY kaka_core.py kaka_liquor_app.py mpesa_integration.py mpesa_recovery.py montez_offline_sync.py montez_offline_sync_server.py ./

RUN python -m compileall -q kaka_core.py kaka_liquor_app.py mpesa_integration.py mpesa_recovery.py montez_offline_sync.py montez_offline_sync_server.py \
    && mkdir -p /var/data \
    && chmod 700 /var/data

EXPOSE 10000

CMD ["python", "kaka_liquor_app.py"]
