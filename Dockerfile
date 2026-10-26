FROM python:3.11-slim AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt


FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --system social \
    && useradd --system --gid social --home-dir /app --shell /usr/sbin/nologin social

WORKDIR /app

COPY --from=build /opt/venv /opt/venv

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

# CA de RDS de us-east-2, para conectarse a la base con sslmode=verify-full
# (DATABASE_URL con sslrootcert=/app/certs/rds-us-east-2-bundle.pem). Es de root
# y de sólo lectura: la app no puede cambiar en qué CA confía.
RUN install -d -o root -g root -m 755 /app/certs
COPY --chown=root:root --chmod=444 config/rds/us-east-2-bundle.pem /app/certs/rds-us-east-2-bundle.pem

USER social:social

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
