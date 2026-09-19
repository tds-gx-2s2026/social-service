# Imagen productiva de social-service. `Dockerfile.test` sigue siendo la de CI:
# esa incluye el codigo de tests y las dev dependencies, esta deliberadamente no
# expone nada mas que la app.
#
# No lleva HEALTHCHECK: en Kubernetes el chequeo lo hacen la readinessProbe y la
# livenessProbe del Deployment, que ignoran por completo el HEALTHCHECK de Docker.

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

# alembic viaja en la imagen para poder correr las migraciones como un Job de K8s
# contra exactamente la misma version del codigo que se despliega.
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

USER social:social

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
